"""Compare exact-answer quality on the same GSM8K test rows with a paired bootstrap."""
import argparse
from math import ceil
from pathlib import Path
import random

from common import save, sha
from replay import load_trace, read_run_manifest


def results(directory):
    rows, conditions = {}, set()
    run = read_run_manifest(directory / "manifest.json", None)
    for item in run["workloads"]:
        trace = directory / item["workload"] / "workload.jsonl"
        if sha(trace) != item["trace_sha256"]:
            raise ValueError("Native trace hash mismatch")
        header, _ = load_trace(trace)
        idx = header["dataset_row"]
        if idx in rows:
            raise ValueError("Repeated dataset row")
        quality = item["quality"]
        if quality["exact_answer"] != (item["answer"].strip() == quality["expected"]):
            raise ValueError("Exact-answer score differs from stored answer")
        conditions.add((header["dataset_sha256"], header["model"]["files"]["model.safetensors"],
                        header["backend"], header["dtype"]))
        rows[idx] = dict(expected=quality["expected"], correct=quality["exact_answer"],
                         integer_format=quality["integer_format"], trace_sha256=item["trace_sha256"])
    if len(conditions) != 1:
        raise ValueError("Mixed dataset, model, or backend in native run")
    return rows, conditions.pop()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    left, identity = results(a.baseline)
    right, other = results(a.candidate)
    if identity != other or set(left) != set(right):
        raise ValueError("Different dataset rows, model weights, precision or backend")
    pairs = []
    for idx in sorted(left):
        if left[idx]["expected"] != right[idx]["expected"]:
            raise ValueError(f"Different gold answer for row {idx}")
        pairs.append(dict(dataset_row=idx, baseline=left[idx], candidate=right[idx]))
    n = len(pairs)
    delta = [r["candidate"]["correct"] - r["baseline"]["correct"] for r in pairs]
    rng = random.Random(20261128)
    draws = sorted(sum(rng.choices(delta, k=n))/n for _ in range(10000))
    interval = [draws[ceil(q*len(draws))-1] for q in (.025, .975)]
    a.output.parent.mkdir(parents=True, exist_ok=True)
    save(a.output, dict(samples=n, baseline_correct=sum(r["correct"] for r in left.values()),
                        candidate_correct=sum(r["correct"] for r in right.values()),
                        baseline_integer_format=sum(r["integer_format"] for r in left.values()),
                        candidate_integer_format=sum(r["integer_format"] for r in right.values()),
                        paired_delta=sum(delta)/n, paired_bootstrap_95=interval,
                        seed=20261128, resamples=len(draws), dataset_sha256=identity[0],
                        scope="conditional on the selected ordered test subset", pairs=pairs))


if __name__ == "__main__":
    main()
