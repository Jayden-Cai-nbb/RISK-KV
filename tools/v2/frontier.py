"""Build a reproducible service sweep from real device observations and pinned public arrivals."""
import argparse
import csv
from dataclasses import asdict, replace
import io
from pathlib import Path
import sys

from common import ROOT, read, save, sha, manifest
from frontier_sim import Costs, Config, Retention, simulate, LIMIT
from frontier_traces import BLOCK, FILES, FROZEN, describe, mooncake, inputs, local, coding, TOKEN_BYTES

ARCHIVE = ROOT / "evidence/v2/frontier"


def settings():
    # Always compare to the same policy, capacity, workload and active slot count.
    for stretch in (1, 8):
        base = Config(stretch=stretch)
        for title, kw in [
            ("cold", dict(gpu_mib=0)), ("small", dict(gpu_mib=512)), ("lru", {}),
            ("second", dict(policy="second")), ("host_lru", dict(host_mib=65536)),
            ("host_second", dict(host_mib=65536, policy="second")),
            ("host_link2", dict(host_mib=65536, policy="second", link_speed=2)),
            ("host_overlap_bound", dict(host_mib=65536, policy="second", overlap=True)),
            ("serial", dict(batch=1)), ("batch2", dict(batch=2)),
            ("length16", dict(window=16)), ("length16_second", dict(window=16, policy="second")),
            ("cudnn", dict(backend="cudnn")), ("split", dict(backend="resident")),
            ("instant_copy_bound", dict(alias=True)), ("prefill2", dict(prefill_speed=2)),
            ("decode2", dict(decode_speed=2)), ("quantum1", dict(quantum=1)),
            ("length16_decode2", dict(window=16, policy="second", decode_speed=2)),
            ("length16_prefill2", dict(window=16, policy="second", prefill_speed=2)),
            ("length16_attention2", dict(window=16, policy="second", halve="attention")),
            ("length16_linear2", dict(window=16, policy="second", halve="linear")),
        ]:
            yield title, replace(base, **kw)
    for size in (0, 512, 1024, 2048, 4096):
        for policy in ("lru", "second"):
            for host in (0, 8192, 65536):
                cfg = Config(gpu_mib=size, host_mib=host, policy=policy)
                yield "capacity", cfg
    for factor in (2, 4, 16, 32):
        yield "load", Config(stretch=factor)


def sweep(public, costs):
    table = []
    for family in ("toolagent", "conversation"):
        results = {}
        for title, cfg in settings():
            if cfg in results:
                continue
            results[cfg] = simulate(public[family], costs, cfg)
            table.append(dict(family=family, arm=title, **asdict(cfg), **results[cfg]))
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=table[0].keys(), lineterminator="\n")
    writer.writeheader()
    for row in table:
        writer.writerow({k: round(v, 6) if type(v) is float else v for k, v in row.items()})
    return text.getvalue(), len(table)


def retention_curve(calls):
    # All lengths, including those outside the GPU model. Serialized address locality only.
    rows = []
    for mib in (512, 4096, 65536, 262144):
        for policy in ("lru", "second"):
            cache = Retention(mib, policy)
            hit = added = total = 0
            for r in calls:
                total += r.prompt
                for k in r.blocks[:(r.prompt - 1) // BLOCK]:
                    if k not in cache.live:
                        break
                    hit += BLOCK
                added += cache.publish(r.blocks)
            rows.append(dict(mib=mib, policy=policy, hit_fraction=hit/total,
                             inserted_gib=added * TOKEN_BYTES * BLOCK / 2**30))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, default=ROOT / "build/frontier/input")
    p.add_argument("--download", action="store_true")
    p.add_argument("--gpu", type=Path, default=ARCHIVE / "gpu.json")
    p.add_argument("--pair", type=Path, default=ARCHIVE / "pair.json")
    p.add_argument("--cut", type=Path, default=ARCHIVE / "cut.json")
    choice = p.add_mutually_exclusive_group(required=True)
    choice.add_argument("--output", type=Path)
    choice.add_argument("--verify", type=Path)
    a = p.parse_args()
    gpu, pair, cut = read(a.gpu), read(a.pair), read(a.cut)
    if cut["calibration"] != sha(a.gpu):
        raise ValueError("Operator run used a different calibration")
    costs = Costs(gpu, pair, cut)
    if gpu["trace_sha256"] != sha(FROZEN):
        raise ValueError("Unexpected local DAG archive")
    paths = inputs(a.input, a.download)
    public = {}
    report = dict(raw={k: dict(url=url, sha256=digest) for k, (url, digest) in FILES.items()},
                  frozen_sha256=sha(FROZEN), gpu_sha256=sha(a.gpu), pair_sha256=sha(a.pair),
                  cut_sha256=sha(a.cut), kv_bytes_per_token=TOKEN_BYTES, domain_tokens=LIMIT,
                  validation=costs.check(gpu, pair),
                  local=local(), coding=coding(paths["coding"]))
    for name in ("toolagent", "conversation"):
        requests = mooncake(paths[name])
        cohort = [r for r in requests if r.prompt + r.output <= LIMIT]
        report[name] = dict(all=describe(requests), simulated=describe(cohort),
                            all_lengths_retention=retention_curve(requests),
                            arrival_groups=len({r.arrival for r in requests}))
        public[name] = cohort
    text, report["rows"] = sweep(public, costs)
    if a.verify:
        saved = read(a.verify / "summary.json")
        if (report != saved["results"] or text.encode() != (a.verify / "sweep.csv").read_bytes()
                or any(sha(ROOT / path) != digest for r in (saved, gpu, pair, cut)
                       for path, digest in r["sources"].items())):
            raise ValueError("Reproduction mismatch")
    else:
        a.output.mkdir(parents=True, exist_ok=False)
        (a.output / "sweep.csv").write_bytes(text.encode())
        sources = ("frontier", "frontier_sim", "frontier_traces", "common", "replay")
        record = manifest([ROOT / f"tools/v2/{x}.py" for x in sources])
        record["command"] = ["python", *sys.argv]
        save(a.output / "summary.json", dict(record, results=report))
    print(f"Verified {report['rows']} rows." if a.verify else f"Wrote {report['rows']} rows.")


if __name__ == "__main__":
    main()
