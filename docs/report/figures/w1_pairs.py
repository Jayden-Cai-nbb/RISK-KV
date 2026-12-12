"""Export the three separately measured full-W1 pairs from the report table."""
import csv
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt

here = Path(__file__).resolve().parent
with (here.parent / "tables/performance.csv").open(encoding="utf8") as stream:
    pairs = {r["ID"]: r for r in csv.DictReader(stream) if r["指标"] == "JCT"}
fig, axes = plt.subplots(1, 3, figsize=(9, 3.6), sharey=True, layout="constrained")
for ax, (key, title, names) in zip(axes, [
    ("C01", "Prefix reuse", ["Cold", "Restore"]),
    ("C03", "Prefill tile", ["4 rows", "8 rows"]),
    ("C04", "Physical MXU", ["MXU-4C", "MXU-8C"]),
], strict=True):
    row = pairs[key]
    bars = ax.bar(names, [int(row[c])/1e6 for c in ("基线","候选")], color=["#647488","#146a76"])
    ax.bar_label(bars, fmt="%.2f", padding=3)
    ax.set_title(f"{title}\n{float(row['配对结果']):.2f}% lower JCT")
    ax.spines[["right","top"]].set_visible(False)
    ax.set_ylim(0, 455)
axes[0].set_ylabel("Device JCT (million core cycles)")
fig.suptitle("Full W1 RTL: three independent paired experiments")
target = here / "w1-pairs.svg"
with matplotlib.rc_context({"svg.hashsalt":"risk-w1-pairs", "svg.fonttype":"none"}):
    fig.savefig(target, metadata={"Date":None})
lines = target.read_text(encoding="utf8").splitlines()
target.write_text("\n".join(line.rstrip() for line in lines)+"\n", encoding="utf8", newline="\n")
