"""Audit the frozen DDR allocation and recompute M1 timing from individual RTL launches."""
import argparse
from collections import defaultdict
from pathlib import Path

from common import ROOT, manifest, read, save, sha

LAYOUT = ROOT / "configs/m1/layout.json"
HOST = ROOT / "configs/m1/host-control.json"
G2 = ROOT / "evidence/g2/simulation-metrics.json"
DDR = ROOT / "evidence/board-20261108/ddr/qualification-summary.json"


def memory_map(cfg, host, model):
    ranges = []
    def region(name, start, length):
        if start < 0 or length <= 0 or start + length > cfg["logical_bytes"]:
            raise ValueError(f"Invalid DDR range: {name}")
        ranges.append((start, start + length, name))

    for i, (start, size) in enumerate(cfg["scratch_restore"]):
        region(f"workspace_{i}", start, size)
    for i, (start, size) in enumerate(cfg["immutable_regions"]):
        region(f"immutable_model_and_tables_{i}", start, size)
    token_size = model["num_hidden_layers"] * model["num_key_value_heads"] * (2 * model["head_dim"] + 8)
    prefix = cfg["prefix_bytes"]
    if token_size * cfg["prefix_tokens"] != prefix or 3 * prefix != cfg["object_bytes"]:
        raise ValueError("Native KV geometry differs from the sealed prefix and two tails")
    cursor = cfg["kv_base"]
    for name in ("prefix", "private_0", "private_1"):
        region(name, cursor, prefix)
        cursor += prefix
    reserve = cfg["pool_bytes"] - cfg["object_bytes"]
    if reserve < 0:
        raise ValueError("Fixed object exceeds reserved pool")
    if reserve:
        region("unused_within_reserved_pool", cursor, reserve)
    for name, prog in cfg["programs"].items():
        artifact = ROOT / f"assets/reference/{name}.bin"
        if prog["address"] + prog["bytes"] > cfg["cold_image_bytes"] or (
            artifact.stat().st_size != prog["bytes"] or sha(artifact) != prog["sha256"]
        ):
            raise ValueError(f"Frozen program identity or extent mismatch: {name}")
        region(name + "_program", prog["address"], prog["bytes"])
    scratch = sum(size for _, size in cfg["scratch_restore"])
    if cfg["scratch_template_base"] < cfg["cold_image_bytes"]:
        raise ValueError("Cold image overlaps the restore template")
    region("restore_template", cfg["scratch_template_base"], scratch)

    intervals = []
    end = 0
    def emit(start, stop, name):
        if start < stop:
            intervals.append({"start": start, "end_exclusive": stop, "bytes": stop-start, "owner": name})
    for start, stop, name in sorted(ranges):
        if start < end:
            raise ValueError(f"Overlapping DDR ranges before {name}")
        boundary = max(end, min(start, cfg["cold_image_bytes"]))
        emit(end, boundary, "cold_image_padding")
        emit(boundary, start, "unassigned")
        emit(start, stop, name)
        end = stop
    emit(end, cfg["logical_bytes"], "unassigned")
    if host["control_base"] < cfg["logical_bytes"] or host["mailbox_alias_base"] < cfg["logical_bytes"]:
        raise ValueError("Host control aperture overlaps logical DDR")
    for key, size in (("logits_address", cfg["logits_bytes"]), ("result_address", 8),
                      ("prompt_address", cfg["prefix_tokens"] * 4)):
        if not any(a <= cfg[key] and cfg[key] + size <= a+n for a,n in cfg["scratch_restore"]):
            raise ValueError(f"{key} escapes the restorable workspace")
    return {"intervals": intervals, "logical_bytes": cfg["logical_bytes"],
            "cold_image_bytes": cfg["cold_image_bytes"], "host_csr_base": host["control_base"],
            "host_mailbox_alias": host["mailbox_alias_base"], "kv_bytes_per_token": token_size,
            "pool_bytes": cfg["pool_bytes"], "occupied_object_bytes": cfg["object_bytes"],
            "unused_pool_bytes": reserve, "independent_512_token_slots_in_replanned_pool":
                cfg["pool_bytes"] // (token_size * 512),
            "release_write_bytes": 2 * prefix + scratch,
            "retire_write_bytes": cfg["object_bytes"] + scratch, "restore_read_bytes": scratch}


def rtl_intervals(raw, cfg):
    ops = {cfg["operations"][name]: name for name in ("BUILD", "DECODE")}
    phases = defaultdict(list)
    last = 0
    for index, row in enumerate(raw["tasks"]):
        cycles = row["completion"] - row["launch"]
        if (row["task"] != index or row["launch"] < last or cycles <= 0 or
                cycles != row["interval_cycles"] or row["op"] not in ops):
            raise ValueError(f"Invalid launch/completion event {index}")
        phases[ops[row["op"]]].append(cycles)
        last = row["completion"]
    counters = raw["counters"]
    total = counters["cycles"]
    active = sum(map(sum, phases.values()))
    outside = total - active
    if (len(raw["tasks"]) != counters["launches"] or last > total or
            outside != raw["outside_launch_completion_cycles"]):
        raise ValueError("RTL event intervals do not reconcile with the measurement window")
    return {"boundary": "M1 G2 RTL launch to completion; native requests", "window_cycles": total,
            "phases": {op: {"count": len(xs), "sum_cycles": sum(xs),
                            "min_cycles": min(xs), "max_cycles": max(xs)} for op,xs in phases.items()},
            "outside_interval_cycles": outside, "outside_fraction": outside / total,
            "speedup_if_all_outside_cycles_removed": total / active,
            "native_read_bytes": counters["npu_read_bytes"], "native_write_bytes": counters["npu_write_bytes"],
            "between_pair_cycles": raw["reuse_between_pairs_cycles"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True, type=Path)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    model = ROOT / "models/Qwen3-0.6B-hf/config.json"
    cfg, board = read(LAYOUT), read(DDR)
    audit = memory_map(cfg, read(HOST), read(model))
    audit["historical_full_2gib_data_passed"] = board["full_2gib_data_passed"]
    audit["historical_bit_sha256"] = board["bit_sha256"]
    save(a.output / "memory_map.json", audit)
    timing = rtl_intervals(read(G2), cfg)
    save(a.output / "rtl_intervals.json", timing)
    inputs = [LAYOUT, HOST, model, G2, DDR, Path(__file__).resolve(), ROOT / "tools/v2/common.py"]
    save(a.output / "manifest.json", {**manifest(inputs), "status": "passed",
         "experiment": "WP-00", "source_tag": "v0.2.0-board-evidence",
         "outputs": {p.name: sha(p) for p in sorted(a.output.iterdir())}})
    print(f"{audit['kv_bytes_per_token']} B/token; {timing['outside_fraction']:.3%} outside RTL task intervals")


if __name__ == "__main__":
    main()
