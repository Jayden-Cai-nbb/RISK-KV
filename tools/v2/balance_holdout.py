"""Test the frozen bytes-ratio hypothesis outside the original GQA grid."""
import argparse
import gc
import sys
from pathlib import Path

import torch
from torch.nn.attention import SDPBackend, sdpa_kernel
import triton

from balance_gpu import MODEL, NAMES, ROOT, PIN, TRACE, Decode, checkpoint, compare, measure, prompts, require
from common import manifest, read, save, sha

PLAN = ROOT / "configs/v2/balance-holdout.json"


@torch.inference_mode()
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", choices=NAMES, required=True)
    p.add_argument("--qwen", type=Path, default=MODEL)
    p.add_argument("--models", type=Path, default=ROOT / "build/balance")
    p.add_argument("--download", action="store_true")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--repeats", type=int, default=21)
    args = p.parse_args()
    require(not args.output.exists() and args.repeats >= 3, "Use a new output file and at least 3 repeats")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    folder, spec = checkpoint(args)
    plan = next(c for c in read(PLAN)["cases"] if c["model"] == args.model)
    modules = ("balance_holdout", "balance_gpu", "balance_gqa", "frontier_gpu", "frontier_cut", "common")
    info = manifest([ROOT / f"tools/v2/{m}.py" for m in modules] + [PLAN, TRACE, PIN])
    info.update(command=["python", *sys.argv], model=spec, gpu=torch.cuda.get_device_name(),
                status="running", rows=[], torch=torch.__version__, triton=triton.__version__)
    try:
        net = Decode(folder, torch.bfloat16)
        _, ids = prompts(args.qwen, folder)[-1]
        nmax = max(e["tokens"] for e in plan["grid"])
        batch = plan["batch"]
        require(net.bytes == plan["weight_bytes"] and spec["revision"] == plan["revision"], "Changed model")
        torch.cuda.synchronize()
        with torch.cuda.stream(torch.cuda.Stream()), sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
            net.prepare([(ids * (nmax // len(ids) + 1))[:nmax]])
            # Identical prefix content, distinct allocation for each request, no prefix cache.
            net.b = batch
            net.ids = net.ids.repeat(batch, 1)
            net.banks = [(k.repeat(batch, 1, 1, 1), v.repeat(batch, 1, 1, 1), None, None)
                         for k, v, _, _ in net.banks]
            gc.collect()
            torch.cuda.empty_cache()
            for entry in plan["grid"]:
                n = entry["tokens"]
                ref = None
                for mode in ("grouped", "cudnn"):
                    saved = [(k[:, :, n-1].clone(), v[:, :, n-1].clone()) for k, v, _, _ in net.banks]
                    logits, row = measure(net, n - 1, mode, args.repeats)
                    for (k, v, _, _), (x, y) in zip(net.banks, saved, strict=True):
                        k[:, :, n-1].copy_(x)
                        v[:, :, n-1].copy_(y)
                    if ref is None:
                        ref = logits
                    row["quality"] = compare(logits, ref)
                    if n == nmax:
                        row["hf"] = compare(logits, net.gold.expand_as(logits))
                    require(row["kv_bytes"]/net.bytes == entry["rho"], "Incorrect predicted payload")
                    info["rows"].append(row)
                    print(args.model, n, mode, row["ms"], flush=True)
                save(args.output, info)
        info["status"] = "passed"
    except Exception as exc:
        info.update(status="failed", error=repr(exc))
        raise
    finally:
        save(args.output, info)


if __name__ == "__main__":
    main()
