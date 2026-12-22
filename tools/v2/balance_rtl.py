"""Rebuild the matched PV sweep on Linux. Preserve logs for any failed subcommand."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from balance_vectors import EVIDENCE, make_vectors
from common import ROOT, manifest, save, sha

TOP = "rkv_pv_stream"
RTL = f"rtl/v2/{TOP}.sv"
TB = "tb/v2/pv_stream.cpp"
ARMS = {"native_serial": (1, 0, 0), "native": (1, 1, 0), "stripe8": (8, 1, 0),
        "row_serial": (64, 0, 0), "row": (64, 1, 0), "row_forward": (64, 1, 1), "row_skip": (64, 1, 1), "shared": (64, 1, 1)}


def build(name, output, jobs):
    width, look, forward = ARMS[name]
    skip = int(name in ("row_skip", "shared"))
    shared = int(name == "shared")
    folder = output / name
    folder.mkdir()
    commands = []
    def run(label, cmd):
        commands.append(list(map(str, cmd)))
        with (folder / label).open("w") as log:
            subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)

    # Keep large precompiled headers on the native build filesystem (including WSL).
    with tempfile.TemporaryDirectory(prefix="rkv-pv-") as tmp:
        obj = Path(tmp)
        run("build.log", ["verilator", "--cc", "--exe", "--build", "-j", str(jobs), "--Mdir", obj,
                          "--top-module", TOP, f"-GW={width}", f"-GLOOKAHEAD=1'b{look}", f"-GFORWARD=1'b{forward}",
                          f"-GZERO_SKIP=1'b{skip}", f"-GSHARED=1'b{shared}", ROOT / RTL, ROOT / TB])
        (folder / "obj").mkdir()
        shutil.copy2(obj / ("V" + TOP), folder / "obj" / ("V" + TOP))
        commands[-1] = [x.replace(tmp, "<tmp>") for x in commands[-1]]
    run("sim.log", [folder / "obj" / ("V" + TOP), output / "pv.bin", str(width), str(forward), folder / "cases.csv", str(skip)])
    if not (folder / "sim.log").read_text().startswith("PASS "):
        raise ValueError("Missing terminal simulation marker")
    script = (f"read_verilog -sv {RTL}\n"
              f"chparam -set W {width} -set LOOKAHEAD {look} -set FORWARD {forward} -set ZERO_SKIP {skip} -set SHARED {shared} {TOP}\n"
              f"synth_xilinx -family xcu -top {TOP} -noiopad -noclkbuf\ncheck -assert\nstat\n")
    (folder / "map.ys").write_text(script)
    run("map.log", ["yosys", "-s", folder / "map.ys"])
    data = (folder / "map.log").read_text().rsplit("=== " + TOP + " ===", 1)[1]
    cells = dict((k, int(n)) for k, n in re.findall(r"^\s+(\w+)\s+(\d+)\s*$", data, re.M))
    if cells.get("DSP48E2") != 128:
        raise ValueError(f"Unmatched multiplier budget: {cells}")
    print(name, cells, flush=True)
    return dict(commands=commands, cells=cells, lut=sum(n for k, n in cells.items() if k.startswith("LUT")),
                ff=sum(n for k, n in cells.items() if k.startswith("FD")), exe_sha256=sha(folder / "obj" / ("V" + TOP)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, default=EVIDENCE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    (output / "pv.bin").write_bytes(make_vectors(args.capture))
    sources = [RTL, TB, "tb/v2/pv_cases.hpp", "tools/v2/balance_rtl.py",
               "tools/v2/common.py", "tools/v2/balance_vectors.py"]
    report = manifest([ROOT / path for path in sources])
    report.update(command=["python3", *sys.argv], input=sha(output / "pv.bin"), arms={},
                  verilator=subprocess.check_output(["verilator", "--version"], text=True).strip(),
                  yosys=subprocess.check_output(["yosys", "-V"], text=True).strip())
    with ThreadPoolExecutor(args.workers) as pool:
        results = {k: pool.submit(build, k, output, args.jobs) for k in ARMS}
        for k, future in results.items():
            report["arms"][k] = future.result()
    with ZipFile(output / "pv-rtl.zip", "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
        for name in ARMS:
            for label in ("map.ys", "map.log", "cases.csv", "sim.log"):
                blob = (output / name / label).read_bytes().replace(str(ROOT).encode(), b"<root>")
                z.writestr(name + "/" + label, blob)
    for arm in report["arms"].values():
        arm["commands"] = [[x.replace(str(ROOT), ".") for x in cmd] for cmd in arm["commands"]]
    report["archive_sha256"] = sha(output / "pv-rtl.zip")
    save(output / "pv-rtl.json", report)


if __name__ == "__main__":
    main()
