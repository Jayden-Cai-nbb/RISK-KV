"""Fixed-input CUDA graph interventions. Replace exactly one set of operators with its saved outputs."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from statistics import median
import sys
from unittest.mock import patch
from zipfile import ZipFile

import torch
import torch.nn.functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel

from common import ROOT, MODEL, manifest, model_identity, save, sha
import frontier_gpu as fg


@contextmanager
def substitute(module, name, values, record):
    original = getattr(module, name)
    cursor = 0

    def call(*args, **kwargs):
        nonlocal cursor
        if record:
            values.append(original(*args, **kwargs).clone())
        cursor += 1
        return values[cursor - 1]

    with patch.object(module, name, call):
        yield
    fg.require(cursor == len(values), f"Changed {name} call count")


def intervention(runner, ids, b, p, mode, repeats):
    runner.prepare((ids * ((p + 1 + len(ids) - 1) // len(ids)))[:p + 1], b)
    runner.forward(0, p)
    golden = runner.forward(p, p + 1, mode)[0].clone()
    targets = {"attention": (fg, "split_decode") if mode == "resident" else (F, "scaled_dot_product_attention"),
               "linear": (F, "linear")}
    saved = {key: [] for key in targets}
    for name, target in targets.items():
        with substitute(*target, saved[name], True):
            logits = runner.forward(p, p + 1, mode)[0]
        fg.require(torch.equal(golden, logits), f"Recording altered {name} output")
    counts = {k: len(v) for k, v in saved.items()}
    fg.require(counts == {"attention": 28, "linear": 113}, f"Unexpected graph: {counts}")
    graphs = {}
    for name in ("full", "attention", "linear"):
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph, stream=torch.cuda.current_stream()):
            if name == "full":
                result = runner.forward(p, p + 1, mode)[0]
            else:
                with substitute(*targets[name], saved[name], False):
                    result = runner.forward(p, p + 1, mode)[0]
        graph.replay()
        fg.require(torch.equal(golden, result), f"Intervention altered {name} logits")
        graphs[name] = (graph, result)
    times = {name: [] for name in graphs}
    # Cyclic order, synchronized per window. Captures and operator recording are not timed.
    names = list(graphs)
    for i in range(repeats):
        for name in names[i % 3:] + names[:i % 3]:
            a, z = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
            a.record()
            graphs[name][0].replay()
            z.record()
            z.synchronize()
            times[name].append(a.elapsed_time(z))
    for graph, result in graphs.values():
        fg.require(torch.equal(golden, result), "Changed output after repeated graph replay")
    ms = {name: median(t) for name, t in times.items()}
    return dict(batch=b, prefix=p, mode=mode, counts=counts, top=golden.argmax(-1).tolist(),
                samples_ms=times, median_ms=ms,
                saved_pct={k: 100 * (1 - ms[k] / ms["full"]) for k in targets})


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=MODEL)
    parser.add_argument("--gpu", type=Path, default=ROOT / "evidence/v2/frontier/gpu.json")
    parser.add_argument("--repeats", type=int, default=21)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    fg.require(not args.output.exists() and args.repeats >= 3, "Choose a new file and >=3 repeats")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    files = ("common", "frontier_gpu", "frontier_decode", "frontier_cut")
    report = manifest([ROOT / f"tools/v2/{name}.py" for name in files])
    report.update(command=["python", *sys.argv], status="running", gpu=torch.cuda.get_device_name(),
                  torch=torch.__version__, model=model_identity(args.model), calibration=sha(args.gpu),
                  trace_sha256=sha(fg.TRACE), rows=[])
    calibration = json.loads(args.gpu.read_text(encoding="utf-8"))
    fg.require(calibration["status"] == "passed" and not calibration["quick"] and
               all(report[k] == calibration[k] for k in ("model", "trace_sha256", "gpu", "torch")),
               "Different calibration")
    with ZipFile(fg.TRACE) as z:
        ids = next(d["input_ids"] for d in map(json.loads, z.read("gpu/W1/workload.jsonl").splitlines()[1:])
                   if d["kind"] == "llm")
    try:
        runner = fg.Runner(args.model)
        torch.cuda.synchronize()
        with sdpa_kernel(SDPBackend.CUDNN_ATTENTION), torch.cuda.stream(torch.cuda.Stream()):
            shapes = [(b, p) for b in (1, 2, 4) for p in (64, 512, 1024, 2048, 4096, 8192)]
            for b, p in [*shapes, (1, 16384), (1, 32768)]:
                eligible = [r for r in calibration["rows"] if r["prefix"] == p and r["batch"] == b
                            and r["suffix"] == 1 and r["mode"] in ("resident", "cudnn")]
                mode = min(eligible, key=lambda r: r["median_ms"])["mode"]
                row = intervention(runner, ids, b, p, mode, args.repeats)
                report["rows"].append(row)
                print(b, p, mode, row["median_ms"], row["saved_pct"], flush=True)
                save(args.output, report)
                del runner.kv
                torch.cuda.empty_cache()
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=repr(exc))
        raise
    finally:
        save(args.output, report)


if __name__ == "__main__":
    main()
