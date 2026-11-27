"""File and model identities shared by the V2 experiments."""
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "models/Qwen3-0.6B-hf"
PROFILE = ROOT / "configs/npu-vu440-core.json"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                   encoding="utf-8", newline="\n")
    tmp.replace(path)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def model_identity(directory):
    manifest = read(MODEL / "risc-kv-model-manifest.json")
    hashes = {}
    for item in manifest["files"]:
        path = directory / item["name"]
        if path.stat().st_size != item["bytes"] or sha(path) != item["sha256"]:
            raise ValueError(f"Model file differs from the pinned revision: {path}")
        hashes[item["name"]] = item["sha256"]
    return {"id": manifest["model_id"], "revision": manifest["requested_revision"], "files": hashes}


def revision(repo=ROOT):
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def manifest(paths):
    return {"git_commit": revision(), "command": [sys.executable, *sys.argv],
            "python": platform.python_version(), "platform": platform.platform(),
            "sources": {p.relative_to(ROOT).as_posix(): sha(p) for p in paths}}
