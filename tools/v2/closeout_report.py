"""Recheck the archived coarse-page pair, interrupted DAG traces and four-slot synthesis."""
import csv
import re
from zipfile import ZipFile

from common import ROOT, read, sha
from dag_board_kit import reference
from dag_native import GraphTrace
from paged_mask_report import verify as verify_masks
from paged_npu_report import blob, digest, native_case
from paged_store_trace import classify, enable, records
from rtl_report import require


EVIDENCE = ROOT / "evidence/v2"
RUNS = ("rows1", "rows4", "board", "baseline", "combined")


def replay_prefix(z, name, oracle, gold):
    run = blob(z, name + "/summary.json")
    samples = blob(z, name + "/numerical.json")
    numbers = {(row["tag"], row["slot"]): row for row in samples}
    require(len(numbers) == len(samples), "Duplicate numerical checkpoint")

    def snapshot(tag, owner, expected):
        row = numbers.pop((tag, owner["slot"]))
        require(owner["generation"] == row["generation"] and owner["task"] == row["task"]
                and row.get("token") == expected.get("token"), "Changed numerical owner or emission")
        return {k: row[k] for k in ("slot_sha256", "logits", "valid_kv") if k in row}

    width = 1 if name == "rows1" else 4
    require(run["row_limit"] == width and run.get("schedule", 0) == (3 if name == "combined" else 0),
            "Wrong scheduling or batch selection")
    trace = GraphTrace(oracle, gold, width)
    events = z.read(name + "/events.log")
    for line in events.decode().splitlines():
        trace.event(line, snapshot)
    require(not numbers and trace.finish is None and trace.pending and "accepted" in trace.pending
            and "available" not in trace.pending and 15 not in trace.published, "Expected an interrupted cold graph")
    w1 = None
    if 10 in trace.published:
        first = min(trace.tools[n["event"]] for n in oracle["nodes"] if n["kind"] == 0 and n["flow"] == 0)
        require(first < trace.published[10] <= trace.commands[-1]["consumed"], "Invalid W1 publication")
        w1 = dict(first_tool=first, published=trace.published[10], cycles=trace.published[10]-first,
                  tokens=trace.messages[10])
    return dict(retired=len(trace.commands), last_consumed=trace.commands[-1]["consumed"],
                outstanding_tag=trace.pending["tag"], checked_rows=len(samples), w1=w1,
                events_sha256=digest(events))


def interrupted(z):
    dep, oracle, _, _, gold, _, _ = reference()
    trials = {n: blob(z, n + "/summary.json") for n in RUNS}
    for name, trial in trials.items():
        require(trial["status"] == "interrupted" and trial["initial_image_sha256"] == dep["inputs"]["dram_0.bin"],
                "Changed cold image or run status")
        require(trial["memory_options"] == ["+axi_seed=7440", "+axi_stall=10", "+axi_lat=8",
                                           "+nat_wdl=12", "+nat_cq=16", "+nat_wq=16"], "Changed native memory model")
        if name in ("rows1", "rows4", "board"):
            require(trial["deployed_hex_sha256"] == dep["deployed_hex_sha256"], "Wrong cold ROM")
    with ZipFile(EVIDENCE/"dag-policy/raw.zip") as policies:
        policy_rom = digest(policies.read("recorded/firmware.hex"))
    require(trials["baseline"]["deployed_hex_sha256"] == policy_rom, "Changed policy ROM")
    for left, right in (("rows1", "rows4"), ("baseline", "combined")):
        require(all(trials[left][key] == trials[right][key] for key in
                    ("build_sha256", "deploy_sha256", "deployed_hex_sha256", "memory_options")),
                "Mismatched concurrent trials")
    runs = {n: replay_prefix(z, n, oracle, gold) for n in RUNS}
    a, b = (runs[n]["w1"] for n in ("rows1", "rows4"))
    require(a and b and a["tokens"] == b["tokens"] and a["first_tool"] == b["first_tool"],
            "Missing matched W1 publication")
    return dict(runs=runs, w1_saved_cycles=a["cycles"]-b["cycles"],
                w1_saved_percent=100*(a["cycles"]-b["cycles"])/a["cycles"])


def active_writes(delta):
    # Both streams start from the same checkpoint. Each address is written
    # once per step. Only byte-enabled differences affect the resulting data.
    table = {}
    for tag, addr, mask, diff, data in records(delta):
        key = tag, addr
        require(key not in table, "Repeated write to an address in one step")
        values = bytes(value for lane, value in zip(enable(diff), data, strict=True) if mask & (1 << lane))
        table[key] = (mask, diff & mask, values)
    return table


def coarse(z):
    folder = EVIDENCE / "paged-native"
    previous = verify_masks(folder)
    with ZipFile(folder/"masked-raw.zip") as base, ZipFile(folder/"stores-raw.zip") as stores:
        pack = blob(base, "pack/summary.json")
        job = blob(stores, "batch.json")
        fine = blob(base, "build/masked/summary.json")
        build = blob(z, "build/coarse/summary.json")
        require(all(build[k] == fine[k] for k in ("rtl_sources", "masked_sw", "verilator", "cxx")),
                "Different hardware or native toolchain")
        cfg = blob(z, "shared/map.json")
        orig = blob(stores, "shared/map.json")
        initial = blob(z, "input/summary.json")
        require(initial["files"]["map.json"] == digest(z.read("shared/map.json"))
                and initial["checkpoint_sha256"] == pack["checkpoint_sha256"], "Wrong input mapping")
        require(all(cfg[k] == orig[k] for k in ("initial_lengths", "shared_prefixes", "first_kv", "layer_stride")),
                "Different logical prefixes")
        require(cfg["mappings"] == [[i, 0, i, 1] for i in range(4)] and
                cfg["active_bytes"] == 4*cfg["frame_bytes"], "Unexpected 256-token physical ownership")
        replay = blob(z, "replay/summary.json")
        gold = blob(z, "shared/software/summary.json")
        run = blob(z, "coarse/summary.json")
        require(replay["page_tokens"] == gold["page_tokens"] == 256
                and replay["trace_sha256"] == run["kv_writes_sha256"] and replay["frame_hashes"] == gold["frame_hashes"]
                and replay["checkpoint_sha256"] == pack["checkpoint_sha256"]
                and replay["numerical"] == blob(base, "masked-software/summary.json")["numerical"],
                "Different full physical pool or logical slots")
        delta = z.read("coarse.delta")
        require(classify(delta, cfg, job["launches"]) == replay["fields"] == previous["store_fields"] and
                active_writes(delta) == active_writes(base.read("masked.delta")), "Different enabled KV writes")
        wide = native_case(z, z, pack, job, "coarse", "coarse", "mapped", "shared", fast_reads=True,
                           masked_store_counts=replay["counts"], page_tokens=256)
    small = previous["arms"]["masked"]
    require(wide["physical_write_beat_bytes"] == small["physical_write_beat_bytes"], "Changed physical write volume")
    return dict(page16=small, page256=wide, enabled_writes=replay["counts"]["beats"],
                issued_int8_macs=job["issued_int8_macs"], shared_frames_256=0,
                service_saved_percent=100*(small["cycles"]-wide["cycles"])/small["cycles"],
                active_bytes_ratio=wide["mapped_frame_bytes"]/small["mapped_frame_bytes"])


def verify_archive(folder, stem, audit):
    path = EVIDENCE / folder
    report = read(path/(stem+".json"))
    archive = path/(stem+"-raw.zip")
    require(report["status"] == ("interrupted" if stem == "interrupted" else "passed"), "Wrong result status")
    require(sha(archive) == report["raw_sha256"], "Changed archive " + stem)
    with ZipFile(archive) as z:
        result = audit(z)
    require(result == report["result"], "Changed measurements " + stem)
    return result


def synthesis():
    path = EVIDENCE / "dag-board"
    r = read(path/"service-synthesis.json")
    require(r["status"] == "synthesized" and r["archive_sha256"] == sha(path/"service-synthesis.zip"),
            "Missing digital synthesis evidence")
    with ZipFile(path/"service-synthesis.zip") as z:
        for name, expected in r["reports"].items():
            require(digest(z.read(name)) == expected, "Changed synthesis report " + name)
        require(digest(z.read("vivado.log")) == r["log_sha256"] and
                r["firmware_sha256"] == reference()[0]["deployed_hex_sha256"], "Different ROM or synthesis log")
        util = z.read("utilization.rpt").decode(errors="replace")
        for name, count in r["utilization"].items():
            row = re.search(r"^\|\s*"+re.escape(name)+r"\s*\*?\s*\|\s*([\d.]+)", util, re.M)
            require(row and float(row[1]) == count, "Changed resource count " + name)
        lines = z.read("timing.rpt").decode(errors="replace").splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip().startswith("WNS(ns)"))
        values = lines[start+2].split()
        require([float(values[i]) for i in (0,4)] == [r["wns_ns"], r["whs_ns"]], "Different estimated timing")
    return r["utilization"]


def verify_claims():
    folder = ROOT/"docs/report"
    with (folder/"claims.csv").open(encoding="utf8", newline="") as stream:
        claims = list(csv.DictReader(stream))
    ids = {row["ID"] for row in claims}
    require(len(ids) == len(claims) and {"C18", "C19", "C20", "C21"} <= ids, "Missing or duplicate claim")
    for row in claims:
        source = ROOT/row["仓库根相对来源"]
        require(sha(source) == row["来源 SHA256"], "Changed source for " + row["ID"])
    for name in ("performance", "correctness", "resources"):
        with (folder/"tables"/(name+".csv")).open(encoding="utf8", newline="") as stream:
            for row in csv.DictReader(stream):
                require(row.get("ID", row.get("claim")) in ids, "Unmapped table row in " + name)
    return len(claims)


if __name__ == "__main__":
    graph = verify_archive("cold-native", "interrupted", interrupted)
    pages = verify_archive("paged-native", "coarse", coarse)
    print("Interrupted traces, retired commands", {k: v["retired"] for k, v in graph["runs"].items()})
    print("W1 publication cycles saved", graph["w1_saved_cycles"])
    print("Matched enabled KV writes", pages["enabled_writes"])
    print("Digital service synthesis", synthesis())
    print("Verified report claim sources", verify_claims())
