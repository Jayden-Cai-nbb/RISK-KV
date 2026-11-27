"""Plot the fraction of prompt tokens reusable in a fixed trace under a retention budget."""
import argparse
from collections import defaultdict
from pathlib import Path

from common import read


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("reports", nargs="+", type=Path, help="Batch replay summary.json files")
    p.add_argument("--retained-tokens", type=int, default=512)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    from matplotlib.figure import Figure
    groups = defaultdict(list)
    seen = set()
    for path in args.reports:
        report = read(path)
        if report["status"] != "passed":
            raise ValueError(f"Unverified report: {path}")
        for row in report["workflows"]:
            name = row["workload"]
            if row["workflow"] in seen or row.get("independent_generate_tokens_checked") != row["output_tokens"]:
                raise ValueError("Need distinct, numerically replayed traces")
            seen.add(row["workflow"])
            groups["GSM8K" if name.startswith("W3-gsm8k-") else name].append(row)
    fig = Figure(figsize=(7.6,4.4), layout="constrained")
    ax = fig.subplots()
    for name, rows in groups.items():
        hits = defaultdict(int)
        total = sum(row["prompt_tokens"] for row in rows)
        for row in rows:
            for point in row["kv_sweep"]:
                if point["retention_tokens"] == args.retained_tokens:
                    hits[point["block_tokens"]] += point["reusable_prompt_tokens"]
        if not hits or not total:
            raise ValueError(f"No observations for {name} at this budget")
        blocks = sorted(hits)
        ax.plot(blocks, [100*hits[b]/total for b in blocks], linewidth=2, marker="o", markersize=5,
                label=f"{name} (n={len(rows)})")
    ax.set(xscale="log", xlabel="Tokens per block", ylabel="Reusable tokens / all prompt tokens (%)",
           title=f"Exact prefix reuse with {args.retained_tokens} retained token slots")
    ax.set_xticks(blocks, labels=[str(b) for b in blocks])
    ax.minorticks_off()
    ax.set_ylim(bottom=0)
    ax.grid(axis="y", alpha=.25)
    ax.spines[["top","right"]].set_visible(False)
    ax.legend(frameon=False, ncol=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.output, dpi=160)


if __name__ == "__main__":
    main()
