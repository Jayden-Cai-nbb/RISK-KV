"""Verified public trace inputs. Keep raw data outside source control."""
from collections import Counter
from dataclasses import dataclass
import gzip
from http.client import IncompleteRead
import json
import math
import subprocess
from urllib.request import urlopen
import shutil
from zipfile import Path as zipfile_path, ZipFile

from common import ROOT, sha
from replay import load_trace, schedule

BLOCK = 512
# Qwen3-0.6B BF16 only. Native INT8 KV has a different layout and scales.
TOKEN_BYTES = 28 * 2 * 8 * 128 * 2
MOON = ("https://raw.githubusercontent.com/kvcache-ai/Mooncake/"
        "e6b51fa73d506b91af3c5ee1973975d238deb0b1/FAST25-release/traces/")
SYFI = ("https://github.com/uw-syfi/TraceLab/releases/download/"
        "v2026-06-08-syfi-trace/syfi_coding_trace.jsonl.gz")
FILES = {
    "toolagent": (MOON + "toolagent_trace.jsonl",
                  "48a2db1a13d3bc05e6330140c64f604ba366df20d3c9e128b5c35a01c1fa5f71"),
    "conversation": (MOON + "conversation_trace.jsonl",
                     "b8cbb061a85206d729d91cdc2981f43c9e0d99209dce588d3af5f7934408b9df"),
    "coding": (SYFI, "9d265eae69a31cae203848bea936f018148eed7ca8bf56050c5abe96da0b4e6b"),
}
FROZEN = ROOT / "evidence/v2/first-round/traces.zip"


def fetch(url, path, digest):
    """A proxy can end an otherwise successful response early. Publish only complete files."""
    tmp = path.with_suffix(path.suffix + ".part")
    curl = shutil.which("curl")
    for attempt in range(3):
        try:
            if curl and attempt < 2:
                subprocess.run([curl, "-fsSL", "--max-time", "180", "--retry", "2",
                                "--output", str(tmp), url], check=True)
            else:
                with urlopen(url, timeout=120) as src, tmp.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
            if sha(tmp) == digest:
                tmp.replace(path)
                return
        except (OSError, IncompleteRead, subprocess.CalledProcessError):
            if attempt == 2:
                raise
    raise ValueError(f"Download hash mismatch: {tmp}")


def inputs(folder, download=False):
    paths = {}
    for name, (url, digest) in FILES.items():
        path = folder / url.rsplit("/", 1)[1]
        if download and not path.exists():
            folder.mkdir(parents=True, exist_ok=True)
            fetch(url, path, digest)
        if sha(path) != digest:
            raise ValueError(f"Input hash mismatch: {path}")
        paths[name] = path
    return paths


def quantiles(values):
    seq = sorted(values)
    if not seq:
        raise ValueError("No observations")
    return {f"p{p}": seq[math.ceil(len(seq) * p / 100) - 1] for p in (50, 90, 95, 99)}


@dataclass(frozen=True)
class Request:
    arrival: int
    prompt: int
    output: int
    blocks: tuple


def mooncake(path):
    """Validate hash lineage, discard the unshareable short block, retain input order."""
    calls, parents = [], {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            d = json.loads(line)
            t, p, n = d["timestamp"], d["input_length"], d["output_length"]
            ids = d["hash_ids"]
            if (any(type(i) is not int or i < 0 for i in (t, p, n, *ids)) or
                    min(p, n) < 1 or len(ids) != (p + BLOCK - 1) // BLOCK or
                    (calls and t < calls[-1].arrival)):
                raise ValueError("Invalid request length, blocks or arrival order")
            chain = tuple(ids[:p // BLOCK])
            parent = None
            for key in chain:
                if parents.setdefault(key, parent) != parent:
                    raise ValueError("A hash occurs under two different parents")
                parent = key
            calls.append(Request(t, p, n, chain))
    return calls


def describe(calls):
    seen = set()
    hits = 0
    for r in calls:
        for key in r.blocks[:(r.prompt - 1) // BLOCK]:
            if key not in seen:
                break
            hits += BLOCK
        seen.update(r.blocks)
    total = sum(r.prompt for r in calls)
    return dict(calls=len(calls), prompt_tokens=total, output_tokens=sum(r.output for r in calls),
                prompt=quantiles(r.prompt for r in calls), output=quantiles(r.output for r in calls),
                span_ms=calls[-1].arrival - calls[0].arrival, unique_blocks=len(seen),
                ever_seen_fraction=hits / total, unique_gib=len(seen) * BLOCK * TOKEN_BYTES / 2**30)


def coding(path):
    # Provider counters are descriptive. They are not block IDs or a causal DAG.
    groups = {}
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            d = json.loads(line)
            g = groups.setdefault(d["provider"], dict(rounds=0, tools=0, valid=0,
                                  cached=0, total=0, prompt=[], output=[], times=[]))
            g["rounds"] += 1
            p, h, n = d["input_tokens_total"], d["prefix_tokens"], d["output_tokens"]
            if isinstance(p, int) and p > 0 and isinstance(h, int) and 0 <= h <= p:
                g["valid"] += 1
                g["cached"] += h
                g["total"] += p
                g["prompt"].append(p)
            if isinstance(n, int) and n >= 0:
                g["output"].append(n)
            for tool in d["tools"]:
                g["tools"] += 1
                ms = tool.get("tool_wall_latency_ms")
                if isinstance(ms, (float, int)) and math.isfinite(ms) and ms >= 0:
                    g["times"].append(ms)
    for g in groups.values():
        g["reported_prefix_fraction"] = g["cached"] / g["total"]
        for k in ("prompt", "output", "times"):
            g[k + "_count"] = len(g[k])
            g[k] = quantiles(g[k])
    return groups


def local():
    # Use V2's validator and release rule, without extracting the archive.
    result = {}
    with ZipFile(FROZEN) as z:
        for family in ("gpu", "grounded", "gsm32", "gsm128"):
            counts, times = Counter(), []
            for key in z.namelist():
                if key.startswith(family + "/") and key.endswith("/workload.jsonl"):
                    _, ops = load_trace(zipfile_path(z, key))
                    schedule(ops)
                    counts["graphs"] += 1
                    for op in ops:
                        counts[op["kind"]] += 1
                        if op["kind"] == "llm":
                            counts["prompt"] += len(op["input_ids"])
                            counts["output"] += len(op["output_ids"])
                        else:
                            times.append(op["service_ns"] / 1e6)
            result[family] = dict(counts, tool_ms=quantiles(times) if times else None)
    return result
