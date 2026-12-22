"""Plot measured operator contrast and full operand cycle windows, using only archived tables."""
import argparse
import csv
import json
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt

from common import ROOT

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--input", type=Path, default=ROOT / "evidence/v2/balance")
parser.add_argument("--output", type=Path, default=ROOT / "docs/figures/balance.svg")
args = parser.parse_args()
with (args.input / "operators.csv").open() as stream:
    points = [r for r in csv.DictReader(stream) if r["dtype"] == "bf16"]
summary = json.loads((args.input / "summary.json").read_bytes())["results"]["native"]
ink, grey = "#162c40", "#506579"
blue, green, orange = "#1867ae", "#077e6c", "#bd511b"
mpl.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.spines.left": False, "axes.spines.bottom": False, "svg.fonttype": "none",
                     "svg.hashsalt": "pv-balance-1", "text.color": ink, "xtick.color": grey, "ytick.color": grey})
fig, (ax, right) = plt.subplots(1, 2, figsize=(13.2, 5.4), gridspec_kw={"width_ratios": [1.17, 1]})
fig.subplots_adjust(left=.055, right=.967, bottom=.18, top=.74, wspace=.45)
fig.text(.055, .925, "When does attention overtake linear layers?", fontsize=17, weight="bold")
fig.text(.055, .855, "A   /   BF16 decode on RTX 5070", weight="bold", color=ink, fontsize=12)
fig.text(.055, .802, "Time saved by bypassing attention minus time saved by bypassing linear layers")
fig.text(.602, .855, "B   /   INT8 PV in RTL", weight="bold", color=ink, fontsize=12)
fig.text(.602, .802, "All layers and heads, two steps per worker, four workers")
ax.set_xscale("log", base=2)
ax.axhline(0, c=grey, lw=1)
ax.axvline(1, c=grey, lw=1, ls="--")
ax.grid(axis="y", lw=.55, color="#dbe3e9")
for key, title, color in (("q3", "Qwen3", blue), ("smol", "SmolLM2", green), ("q25", "Qwen2.5", orange)):
    for subset, marker in (("grid", "o"), ("holdout", "D")):
        rows = [p for p in points if p["model"] == key and p["subset"] == subset]
        xs = [float(p["rho"]) for p in rows]
        ys = [float(p["attention_pct"]) - float(p["linear_pct"]) for p in rows]
        ax.scatter(xs, ys, marker=marker, s=32 if marker=="o" else 48, facecolor=color if marker=="o" else "white",
                   edgecolor=color, linewidth=1.25, label=title if marker=="o" else None, zorder=4)
ax.scatter([], [], marker="D", s=42, facecolor="white", edgecolor=grey, label="Holdout")
ax.set_ylim(-76, 51)
ax.set_yticks([-60,-40,-20,0,20,40])
ax.set_xlim(.001, 4)
ax.set_xticks([1/512,1/128,1/32,1/8,1/2,1,2,4], ["1/512","1/128","1/32","1/8","1/2","1","2","4"])
ax.set_xlabel("KV bytes per batch / projection weight bytes", color=ink, labelpad=9)
ax.text(.017,.65,"Attention costs more", transform=ax.transAxes, fontsize=9, color=grey)
ax.text(.017,.55,"Linear layers cost more", transform=ax.transAxes, fontsize=9, color=grey)
ax.text(.015,.93,"Percentage points", transform=ax.transAxes, fontsize=9, color=grey)
ax.legend(frameon=False, ncol=4, loc="lower right", fontsize=8.7, handletextpad=.4, columnspacing=1)
labels = ["VT + lookahead", "8 channels", "64 channels", "+ forward last", "+ skip zeros"]
keys = ["native", "stripe8", "row", "row_forward", "row_skip"]
for c, title, color in ((0, "W1 + W2", blue), (1, "GSM8K", green)):
    ys = [i+(c-.5)*.34 for i in range(len(labels))]
    vals = [next(r["cycles"] for r in summary if r["arm"]==key and r["corpus"]==c)/1000 for key in keys]
    right.barh(ys, vals, label=title, color=color, height=.29, zorder=3)
    for y, v in zip(ys, vals):
        right.text(v+11, y, f"{v:.1f}", va="center", fontsize=9)
right.set_xlim(0, 963)
right.set_yticks(range(len(labels)), labels)
right.invert_yaxis()
right.grid(axis="x", lw=.6, color="#dbe3e9")
right.set_xlabel("Thousands of cycles in the PV unit", labelpad=9, color=ink)
right.legend(frameon=False, ncol=2, loc="lower right", bbox_to_anchor=(1.02,-.024), fontsize=9)
for a in (ax,right):
    a.tick_params(length=0, pad=5)
fig.text(.055,.028,"Independent operator interventions, 15 or 21 samples per graph.    |    RTL uses 128 DSPs and one 64 B port. These are separate devices and timing windows.",color=grey,fontsize=9)
fig.savefig(args.output, dpi=120, metadata={"Date": None})
