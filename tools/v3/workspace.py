"""Inspect local research assets without downloading models or launching experiments."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v2"))
from common import MODEL, ROOT, read, sha
from agent_batch_rtl import TOP, sources, source_hashes
from frontier_traces import FILES

BUILD = ROOT / "build"
EVIDENCE = ROOT / "evidence/v2"
WINDOWS = sys.platform == "win32"
PAIRS = (
    ("workers", "four-worker-batch", "r2-four-agent-isa-01", "r2-batch-hw-input-01"),
    ("gsm", "resource-model/heldout", "r2-gsm-holdout-isa-01", "r2-gsm-holdout-input-01"),
)


def verify_files(folder, manifest, deep):
    for name, digest in manifest.items():
        path = folder / name
        if not path.is_file():
            raise FileNotFoundError(path)
        if deep and sha(path) != digest:
            raise ValueError(f"Digest differs for {path}")


def check_native(folder, deep):
    info = read(folder / "summary.json")
    if info.get("status") != "passed" or info.get("action") != "build":
        raise ValueError("Build is incomplete")
    if info.get("kv_pager") is not False or info.get("masked_sw") is not False:
        raise ValueError("Expected the unmodified continuous path")
    if info["rtl_sources"] != source_hashes(sources(), folder):
        raise ValueError("RTL or testbench changed. Rebuild in a new folder")
    verify_files(folder, {"obj/V" + TOP: info["executable_sha256"]}, deep)


def check_pv(folder, deep):
    info = read(folder / "pv-rtl.json")
    expected = read(EVIDENCE / "balance/pv-rtl.json")
    if info["sources"] != expected["sources"] or set(info["arms"]) != set(expected["arms"]):
        raise ValueError("PV source or arm selection differs from the archived experiment")
    verify_files(ROOT, expected["sources"], True)
    verify_files(folder, {name + "/obj/Vrkv_pv_stream": arm["exe_sha256"]
                          for name, arm in info["arms"].items()}, deep)


def check_images(folder, record, deep, packed):
    info = read(folder / "summary.json")
    if info.get("status") != "passed" or info["checkpoint_sha256"] != record["checkpoint"]:
        raise ValueError("Checkpoint identity or run status differs")
    if packed:
        if info["inputs"] != record["pack"]:
            raise ValueError("Packed descriptors or memory differ from the frozen workload")
        expected = info["inputs"]
    else:
        if info["arms"]["batch"]["launches"] != record["launches"]:
            raise ValueError("Launches differ from the archived workload")
        expected = {"checkpoint.bin": record["checkpoint"], "requests.json": record["inputs"]["requests.json"],
                    "layout.json": record["inputs"]["layout.json"]}
        for item in record["launches"]:
            expected["programs/" + item["program"] + ".bin"] = item["program"]
    verify_files(folder, expected, deep)


def inspect_assets(verify, native, pv):
    rows = []
    def add(label, path, check, *args):
        try:
            check(path, *args)
            state = "verified" if verify else "present"
        except FileNotFoundError as e:
            state = "missing: " + str(e.filename or e)
        except (ValueError, KeyError, OSError, TypeError) as e:
            state = "invalid: " + str(e)
        rows.append((label, path, state))

    for (tag, group, isa, pack), ref in zip(PAIRS, read(EVIDENCE / "balance/capture.json")["runs"], strict=True):
        with ZipFile(EVIDENCE / group / "raw.zip") as z:
            ref["pack"] = json.loads(z.read("pack/summary.json"))["inputs"]
        add(tag+"-isa", BUILD/isa, check_images, ref, verify, False)
        add(tag+"-pack", BUILD/pack, check_images, ref, verify, True)
    add("native", native, check_native, verify)
    add("pv", pv, check_pv, verify)
    add("qwen3", MODEL, verify_files, {f["name"]: f["sha256"] for f in
        read(MODEL/"risc-kv-model-manifest.json")["files"]}, verify)
    for model, spec in read(ROOT / "configs/v2/balance-models.json").items():
        name = model.split("/")[-1]
        add(name, BUILD/"balance"/name, verify_files, spec["files"], verify)
    add("public-traces", BUILD/"frontier/input", verify_files,
        {url.rsplit("/", 1)[1]: digest for url, digest in FILES.values()}, verify)
    with ZipFile(EVIDENCE / "balance/devices.zip") as z:
        digest = json.loads(z.read("q3-long.json"))["archive_sha256"]
    add("longbench", BUILD/"balance", verify_files, {"longbench.zip": digest}, verify)
    return rows


def probe_tools():
    py = ROOT/".venv"/("Scripts/python.exe" if WINDOWS else "bin/python")
    compiler = ROOT/".local/tools/rv32/bin"/("riscv-none-elf-gcc.exe" if WINDOWS else "riscv-none-elf-gcc")
    launch = ["wsl.exe", "-d", "Ubuntu", "--exec"] if WINDOWS else []
    tests = {
        "Python / GPU": [py, "-I", "-B", "-c",
            "import sys,torch,numpy,transformers,triton;"
            "print(sys.executable, sys.version.split()[0]);"
            "print('torch',torch.__version__,'numpy',numpy.__version__,'transformers',transformers.__version__,'triton',triton.__version__);"
            "print('CUDA',torch.version.cuda,torch.cuda.get_device_name(0))"],
        "RTL": [*launch, "bash", "tools/v3/rtl.sh", "--check"],
        "RV32": [compiler, "--version"],
    }
    results = []
    for name, cmd in tests.items():
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=60)
            if r.returncode:
                raise RuntimeError((r.stderr or r.stdout or "probe failed").splitlines()[-1])
            results.append((name, r.stdout.strip().splitlines()[:1 if name=="RV32" else 10]))
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as e:
            results.append((name, ["unavailable: " + str(e)]))
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify", action="store_true", help="Hash all declared payloads, including large images")
    p.add_argument("--probe", action="store_true", help="Also test local Python/CUDA, Linux tools and RV32")
    p.add_argument("--save", action="store_true", help="Refresh .local/workspace.md (ignored)")
    p.add_argument("--native", type=Path, default=BUILD/"v3/native-8c6108f")
    p.add_argument("--pv", type=Path, default=BUILD/"balance/pv6")
    p.add_argument("--require", nargs="+", metavar="ASSET", help="Fail if a named asset is absent")
    a = p.parse_args()
    rows = inspect_assets(a.verify, a.native.resolve(), a.pv.resolve())
    missing = {name for name, _, state in rows if state.startswith("missing")}
    bad = {name for name, _, state in rows if state.startswith("invalid")}
    required = set(a.require or [])
    unknown = required - {name for name, _, _ in rows}
    if unknown:
        p.error("Unknown asset: " + ", ".join(sorted(unknown)))
    head = subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()
    lines = ["# RISK-KV local workspace", "", datetime.now().astimezone().isoformat(timespec="seconds"),
             "", f"HEAD {head} | free {shutil.disk_usage(ROOT).free/2**30:.1f} GiB", "",
             "Paths are relative to the repository. Only verified entries passed payload hashing.",
             "", "| Asset | Path | Status |", "| --- | --- | --- |"]
    for name, path, state in rows:
        display = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)
        lines.append(f"| {name} | `{display}` | {state} |")
    failures = []
    for name, values in probe_tools() if a.probe else ():
        lines.extend(["", "## " + name, "", *["    " + line for line in values]])
        if values[0].startswith("unavailable:"):
            failures.append(name)
    report = "\n".join(lines) + "\n"
    print(report, end="")
    if a.save:
        path = ROOT / ".local/workspace.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(report, encoding="utf-8", newline="\n")
    if bad or required & missing or failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
