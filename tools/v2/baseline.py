"""Audit the frozen DDR allocation and recompute M1 timing from individual RTL launches."""
import argparse
from collections import defaultdict
from pathlib import Path
import re
from statistics import median

from common import ROOT, manifest, read, save, sha

LAYOUT = ROOT / "configs/m1/layout.json"
HOST = ROOT / "configs/m1/host-control.json"
G2 = ROOT / "evidence/g2/simulation-metrics.json"
DDR = ROOT / "evidence/board-20261108/ddr/qualification-summary.json"
QUALIFIER = ROOT / "platform/m1/prodigy/rkv_ddr_qualifier.v"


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


def ddr_qualification(board, limit):
    """MB01 historical qualifier: 3 reads, 2 full writes and one half-strobe write per block."""
    hertz = int(re.search(r"CYCLES_PER_SECOND\s*=\s*32'd(\d+)", QUALIFIER.read_text(encoding="utf-8"))[1])
    rows = []
    for step in board["steps"]:
        if step["name"] not in {"full-2gib", "stress-30min"}:
            continue
        r = step["result"]
        blocks = r["rounds"] * r["blocks"]
        if (step["status"] != "passed" or r["base"] != 0 or 64*r["blocks"] != limit or
                r["per_channel_count"] != 3*blocks or r["cycles"] <= 0):
            raise ValueError(f"Qualification counters disagree: {step['name']}")
        read_bytes, write_bytes = 3*64*blocks, (2*64+32)*blocks
        rows.append(dict(name=step["name"], rounds=r["rounds"], ui_cycles=r["cycles"],
                         ui_hz=hertz, read_bytes=read_bytes, strobed_write_bytes=write_bytes,
                         beat_bytes=6*64*blocks, active_payload_Bps=(read_bytes+write_bytes)*hertz/r["cycles"]))
    if len(rows) != 2:
        raise ValueError("Missing full-range or stress qualification")
    return rows


def monitored_events(directory, target, marker):
    summary = read(directory / "summary.json")
    log = directory / "simulation/stdout.log"
    receipt = read(directory / "simulation/command.json")
    if (summary["status"] != "passed" or summary["target"] != target or receipt["returncode"] != 0 or
            receipt["stdout.log_sha256"] != sha(log)):
        raise ValueError(f"Unverified RTL simulation: {directory}")
    events = [line.split() for line in log.read_text(encoding="utf-8").splitlines() if line.startswith(marker)]
    if not events:
        raise ValueError(f"Missing monitor {marker} in {log}")
    return events, {"log_sha256": sha(log), "inputs": read(directory / "inputs.json")}


def mailbox_stats(directory):
    rows, result = monitored_events(directory, "mailbox", "MB07_")
    submissions, attempts = [], []
    last_ring = None
    for label, *fields in rows:
        values = [int(x) for x in fields]
        if label == "MB07_RING":
            last_ring = values
        elif label in {"MB07_SUBMIT", "MB07_ACK_ATTEMPT"}:
            cycle, serial, delta = values[0], values[1], values[-1]
            submit = label == "MB07_SUBMIT"
            if last_ring != [cycle-delta, serial, 1 if submit else 2]:
                raise ValueError("Mailbox event has no matching doorbell")
            (submissions if submit else attempts).append(delta)
    result["events"] = [" ".join(row) for row in rows]
    for key, xs in (("doorbell_to_command", submissions), ("doorbell_to_ack_attempt", attempts)):
        result[key] = dict(samples=len(xs), min_cycles=min(xs), median_cycles=median(xs), max_cycles=max(xs))
    return result


def cleaner_stats(directory, layout):
    rows, result = monitored_events(directory, "cleaner", "MB05_DONE ")
    result["completions"] = []
    for label, cycle, mode, delta, reads, writes in rows:
        name = {"0": "release", "1": "retire"}[mode]
        if (int(reads)*128 != layout["restore_read_bytes"] or
                int(writes)*128 != layout[name+"_write_bytes"]):
            raise ValueError("Retired cleaner traffic differs from layout")
        result["completions"].append(dict(mode=name, done_cycle=int(cycle), elapsed_cycles=int(delta),
                                          read_bytes=int(reads)*128, write_bytes=int(writes)*128))
    if [r["mode"] for r in result["completions"]] != ["release", "retire"]:
        raise ValueError("Expected both complete cleaning operations")
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--mailbox-run", type=Path)
    p.add_argument("--cleaner-run", type=Path)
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
    save(a.output / "ddr_qualification.json", ddr_qualification(board, cfg["logical_bytes"]))
    if a.mailbox_run:
        save(a.output / "mailbox.json", mailbox_stats(a.mailbox_run))
    if a.cleaner_run:
        save(a.output / "cleaner.json", cleaner_stats(a.cleaner_run, audit))
    inputs = [LAYOUT, HOST, model, G2, DDR, QUALIFIER, Path(__file__).resolve(), ROOT / "tools/v2/common.py"]
    save(a.output / "manifest.json", {**manifest(inputs), "status": "passed",
         "experiment": "WP-00", "source_tag": "v0.2.0-board-evidence",
         "outputs": {p.name: sha(p) for p in sorted(a.output.iterdir())}})
    print(f"{audit['kv_bytes_per_token']} B/token; {timing['outside_fraction']:.3%} outside RTL task intervals")


if __name__ == "__main__":
    main()
