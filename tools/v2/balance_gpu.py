"""Measure changing bottlenecks with real GQA models, fixed prefixes and per-vector KV8."""
import argparse
import gc
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from zipfile import ZipFile

import torch
import torch.nn.functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel
import transformers
from transformers import AutoModelForCausalLM, AutoTokenizer
import triton

from balance_gqa import encode, grouped
from common import ROOT, MODEL, manifest, model_identity, read, save, sha
from frontier_cut import substitute
from frontier_gpu import TRACE, apply_rotary_pos_emb, require

PIN = ROOT / "configs/v2/balance-models.json"
NAMES = {"q3": "Qwen/Qwen3-0.6B", "q25": "Qwen/Qwen2.5-0.5B-Instruct",
         "smol": "HuggingFaceTB/SmolLM2-135M-Instruct"}
MODES = ("cudnn", "grouped", "v8", "k8", "int8")


def checkpoint(args):
    name = NAMES[args.model]
    if args.model == "q3":
        return args.qwen, model_identity(args.qwen)
    spec = read(PIN)[name]
    folder = args.models / name.split("/")[-1]
    for filename, digest in spec["files"].items():
        path = folder / filename
        if args.download and not path.exists():
            folder.mkdir(exist_ok=True, parents=True)
            url = "https://huggingface.co/" + name + "/resolve/" + spec["revision"] + "/" + filename
            tmp = path.with_suffix(".part")
            subprocess.run(["curl", "-fsSL", "--retry", "3", "--continue-at", "-", "--output", str(tmp), url],
                           check=True)
            require(sha(tmp) == digest, "Incomplete download")
            tmp.replace(path)
        require(sha(path) == digest, f"Changed checkpoint {path}")
    return folder, dict(spec, id=name)


def prompts(qwen, model):
    src = AutoTokenizer.from_pretrained(qwen, local_files_only=True)
    dst = AutoTokenizer.from_pretrained(model, local_files_only=True)
    result = []
    with ZipFile(TRACE) as z:
        for file in ("gpu/W1", "grounded/W2", *(f"gsm128/W3-gsm8k-{n:04d}" for n in range(1, 11))):
            ops = map(json.loads, z.read(file + "/workload.jsonl").splitlines()[1:])
            for op in ops:
                if op["kind"] == "llm" and op["role"] == "Worker":
                    ids = op["input_ids"]
                    if model != qwen:
                        ids = dst.encode(src.decode(ids, skip_special_tokens=False), add_special_tokens=False)
                    result.append((file, ids))
    require(len(result) == 24, "Worker trace missing")
    return result


def quant(x):
    scale = x.float().abs().amax(-1).div_(127.).clamp_min_(1.e-12)
    return (x.float() / scale[..., None]).round().to(torch.int8), scale


def pack(k, v, mode):
    ki, sk = quant(k) if mode in ("k8", "int8") else (k, None)
    vi, sv = quant(v) if mode in ("v8", "int8") else (v, None)
    return ki, vi, sk, sv


class Decode:
    """One-token graph. Each fixed layer cache comes from an actual causal model forward."""
    def __init__(self, folder, dtype):
        self.net = AutoModelForCausalLM.from_pretrained(folder, local_files_only=True, torch_dtype=dtype,
                                                       attn_implementation="sdpa").eval().cuda()
        model = self.net.model
        cfg = self.net.config
        self.h = cfg.num_key_value_heads
        self.g = cfg.num_attention_heads // self.h
        self.d = model.layers[0].self_attn.head_dim
        self.dtype = dtype
        self.weights = []
        self.bytes = self.net.lm_head.weight.nbytes
        for layer in model.layers:
            a, m = layer.self_attn, layer.mlp
            projs = (a.q_proj, a.k_proj, a.v_proj)
            bias = torch.cat([p.bias for p in projs]) if a.q_proj.bias is not None else None
            qkv = torch.cat([p.weight for p in projs])
            gu = torch.cat([m.gate_proj.weight, m.up_proj.weight])
            self.weights.append((qkv, bias, gu))
            self.bytes += sum(t.nbytes for t in (qkv, gu, a.o_proj.weight, m.down_proj.weight))

    def prepare(self, token_rows):
        self.ids = torch.tensor(token_rows, device="cuda")
        self.b, self.length = self.ids.shape
        require(self.length <= self.net.config.max_position_embeddings, "Beyond trained position limit")
        with sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
            ref = self.net(self.ids, use_cache=True, logits_to_keep=1)
        self.gold = ref.logits[:, -1].clone()
        self.banks = []
        for k, v in ref.past_key_values:
            self.banks.append((k.contiguous(), v.contiguous(), None, None))
        self.rope = self.net.model.rotary_emb(self.banks[0][0], torch.arange(self.length, device="cuda")[None])
        del ref

    def attend(self, q, bank, n, mode):
        k, v, sk, sv = bank
        if mode == "cudnn":
            grouped_q = q.reshape(q.size(0), self.h, self.g, self.d)
            return F.scaled_dot_product_attention(grouped_q, k[:, :, :n], v[:, :, :n]).reshape_as(q)
        return grouped(q, k, v, sk, sv, n)

    def forward(self, prefix, mode):
        # Append is always charged, even when the consumption kernel is bypassed.
        model = self.net.model
        x = model.embed_tokens(self.ids[:, prefix:prefix + 1])
        cos, sin = (z[:, prefix:prefix + 1] for z in self.rope)
        for layer, weights, bank in zip(model.layers, self.weights, self.banks, strict=True):
            qkv, bias, gu = weights
            a = layer.self_attn
            z = F.linear(layer.input_layernorm(x), qkv, bias).view(self.b, 1, -1, self.d)
            q, k, v = z.split((self.h * self.g, self.h, self.h), dim=2)
            if hasattr(a, "q_norm"):
                q, k = a.q_norm(q), a.k_norm(k)
            q, k = apply_rotary_pos_emb(q.transpose(1, 2), k.transpose(1, 2), cos, sin)
            if bank[2] is not None:
                encode(k, bank[0], bank[2], prefix)
            else:
                bank[0][:, :, prefix].copy_(k.squeeze(2))
            if bank[3] is not None:
                encode(v, bank[1], bank[3], prefix)
            else:
                bank[1][:, :, prefix].copy_(v.squeeze(1))
            y = self.attend(q, bank, prefix + 1, mode)
            x = x + a.o_proj(y.reshape(self.b, 1, -1))
            gate, up = F.linear(layer.post_attention_layernorm(x), gu).chunk(2, -1)
            x = x + layer.mlp.down_proj(F.silu(gate) * up)
        logits = self.net.lm_head(model.norm(x[:, -1]))
        return logits, logits.argmax(-1)


def compare(x, gold):
    require(torch.isfinite(x).all().item(), "Nonfinite logits")
    return dict(cos_min=float(F.cosine_similarity(x.float(), gold.float()).min()),
                matches=int((x.argmax(-1) == gold.argmax(-1)).sum()), top=x.argmax(-1).tolist())


def sanity(net):
    # Different group sizes, masked last partition and nontrivial address pitch.
    torch.manual_seed(7440)
    q = torch.randn((2, net.h * net.g, 1, net.d), device="cuda", dtype=net.dtype)
    k, v = torch.randn((2, 2, net.h, 557, net.d), device="cuda", dtype=net.dtype)
    result = {}
    for mode in MODES:
        bank = pack(k, v, mode)
        refs = []
        for src, data, scale in zip((k, v), bank[:2], bank[2:]):
            if scale is not None:
                data[:, :, 512].zero_()
                encode(src[:, :, 512], data, scale, 512)
                require(torch.equal(data[:, :, 512], quant(src[:, :, 512])[0]), "KV append mismatch")
                refs.append(data.float() * scale[..., None])
            else:
                refs.append(src.float())
        y = net.attend(q, bank, 513, mode)
        with sdpa_kernel(SDPBackend.MATH):
            gold = F.scaled_dot_product_attention(q.float(), refs[0][:, :, :513], refs[1][:, :, :513],
                                                   enable_gqa=True)
        error = (y.float() - gold).abs().max().item()
        require(error < 0.003, "GQA reference mismatch")
        result[mode] = error
    return result


def measure(net, prefix, mode, repeats):
    # Saved outputs are untimed. The substitutions execute only during graph capture.
    def run():
        return net.forward(prefix, mode)
    gold = run()[0].clone()
    targets = {"attention": (net, "attend"), "linear": (F, "linear")}
    graphs, cache = {}, {}
    for name, target in targets.items():
        cache[name] = []
        with substitute(*target, cache[name], True):
            y = run()[0]
        require(torch.equal(y, gold), "Recording changed logits")
    layers = len(net.weights)
    require(len(cache["attention"]) == layers and len(cache["linear"]) == 4 * layers + 1, "Missing op")
    times = {}
    for name in ("full", "attention", "linear"):
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph, stream=torch.cuda.current_stream()):
            if name == "full":
                y = run()[0]
            else:
                with substitute(*targets[name], cache[name], False):
                    y = run()[0]
        graph.replay()
        require(torch.equal(y, gold), "Graph changed logits")
        graphs[name] = (graph, y)
        times[name] = []
    keys = list(graphs)
    for repeat in range(repeats):
        for name in keys[repeat % 3:] + keys[:repeat % 3]:
            a, z = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
            a.record()
            graphs[name][0].replay()
            z.record()
            z.synchronize()
            times[name].append(a.elapsed_time(z))
    require(all(torch.equal(t, gold) for _, t in graphs.values()), "Unstable replay")
    size = sum(t.element_size() * (net.d if i < 2 else 1)
               for i, t in enumerate(net.banks[0]) if t is not None)
    kv = size * net.h * layers * (prefix + 1) * net.b
    return gold, dict(batch=net.b, prefix=prefix, mode=mode, samples=times, kv_bytes=kv,
                      weight_bytes=net.bytes, ms={k: median(v) for k, v in times.items()})


def suite(net, tasks, quick, repeats, info, output):
    # Measure unmodified requests first. Other shapes repeat IDs, never invented cache values.
    for name, ids in tasks[:1] if quick else tasks:
        net.prepare([ids])
        row = dict(trace=name, tokens=len(ids), reference=net.gold.argmax(-1).tolist())
        source = net.banks
        for mode in MODES:
            del net.banks
            net.banks = [pack(k, v, mode) for k, v, _, _ in source]
            last = [(k[:, :, -1].clone(), v[:, :, -1].clone()) for k, v, _, _ in source]
            row[mode] = compare(net.forward(len(ids) - 1, mode)[0], net.gold)
            for bank, (key, value) in zip(source, last):
                bank[0][:, :, -1].copy_(key)
                bank[1][:, :, -1].copy_(value)
            # Lossy variants remain diagnostic only, including failures. Never pool with dense arms.
            if mode in ("cudnn", "grouped"):
                require(row[mode]["cos_min"] > 0.90, "Divergent uncompressed forward")
        info["real"].append(row)
        del net.banks
    for b in ([2] if quick else [1, 2, 4, 8]):
        lengths = [129, 513] if quick else ([129, 513, 2049, 4097, 8192] if b <= 4 else [129, 513, 2049, 4096])
        maxlen = max(lengths)
        # Interleave workloads across batch members.
        rows = [(tasks[i][1] * (maxlen // len(tasks[i][1]) + 1))[:maxlen] for i in (0, 2, 4, 6, 1, 3, 5, 7)[:b]]
        net.prepare(rows)
        reference = {}
        source = net.banks
        for mode in MODES:
            del net.banks
            net.banks = [pack(k, v, mode) for k, v, _, _ in source]
            for n in lengths:
                before = [[t[:, :, n-1].clone() for t in bank if t is not None] for bank in net.banks]
                logits, row = measure(net, n - 1, mode, repeats)
                for bank, saved in zip(net.banks, before):
                    for t, old in zip((v for v in bank if v is not None), saved, strict=True):
                        t[:, :, n-1].copy_(old)
                ref = reference.setdefault(n, logits)
                row["quality"] = compare(logits, ref)
                if n == maxlen:
                    row["hf"] = compare(logits, net.gold)
                if mode in ("cudnn", "grouped"):
                    require(row["quality"]["cos_min"] > 0.88, "Divergent uncompressed shape")
                info["rows"].append(row)
                print(b, n, mode, [round(x, 3) for x in row["ms"].values()], row["quality"]["matches"], flush=True)
            save(output, info)
        del net.banks, reference, source
        gc.collect()
        torch.cuda.empty_cache()


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=NAMES, required=True)
    parser.add_argument("--qwen", type=Path, default=MODEL)
    parser.add_argument("--models", type=Path, default=ROOT / "build/balance")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--fp16", action="store_true")
    parser.add_argument("--repeats", type=int, default=15)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists() and args.repeats >= 3, "Choose a new output and >=3 repeats")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    folder, identity = checkpoint(args)
    modules = ("common", "frontier_gpu", "frontier_cut", "balance_gqa", "balance_gpu")
    info = manifest([ROOT / f"tools/v2/{k}.py" for k in modules] + [PIN, TRACE])
    dtype = torch.float16 if args.fp16 else torch.bfloat16
    info.update(command=["python", *sys.argv], model=identity, name=args.model, gpu=torch.cuda.get_device_name(),
                torch=torch.__version__, triton=triton.__version__, transformers=transformers.__version__,
                cuda=torch.version.cuda, cudnn=torch.backends.cudnn.version(), dtype=str(dtype), quick=args.quick,
                status="running", rows=[], real=[])
    try:
        net = Decode(folder, dtype)
        info.update(kv_heads=net.h, group=net.g, dim=net.d, layers=len(net.weights))
        tasks = prompts(args.qwen, folder)
        info["token_sha256"] = hashlib.sha256(json.dumps(tasks).encode()).hexdigest()
        torch.cuda.synchronize()
        with torch.cuda.stream(torch.cuda.Stream()), sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
            info["sanity"] = sanity(net)
            suite(net, tasks, args.quick, args.repeats, info, args.output)
        info["status"] = "passed"
    except Exception as exc:
        info.update(status="failed", error=repr(exc))
        raise
    finally:
        save(args.output, info)


if __name__ == "__main__":
    main()
