"""Paired GPU replay of actual two-worker V2 graphs, plus device copy calibration."""
import argparse
import os
from pathlib import Path
from statistics import median
from zipfile import ZipFile, Path as ZipPath

import torch
from torch.nn.attention import SDPBackend, sdpa_kernel

from common import MODEL, ROOT, manifest, model_identity, save, sha
from frontier_gpu import Runner, BF16, TRACE, sample, require
from replay import load_trace, schedule


def copy_curve(repeats):
    rows = []
    for length in (512, 2048, 8192):
        src = torch.randn((28, length + 1, 2, 8, 128), device="cuda", dtype=BF16)
        dst = torch.empty_like(src)
        for span in sorted({512, length}):
            dst.zero_()

            def copy():
                for i in range(28):
                    for lo in range(0, length, span):
                        dst[i, lo:lo + span].copy_(src[i, lo:lo + span])

            _, times = sample(copy, repeats)
            require(torch.equal(dst[:, :length], src[:, :length]), "Device copy mismatch")
            rows.append(dict(tokens=length, span=span, median_ms=median(times), samples_ms=times))
        del src, dst
    return rows


def capture(runner, calls, mode):
    # Fixed shape and host-prepared ids. Only the second token is generated from live feedback.
    # The reducer input is the frozen tokenization, accepted iff both worker outputs match.
    groups = [calls[:2], calls[2:]] if mode == "batch" else [[c] for c in calls]
    starts, buffers = [], []
    for i, group in enumerate(groups):
        ids = [c["input_ids"] + [0] for c in group]
        runner.prepare(ids[0], len(group))
        runner.ids = torch.tensor(ids, device="cuda")
        start = 0
        if i and mode == "alias":
            start = len(os.path.commonprefix([calls[i - 1]["input_ids"], calls[i]["input_ids"]]))
            start = min(start, len(ids[0]) - 2)
        starts.append(start)
        buffers.append((runner.ids, runner.rope, runner.kv))
    if mode == "alias":
        # A single slot is updated in place, so only the previous call may supply a prefix.
        slot = max((row[2] for row in buffers), key=lambda k: k.size(1))
        buffers = [(ids, rope, slot) for ids, rope, _ in buffers]

    def replay():
        outputs = []
        for start, (runner.ids, runner.rope, runner.kv) in zip(starts, buffers):
            end = runner.ids.size(1) - 1
            first = runner.forward(start, end)[1]
            runner.ids[:, end].copy_(first)
            second = runner.forward(end, end + 1)[1]
            outputs.append(torch.stack((first, second), dim=-1))
        return torch.cat(outputs, dim=0)

    replay()
    torch.cuda.synchronize()
    graph = torch.cuda.CUDAGraph()
    with torch.cuda.graph(graph, stream=torch.cuda.current_stream()):
        result = replay()
    graph.replay()
    tokens = result.tolist()
    require(tokens == [c["output_ids"] for c in calls], f"{mode} changed outputs: {tokens}")
    info = dict(mode=mode, starts=starts, tokens=tokens, samples_ms=[],
                kv_alloc=sum({k.data_ptr(): k.nbytes for _, _, k in buffers}.values()))
    return graph, buffers, result, info


def paired(runner, ops, repeats):
    schedule(ops)
    calls = [op for op in ops if op["kind"] == "llm"]
    require(len(calls) == 3 and len(calls[0]["input_ids"]) == len(calls[1]["input_ids"]) and
            set(calls[2]["parents"]) == {c["id"] for c in calls[:2]} and
            all(len(c["output_ids"]) == 2 and c["stop"] == "eos" for c in calls), "Invalid pair")
    arms = [capture(runner, calls, m) for m in ("serial", "alias", "batch")]
    for i in range(repeats):
        for graph, buffers, result, info in arms[i % 3:] + arms[:i % 3]:
            a, b = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
            a.record()
            graph.replay()
            b.record()
            b.synchronize()
            require(result.tolist() == info["tokens"], "Unstable feedback")
            info["samples_ms"].append(a.elapsed_time(b))
    return dict(prompts=[len(c["input_ids"]) for c in calls],
                tool_ms=[op["service_ns"] / 1e6 for op in ops if op["kind"] == "tool"],
                arms=[dict(info, median_ms=median(info["samples_ms"])) for *_, info in arms])


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=MODEL)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=15)
    args = parser.parse_args()
    require(not args.output.exists() and args.repeats >= 3, "Choose a new output and >=3 samples")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    files = ("common", "replay", "frontier_pair", "frontier_gpu", "frontier_decode")
    report = manifest([ROOT / f"tools/v2/{name}.py" for name in files])
    report.update(status="running", gpu=torch.cuda.get_device_name(), torch=torch.__version__,
                  model=model_identity(args.model), trace_sha256=sha(TRACE), workflows={})
    try:
        runner = Runner(args.model)
        torch.cuda.synchronize()
        with ZipFile(TRACE) as z, sdpa_kernel(SDPBackend.CUDNN_ATTENTION), torch.cuda.stream(torch.cuda.Stream()):
            report["copies"] = copy_curve(args.repeats)
            for key in ("gpu/W1", "gpu/W2", "grounded/W1", "grounded/W2"):
                report["current"] = key
                _, ops = load_trace(ZipPath(z, key + "/workload.jsonl"))
                row = paired(runner, ops, args.repeats)
                report["workflows"][key] = row
                print(key, [round(a["median_ms"], 3) for a in row["arms"]], flush=True)
                save(args.output, report)
        del report["current"]
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=repr(exc))
        raise
    finally:
        save(args.output, report)


if __name__ == "__main__":
    main()
