"""Calibrate prefill, decode and cold-prefix reload on the pinned Qwen3-0.6B.

One graph replay computes the last logits and greedy id for one fixed shape.
Input ids repeat a real W1 prompt for shape probes only. No serving timers,
page allocator, or graph compilation cost are included in the device window.
"""
import argparse
import gc
import json
from pathlib import Path
from statistics import median
import subprocess
from zipfile import ZipFile

import torch
import torch.nn.functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel
import triton
import transformers
from transformers import AutoModelForCausalLM
from transformers.models.qwen3.modeling_qwen3 import apply_rotary_pos_emb

from common import ROOT, MODEL, manifest, model_identity, save, sha
from frontier_decode import split_decode

TRACE = ROOT / "evidence/v2/first-round/traces.zip"
BF16 = torch.bfloat16


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def check_decode():
    # Distinct batch members, partial tiles, reduction tails and partition thresholds.
    checks = []
    torch.manual_seed(7440)
    for b, n in ((1, 1), (2, 65), (4, 513), (2, 2049), (4, 8193), (1, 32769)):
        q = torch.randn((b, 16, 1, 128), device="cuda", dtype=BF16)
        cache = torch.randn((n, 2, b, 8, 128), device="cuda", dtype=BF16)
        out = split_decode(q, cache).float()
        k, v = cache.permute(1, 2, 3, 0, 4).unbind()
        with sdpa_kernel(SDPBackend.MATH):
            gold = F.scaled_dot_product_attention(q.float(), k.float(), v.float(), enable_gqa=True)
        torch.testing.assert_close(out, gold, rtol=0.01, atol=0.0005)
        checks.append(dict(batch=b, tokens=n, max_abs=float((out - gold).abs().max())))
    return checks


class Runner:
    """HF weights, fused projections, cuDNN SDPA and preallocated token-major KV."""

    def __init__(self, model):
        self.net = AutoModelForCausalLM.from_pretrained(
            model, local_files_only=True, torch_dtype=BF16, attn_implementation="eager"
        ).eval().to("cuda")
        self.model = self.net.model
        self.packed = []
        for layer in self.model.layers:
            a, m = layer.self_attn, layer.mlp
            self.packed.append((torch.cat([a.q_proj.weight, a.k_proj.weight, a.v_proj.weight]),
                                torch.cat([m.gate_proj.weight, m.up_proj.weight])))
        self.dma = torch.cuda.Stream()

    def prepare(self, ids, batch):
        self.ids = torch.tensor(ids, device="cuda").repeat(batch, 1)
        self.kv = torch.empty((28, len(ids), 2, batch, 8, 128), dtype=BF16, device="cuda")
        positions = torch.arange(len(ids), device="cuda")[None]
        self.rope = self.model.rotary_emb(self.kv, positions)
        self.host = None

    def transfer(self, prefix, upload=True):
        for i, slot in enumerate(self.kv.unbind()):
            device, host = slot[:prefix], self.host[i]
            dst, src = (device, host) if upload else (host, device)
            dst.copy_(src, non_blocking=True)

    def forward(self, start, stop, mode="resident"):
        n = stop - start
        batch = self.ids.size(0)
        stream = torch.cuda.current_stream()
        if mode == "serial":
            self.transfer(start)
        elif mode == "pipeline":
            self.dma.wait_stream(stream)
        x = self.model.embed_tokens(self.ids[:, start:stop])
        cos, sin = (t[:, start:stop] for t in self.rope)
        # cuDNN's non-square is_causal aligns the top left in this PyTorch release.
        mask = None
        if start and n > 1:
            mask = torch.full((1, 1, n, stop), -torch.inf, device="cuda", dtype=BF16).triu_(start + 1)
        for i, layer in enumerate(self.model.layers):
            a = layer.self_attn
            qkv, gate_up = self.packed[i]
            slot = self.kv[i]
            if mode == "pipeline":
                with torch.cuda.stream(self.dma):
                    slot[:start].copy_(self.host[i], non_blocking=True)
            z = F.linear(layer.input_layernorm(x), qkv).view(batch, n, 32, 128)
            q, k, v = z.split((16, 8, 8), dim=2)
            q, k = apply_rotary_pos_emb(a.q_norm(q).transpose(1, 2),
                                        a.k_norm(k).transpose(1, 2), cos, sin)
            slot[start:stop, 0].copy_(k.permute(2, 0, 1, 3))
            slot[start:stop, 1].copy_(v.transpose(0, 1))
            if mode == "pipeline":
                stream.wait_stream(self.dma)
            k, v = slot[:stop].permute(1, 2, 3, 0, 4).unbind()
            if n == 1 and mode != "cudnn":
                y = split_decode(q, slot[:stop])
            elif n == 1:
                # cuDNN disallows a 1-row Q. Treat the two independent GQA queries as rows.
                y = F.scaled_dot_product_attention(q.reshape(batch, 8, 2, 128), k, v).reshape_as(q)
            else:
                y = F.scaled_dot_product_attention(q, k, v, attn_mask=mask,
                                                   is_causal=not start, enable_gqa=True)
            x = x + a.o_proj(y.transpose(1, 2).reshape(batch, n, 2048))
            gate, up = F.linear(layer.post_attention_layernorm(x), gate_up).chunk(2, -1)
            x = x + layer.mlp.down_proj(F.silu(gate) * up)
        logits = self.net.lm_head(self.model.norm(x[:, -1]))
        return logits, logits.argmax(-1)

    def validate(self, calls):
        checks = []
        for op in calls:
            ids = op["input_ids"]
            self.prepare(ids, 1)
            gold = self.net(self.ids, use_cache=False, logits_to_keep=1).logits[:, -1]
            with sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
                full = self.forward(0, len(ids))[0]
                self.kv.zero_()
                self.forward(0, 64)
                split = self.forward(64, len(ids))[0]
                self.kv.zero_()
                self.forward(0, len(ids) - 1)
                decode = self.forward(len(ids) - 1, len(ids))[0]
            for kind, val in (("cold", full), ("split", split), ("decode", decode)):
                score = F.cosine_similarity(gold.float(), val.float()).item()
                top = val.argmax().item()
                checks.append(dict(op=op["id"], path=kind, cosine=score, top=top,
                                   max_abs=(gold.float() - val.float()).abs().max().item()))
                require(score > 0.995 and top == gold.argmax().item() == op["output_ids"][0],
                        f"W1 reference mismatch {checks[-1]}")
        return checks


def sample(fn, repeats, eager=False):
    """Warm before capture. Replay the same graph, using device events on its parent stream."""
    value = fn()
    fn()
    torch.cuda.synchronize()
    if not eager:
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph, stream=torch.cuda.current_stream()):
            value = fn()
        fn = graph.replay
        fn()
        torch.cuda.synchronize()
    events = [torch.cuda.Event(enable_timing=True) for _ in range(repeats + 1)]
    for event in events:
        event.record()
        if event is not events[-1]:
            fn()
    torch.cuda.synchronize()
    times = [a.elapsed_time(b) for a, b in zip(events, events[1:])]
    require(min(times) > 0, "Non-positive measurement")
    return None if value is None else value[0].clone(), times


def probe(runner, source, batch, prefix, suffix, reload, heldout, repeats):
    total = prefix + suffix
    runner.prepare((source * ((total + len(source) - 1) // len(source)))[:total], batch)
    torch.cuda.reset_peak_memory_stats()
    if prefix:
        runner.forward(0, prefix)
    reference = None
    rows = []
    modes = ["resident"]
    if suffix == 1:
        modes.append("cudnn")
    if reload:
        runner.host = torch.empty_like(runner.kv[:, :prefix], memory_format=torch.contiguous_format,
                                       device="cpu", pin_memory=True)
        runner.transfer(prefix, upload=False)
        torch.cuda.synchronize()
        modes += ["d2h", "h2d", "serial", "pipeline"]
    if (prefix, suffix, batch) in {(0, 128, 1), (512, 1, 1), (8192, 1, 1)}:
        modes.append("eager")
    for mode in modes:
        if mode in ("h2d", "d2h"):
            def fn():
                runner.transfer(prefix, upload=mode == "h2d")
        else:
            def fn():
                return runner.forward(prefix, total, mode)
        if mode in ("serial", "pipeline"):
            runner.kv[:, :prefix].fill_(float("nan"))
        logits, times = sample(fn, repeats, mode == "eager")
        if logits is not None:
            require(torch.isfinite(logits).all().item(), "Non-finite logits")
            if reference is None:
                reference = logits
            elif mode == "cudnn":
                require(F.cosine_similarity(reference.float(), logits.float()).min().item() > 0.995,
                        "Decode backend disagreement")
            else:
                require(torch.equal(logits, reference), f"Unequal {mode} logits at {prefix}+{suffix}")
            if mode in ("serial", "pipeline"):
                require(torch.equal(runner.kv[:, :prefix].cpu(), runner.host), "Incomplete reload")
        rows.append(dict(mode=mode, batch=batch, prefix=prefix, suffix=suffix, holdout=heldout,
                         kv_bytes=runner.kv.nbytes, peak_alloc=torch.cuda.max_memory_allocated(),
                         median_ms=median(times), samples_ms=times,
                         top=logits.argmax(-1).tolist() if logits is not None else None))
    del runner.kv, runner.host
    return rows


def cases(quick):
    # Matched cold/restore triples and off-grid checks are kept out of interpolation.
    if quick:
        return [(1, 0, 640, False, False), (1, 512, 128, True, False), (4, 512, 1, False, False)]
    grid = []
    for b in (1, 2, 4):
        for p in (64, 512, 1024, 2048, 4096, 8192, 16384, 32768):
            if b * p <= 32768:
                grid.append((b, p, 1, False, False))
    for n in (32, 128, 512, 2048, 8192, 16384, 32768):
        for p in (0, 512, 2048, 8192, 16384, 32768):
            if p + n <= 32768:
                grid.append((1, p, n, p in (512, 2048, 8192) and n in (128, 2048), False))
    for p in (512, 2048, 8192):
        for n in (128, 2048):
            grid.append((1, 0, p + n, False, True))
    for p, n in ((0, 108), (0, 1536), (0, 6144), (0, 12288), (0, 24576),
                 (1024, 256), (4096, 768), (12288, 1024), (3072, 1), (12288, 1)):
        grid.append((1, p, n, False, True))
    return grid


@torch.inference_mode()
def run(args, record):
    record.update(model=model_identity(args.model), torch=torch.__version__,
                  transformers=transformers.__version__, cuda=torch.version.cuda, triton=triton.__version__,
                  cudnn=torch.backends.cudnn.version(),
                  gpu=torch.cuda.get_device_name(), driver=subprocess.check_output(
                      ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                      text=True).strip(), trace_sha256=sha(TRACE))
    with ZipFile(TRACE) as z:
        raw = z.read("gpu/W1/workload.jsonl")
    calls = [json.loads(s) for s in raw.splitlines()[1:] if json.loads(s)["kind"] == "llm"]
    record["decode_sanity"] = check_decode()
    runner = Runner(args.model)
    record["reference"] = runner.validate(calls)
    torch.cuda.synchronize()
    with sdpa_kernel(SDPBackend.CUDNN_ATTENTION), torch.cuda.stream(torch.cuda.Stream()):
        for case in cases(args.quick):
            record["current"] = case
            gc.collect()
            torch.cuda.empty_cache()
            rows = probe(runner, calls[0]["input_ids"], *case, args.repeats)
            record["rows"].extend(rows)
            print(case, {r["mode"]: round(r["median_ms"], 3) for r in rows}, flush=True)
            save(args.output, record)
    del record["current"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=MODEL)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=9)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    require(args.repeats >= 3 and not args.output.exists(), "Use >=3 samples and a new output file")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    record = dict(manifest([Path(__file__).resolve(), ROOT / "tools/v2/common.py",
                            ROOT / "tools/v2/frontier_decode.py"]),
                  status="running", quick=args.quick, rows=[])
    try:
        run(args, record)
        record["status"] = "passed"
    except Exception as exc:
        record.update(status="failed", error=repr(exc))
        raise
    finally:
        save(args.output, record)
