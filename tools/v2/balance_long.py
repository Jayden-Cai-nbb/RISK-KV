"""Real, untruncated contexts. Compare dense masked, per-member and ragged GQA on one graph."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import torch
from torch.nn.attention import SDPBackend, sdpa_kernel
import triton
import triton.language as tl
from transformers import AutoTokenizer

from balance_gpu import Decode, NAMES, PIN, TRACE, checkpoint, compare, measure, pack, prompts, require
from balance_gqa import _gqa, _join
from common import MODEL, ROOT, manifest, save, sha
from frontier_traces import fetch

URL = "https://huggingface.co/datasets/zai-org/LongBench/resolve/5e628be450b7e67fb7ae6e201bd6d8f7056f7672/data.zip"
DIGEST = "cb45b11a4133c6bc1d6a44b0f8e701335ff1e543195db1103472e575857f7f64"
SETS = {"mixed": [("worker", 0), ("worker", 4), ("lcc", 219), ("qasper", 98)],
        "paper": [("qasper", i) for i in range(4)],
        "tools": [("repobench-p", 63), ("hotpotqa", 154), ("multifieldqa_en", 36), ("worker", 6)]}


@triton.jit
def _ragged(Q, K, V, VS, Lengths, A, L, pitch, H: tl.constexpr, D: tl.constexpr,
            G: tl.constexpr, N: tl.constexpr, V8: tl.constexpr, PART: tl.constexpr):
    bh, part = tl.program_id(0), tl.program_id(1)
    length = tl.load(Lengths + bh // H)
    if part * PART >= length:
        # No query, key or value loads for absent partitions.
        h, d = tl.arange(0, 16), tl.arange(0, D)
        idx = (part * N + bh) * G + h
        tl.store(A + idx[:, None] * D + d[None, :], 0., mask=h[:, None] < G)
        tl.store(L + idx, -float("inf"), mask=h < G)
        return
    offset = pitch - length
    if V8:
        _gqa(Q, K+offset*D, V+offset*D, None, VS+offset, A, L, length, pitch, D, G, N, False, True, PART, 64)
    else:
        _gqa(Q, K+offset*D, V+offset*D, None, None, A, L, length, pitch, D, G, N, False, False, PART, 64)


def attend_valid(q, k, v, sv, lens, separate):
    b, h, pitch, d = k.shape
    g = q.size(1) // h
    size = 256
    parts = triton.cdiv(pitch, size)
    acc = torch.empty((parts, b*h*g, d), device=q.device, dtype=torch.float32)
    lse = torch.empty((parts, b*h*g), device=q.device, dtype=torch.float32)
    out = torch.empty(q.shape, device=q.device, dtype=q.dtype)
    q = q.contiguous()
    if not separate:
        _ragged[(b*h, parts)](q, k, v, sv, lens, acc, lse, pitch, h, d, g, b*h,
                              sv is not None, size, num_warps=2, num_stages=2)
        _join[(b*h*g,)](acc, lse, out, parts, b*h*g, d, triton.next_power_of_2(parts))
    else:
        # Same split and reductions with one kernel pair per member. Scratch is reusable.
        for i, n in enumerate(lens):
            off = pitch - n
            count = triton.cdiv(n, size)
            _gqa[(h, count)](q[i], k[i, :, off:], v[i, :, off:], None, None,
                             acc, lse, n, pitch, d, g, h, False, False, size, 64, num_warps=2, num_stages=2)
            _join[(h*g,)](acc, lse, out[i], count, h*g, d, triton.next_power_of_2(count))
    return out


class Mixed(Decode):
    def batch(self, rows):
        self.lengths = list(map(len, rows))
        self.vector = torch.tensor(self.lengths, device="cuda", dtype=torch.int32)
        pitch = max(self.lengths)
        b = len(rows)
        require(pitch <= self.net.config.max_position_embeddings, "Unexpected truncation")
        slots, gold, ropes = [], [], []
        for i, ids in enumerate(rows):
            self.prepare([ids])
            gold.append(self.gold)
            ropes.append([x[:, -1:].clone() for x in self.rope])
            for j, (k, v, _, _) in enumerate(self.banks):
                if i == 0:
                    shape = (b, self.h, pitch, self.d)
                    slots.append((torch.zeros(shape, device="cuda", dtype=self.dtype),
                                  torch.zeros(shape, device="cuda", dtype=self.dtype), None, None))
                for dst, src in zip(slots[j], (k, v)):
                    dst[i, :, -len(ids):].copy_(src[0])
            del self.banks
        self.banks = slots
        self.b, self.length = b, pitch
        self.ids = torch.tensor([x[-1:] for x in rows], device="cuda").expand(-1, pitch)
        self.rope = tuple(torch.cat(x).expand(-1, pitch, -1) for x in zip(*ropes))
        self.gold = torch.cat(gold)
        pad = torch.arange(pitch, device="cuda")[None, :] < (pitch - self.vector[:, None])
        self.mask = torch.zeros(b, pitch, device="cuda", dtype=self.dtype).masked_fill_(pad, -torch.inf)
        self.mask = self.mask[:, None, None, :]

    def attend(self, q, bank, n, mode):
        k, v, _, sv = bank
        if mode == "cudnn":
            x = q.reshape(self.b, self.h, self.g, self.d)
            return torch.nn.functional.scaled_dot_product_attention(x, k, v, attn_mask=self.mask).reshape_as(q)
        separate = mode == "separate"
        return attend_valid(q, k, v, sv, self.lengths if separate else self.vector, separate)


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=NAMES, required=True)
    parser.add_argument("--qwen", type=Path, default=MODEL)
    parser.add_argument("--models", type=Path, default=ROOT / "build/balance")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=15)
    args = parser.parse_args()
    require(not args.output.exists() and args.repeats >= 3, "Choose a new file and >=3 samples")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    directory, identity = checkpoint(args)
    path = args.models / "longbench.zip"
    if not path.exists() and args.download:
        fetch(URL, path, DIGEST)
    require(sha(path) == DIGEST, "Wrong LongBench release")
    modules = ("balance_gpu", "balance_gqa", "balance_long", "frontier_cut", "frontier_gpu", "common")
    report = manifest([ROOT / f"tools/v2/{k}.py" for k in modules] + [PIN, TRACE])
    report.update(command=["python", *sys.argv], model=identity, name=args.model, gpu=torch.cuda.get_device_name(),
                  torch=torch.__version__, triton=triton.__version__, status="running",
                  url=URL, archive_sha256=DIGEST, batches={})
    try:
        model = Mixed(directory, torch.bfloat16)
        tok = AutoTokenizer.from_pretrained(directory, local_files_only=True)
        tasks = prompts(args.qwen, directory)
        torch.cuda.synchronize()
        with ZipFile(path) as z, torch.cuda.stream(torch.cuda.Stream()), sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
            for name, inputs in SETS.items():
                ids = []
                for source, index in inputs:
                    if source == "worker":
                        ids.append(tasks[index][1])
                    else:
                        data = json.loads(z.read("data/" + source + ".jsonl").splitlines()[index])
                        ids.append(tok.encode(data["context"] + "\n" + data["input"], add_special_tokens=False))
                model.batch(ids)
                rows = []
                info = dict(inputs=inputs, tokens_sha256=sha256(json.dumps(ids).encode()).hexdigest(),
                            lengths=model.lengths, reference=model.gold.argmax(-1).tolist(), rows=rows)
                report["batches"][name] = info
                original = model.banks
                for mode in ("separate", "ragged", "cudnn", "v8"):
                    model.banks = [pack(k, v, mode) for k, v, _, _ in original]
                    logits, row = measure(model, model.length - 1, mode, args.repeats)
                    row["hf"] = compare(logits, model.gold)
                    if mode == "separate":
                        per_sequence = logits
                    if mode == "ragged":
                        row["vs_separate"] = compare(logits, per_sequence)
                        row["max_abs"] = float((logits.float()-per_sequence.float()).abs().max())
                        require(torch.equal(logits, per_sequence), "Ragged differs from unpadded kernels")
                    rows.append(row)
                    print(name, model.lengths, mode, round(row["ms"]["full"], 4), row["hf"], flush=True)
                del model.banks, original
                save(args.output, report)
                torch.cuda.empty_cache()
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=repr(exc))
        raise
    finally:
        save(args.output, report)


if __name__ == "__main__":
    main()
