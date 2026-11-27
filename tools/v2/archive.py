"""Archive normalized native traces with their verified batch replay, without machine-local paths."""
import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from common import read, sha
from replay import read_run_manifest


def portable(report):
    # Host paths in argv are retained in the local original. The archive binds its full digest.
    return {k: v for k,v in report.items() if k != "command"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", nargs=3, action="append", metavar=("LABEL","NATIVE","REPLAY"), required=True)
    p.add_argument("--gsm8k-license", type=Path)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    entries = {}
    def data(name, value):
        entries[name] = (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)+"\n").encode()
    for label, native, replay in a.run:
        if not label.isascii() or not label.isalnum() or label+"/manifest.json" in entries:
            p.error("Run labels must be distinct alphanumeric strings")
        source = Path(native)/"manifest.json"
        verification = Path(replay)/"summary.json"
        checked = read(verification)
        if checked["status"] != "passed" or not checked.get("native_manifest_sha256"):
            raise ValueError("Archive requires a passed batch replay bound to its native manifest")
        original = read_run_manifest(source, checked["native_manifest_sha256"])
        rows = {x["workload"]: x for x in checked["workflows"]}
        if len(rows) != len(checked["workflows"]) or set(rows) != {x["workload"] for x in original["workloads"]}:
            raise ValueError("Incomplete batch replay")
        for info in original["workloads"]:
            name = info["workload"]
            if not name or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in name):
                raise ValueError("Invalid workload path")
            file = Path(native)/name/"workload.jsonl"
            if sha(file) != info["trace_sha256"] or info["trace_sha256"] != rows[name]["trace_sha256"]:
                raise ValueError(f"Trace changed after verification: {name}")
            entries[f"{label}/{name}/workload.jsonl"] = file.read_bytes()
            if name.startswith("W3-gsm8k-") and not a.gsm8k_license:
                raise ValueError("Include the GSM8K license with its traces")
        data(label+"/manifest.json", portable(original) | {"original_manifest_sha256": sha(source)})
        data(label+"/replay.json", portable(checked) | {"original_replay_sha256": sha(verification)})
    if a.gsm8k_license:
        entries["licenses/GSM8K.txt"] = a.gsm8k_license.read_bytes()
    a.output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(a.output, "x", compression=ZIP_DEFLATED) as z:
        for name, content in sorted(entries.items()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, content, compress_type=ZIP_DEFLATED)
    print(f"{len(entries)} members | {sha(a.output)}")


if __name__ == "__main__":
    main()
