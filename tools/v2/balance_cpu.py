"""Compile and run the single-threaded, exact AVX2 control on Linux."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from balance_vectors import EVIDENCE, make_vectors
from common import ROOT, manifest, save, sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, default=EVIDENCE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    folder = args.output
    folder.mkdir(exist_ok=False, parents=True)
    cpu = Path("/proc/cpuinfo").read_text().split("\n\n")[0].splitlines()
    fields = {key.strip(): value.strip() for key, value in (s.split(":", 1) for s in cpu if ":" in s)}
    if "avx2" not in fields["flags"].split():
        raise ValueError("This benchmark needs AVX2")
    binary = folder / "pv-avx"
    trace = folder / "pv.bin"
    table = folder / "avx.csv"
    trace.write_bytes(make_vectors(args.capture))
    sources = ("tb/v2/pv_avx.cpp", "tb/v2/pv_cases.hpp", "tools/v2/balance_cpu.py",
               "tools/v2/balance_vectors.py", "tools/v2/common.py")
    info = manifest([ROOT / name for name in sources])
    flags = ["g++", "-O3", "-std=c++17", "-mavx2", "-Wall", "-Wextra", "-Werror"]
    subprocess.run([*flags, sources[0], "-o", binary], check=True)
    core = sorted(os.sched_getaffinity(0))[-1]
    os.sched_setaffinity(0, {core})
    text = subprocess.check_output([binary.resolve(), trace, table], text=True)
    if not text.startswith("PASS "):
        raise ValueError("Missing CPU comparison")
    info.update(command=["python3", *sys.argv], compiler=subprocess.check_output(["g++", "--version"],
                text=True).splitlines()[0], flags=flags, processor=fields["model name"], core=core,
                input=sha(trace), executable=sha(binary), table=sha(table), result=text.strip())
    save(folder / "avx.json", info)
    print(text, end="")


if __name__ == "__main__":
    main()
