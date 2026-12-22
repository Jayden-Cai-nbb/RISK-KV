"""Regenerate the report's operator crossing figure from the calibrated device windows."""
import argparse
from statistics import median

import matplotlib as mpl
import matplotlib.pyplot as plt

from common import read, ROOT

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--input", default=ROOT / "evidence/v2/frontier/cut.json")
p.add_argument("--output", default=ROOT / "docs/figures/frontier.svg")
args = p.parse_args()
rows = read(args.input)["rows"]
mpl.rcParams.update({"svg.fonttype": "none", "svg.hashsalt": "risk-kv", "font.size": 10,
                     "text.color": "#193440", "xtick.color": "#425565", "ytick.color": "#425565"})
fig, axes = plt.subplots(1, 3, figsize=(12, 4), sharey=True)
fig.subplots_adjust(top=0.73, bottom=0.18, left=0.06, right=0.98, wspace=0.16)
fig.text(.06, .92, "Where does decode time go?", weight="bold", fontsize=17)
fig.text(.06, .84, "Qwen3-0.6B  /  BF16  /  RTX 5070     ·     Reduction in device time when one operator group is bypassed")
for ax, batch in zip(axes, (1, 2, 4)):
    data = [r for r in rows if r["batch"] == batch and r["prefix"] >= 512]
    x = [r["prefix"] for r in data]
    ax.set_title(f"Batch {batch}", loc="left", weight="bold", fontsize=11)
    ax.set_xscale("log", base=2)
    ax.set_xticks(x, ["512" if k == 512 else f"{k//1024}k" for k in x])
    ax.set_ylim(0, 72)
    ax.set_yticks([0, 20, 40, 60], ["0%", "20%", "40%", "60%"])
    ax.grid(axis="y", color="#dce4e8", linewidth=.8)
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, pad=5)
    for key, name, color in (("linear", "Linear layers", "#175d9c"), ("attention", "Attention", "#b54620")):
        y = [100 * (1 - median(r["samples_ms"][key]) / median(r["samples_ms"]["full"])) for r in data]
        ax.plot(x, y, "o-", color=color, label=name, lw=2.25, ms=5)
fig.legend(*axes[0].get_legend_handles_labels(), loc="upper right", bbox_to_anchor=(.985, .99),
           frameon=False, ncol=2)
fig.text(.06, .035, "Cached tokens per request  (1k = 1,024)     ·     Median of 21 replays per arm. Independent interventions, not additive.")
fig.savefig(args.output, dpi=120, metadata={"Date": None})
