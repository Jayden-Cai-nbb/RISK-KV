"""Icarus byte-stream replay and standalone Xilinx UltraScale mapping with Yosys."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess
import sys

from common import ROOT, manifest, read, save, sha

SOURCES = {unit: (f"rtl/v2/rkv_vt_{unit}.sv", f"tb/v2/tb_vt_{unit}.sv") for unit in ("pack", "tile")}


def software(values, lines, bit):
    # Count direct-mapped conflicts without relying on the RTL. VT bytes are unique.
    slots = [None] * lines
    count = 0
    for v in values:
        addr = (v >> 8) & 0xffffffff
        bank = (addr >> bit) % lines
        if slots[bank] != addr >> 6:
            slots[bank] = addr >> 6
            count += 1
        if v >> 40:
            slots = [None] * lines
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    mem = args.native / "vt.mem"
    tiles = args.native / "tiles.txt"
    native = read(args.native / "native.json")
    if sha(mem) != native["fixture_sha256"] or sha(tiles) != native["tile_sha256"]:
        raise ValueError("Bad fixture")
    values = [int(row, 16) for row in mem.read_text().splitlines()]
    args.output.mkdir(parents=True, exist_ok=False)
    files = [ROOT / f for pair in SOURCES.values() for f in pair]
    info = manifest(files + [ROOT / "tools/v2/frontier_rtl.py", ROOT / "tools/v2/common.py"])
    info.update(command=["python", *sys.argv], fixture_sha256=sha(mem), tile_sha256=sha(tiles), arms=[],
                scope="standalone Xilinx xcu mapping without pads, clock tree, placement or routing")
    ivl = os.getenv("IVL_ROOT")
    def run(cmd, name):
        log = args.output / (name + ".log")
        with log.open("w") as f:
            subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, check=True)
        return log.read_text()
    info["iverilog"] = run(["iverilog", *(["-B", ivl] if ivl else []), "-V"], "ivl").splitlines()[0]
    info["yosys"] = run(["yosys", "-V"], "yosys").splitlines()[0]
    for unit, lines, bit in (("tile", 0, 0), ("pack", 1, 6), ("pack", 2, 6), ("pack", 2, 10)):
        rtl, tb = SOURCES[unit]
        top = "rkv_vt_" + unit
        test = "tb_vt_" + unit
        name = f"lines{lines}-bit{bit}" if lines else unit
        params = [f"-P{test}.LINES={lines}", f"-P{test}.BANK_BIT={bit}"] if lines else []
        chparam = f"chparam -set LINES {lines} -set BANK_BIT {bit} {top}\n" if lines else ""
        exe = str(args.output / (name + ".vvp"))
        run(["iverilog", *(["-B", ivl] if ivl else []), "-g2012", "-s", test,
             *params, "-o", exe, rtl, tb], name + "-cc")
        out = run(["vvp", *(["-M", ivl] if ivl else []), exe, "+TRACE=" + str(mem if lines else tiles)], name)
        counters = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", out)}
        if "PASS" not in out.splitlines() or (lines and (counters["bytes"] != len(values)
                or software(values, lines, bit) != counters["writes"])):
            raise RuntimeError(f"Replay mismatch: {out}")
        netlist = args.output / (name + ".json")
        script = (f"read_verilog -sv {rtl}\n{chparam}"
                  f"synth_xilinx -family xcu -top {top} -noiopad -noclkbuf\n"
                  "check -assert\n"
                  f'write_json "{netlist.as_posix()}"\n')
        path = args.output / (name + ".ys")
        path.write_text(script)
        run(["yosys", "-s", str(path)], name + "-synth")
        cells = Counter(c["type"] for c in read(netlist)["modules"][top]["cells"].values())
        info["arms"].append(dict(unit=unit, bank_bit=bit, **counters, cells=dict(sorted(cells.items())),
                                 lut=sum(v for k, v in cells.items() if k.startswith("LUT")),
                                 ff=sum(v for k, v in cells.items() if k.startswith("FD"))))
        print(name, counters, cells, flush=True)
    save(args.output / "rtl.json", info)


if __name__ == "__main__":
    main()
