"""Replay native QoS, cache and physical DDR counters against the four-Worker checkpoint."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
from zipfile import ZipFile

from common import ROOT, read, save, sha
from paged_native_report import blob
from rtl_report import add, numeric_log, receipt
from w1_prefill import routed_pair
from w1_rtl import check


RTL = ("rtl/v2/rkv_paged_reader.sv", "rtl/v2/rkv_native_kv_pager.sv", "tb/v2/tb_agent_batch.sv")
CASES = (("raw", "legacy", "raw", "private"), ("linear", "legacy", "linear", "private"),
         ("private", "legacy", "mapped", "private"), ("shared", "legacy", "mapped", "shared"),
         ("registered", "pipe", "mapped", "shared"), ("fast", "fast", "mapped", "shared"))
CQ = ("device_service_cycles", "npu_cycles", "mxu_advances", "read_beats", "write_beats")
PHYSICAL = ("read_beats", "write_beats", "kv_gather_reads", "kv_validation_reads", "kv_scatter_writes", "kv_strobed_bytes")
GOLD = ROOT / "evidence/v2/paged-native"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_tokens(words):
    return [struct.unpack(">f", bytes.fromhex(word.zfill(8)))[0] for word in words]


def counters(lines, marker, fields):
    rows = [list(map(int, words[1:])) for words in lines if words[0] == marker]
    check([r[0] for r in rows] == [1, 2], "Unexpected native sampling tags for " + marker)
    return [dict(zip(fields, values[1:], strict=True)) for values in rows]


def native_case(z, stores, pack, job, label, build_name, mode, group, *, fast_reads=None, masked_store_counts=None, page_tokens=16):
    run = blob(z, label + "/summary.json")
    build = blob(z, "build/" + build_name + "/summary.json")
    cfg = blob(stores, group + "/map.json")
    gold = blob(stores, group + "/software/summary.json")
    check(run["build_sha256"] == build["original_summary_sha256"] and
          run["pack_sha256"] == pack["original_summary_sha256"] and pack["checkpoint_sha256"] == gold["checkpoint_sha256"],
          "Different native binary or checkpoint")
    check(run["map_sha256"] == digest(stores.read(group + "/map.json")) and run["active_frame_bytes"] == cfg["active_bytes"] and
          run["frame_golden_sha256"] == gold["original_summary_sha256"] and
          (run["mode"], run["sharing"], run["page_cache"]) == (mode, cfg["share"], True), "Changed physical map or mode")
    expected_fast=build_name=="fast" if fast_reads is None else fast_reads
    check(build["kv_pager"] and build["page_tokens"] == cfg["page_tokens"] == page_tokens and
          bool(build.get("register_map")) == (build_name != "legacy") and bool(build.get("fast_reads")) == expected_fast,
          "Incorrect elaboration")
    for f in RTL:
        check(digest(z.read("build/" + build_name + "/" + Path(f).name)) == build["rtl_sources"][f], "Native source differs: " + f)
    expected_options = ["+axi_seed=7440", "+axi_stall=10", "+axi_lat=8", "+nat_wdl=12", "+nat_cq=16", "+nat_wq=16",
                        "+page_mode=" + str(("raw", "linear", "mapped").index(mode)), "+page_cache=1"]
    check(blob(z, label + "/options.json") == expected_options, "Different DDR or paging conditions")
    lines = [line.split() for line in z.read(label + "/events.log").decode().splitlines()]
    check([w for w in lines if w[0] == "BATCH_CHECK"] == [["BATCH_CHECK", "1"], ["BATCH_CHECK", "2"]] and
          lines[-1] == ["BATCH_RTL_PASS", "2"], "Missing native numerical pause or completion")
    cq = counters(lines, "BATCH_CQ", CQ)
    physical = counters(lines, "BATCH_PHYSICAL", PHYSICAL)
    totals = {k: sum(row[k] for row in cq) for k in CQ}
    observed = {k: sum(row[k] for row in physical) for k in PHYSICAL}
    check(cq == run["counters"] and physical == run["physical"] and totals == run["total"] and
          totals["mxu_advances"] == job["mxu_advances"] and
          all(run[k] == job[k] for k in ("issued_int8_macs", "matrix_operand_bytes")), "Mismatch in native counters or work")
    outputs = [w for w in lines if w[0] == "BATCH_ROW"]
    check(len(outputs) == len(run["numeric"]) == len(job["expected"]) == 8, "Incomplete numerical output")
    for words, row, ref in zip(outputs, run["numeric"], job["expected"], strict=True):
        tag, slot = map(int, words[1:3])
        launch = job["launches"][tag-1]
        src = launch["tokens"][launch["slots"].index(slot)]
        check((tag-1, slot) == (ref["step"], ref["slot"]) and read_tokens(words[3:]) == [src, ref["token"]] and
              row == dict(tag=tag, slot=slot, input=src, token=ref["token"]), "Native greedy feedback differs")
    if mode == "mapped":
        check(run["physical_frame_hashes"] == gold["frame_hashes"] and len(gold["frame_hashes"]) == 2,
              "Complete physical frames differ after native computation")
    if mode != "raw":
        counts=masked_store_counts if masked_store_counts is not None else gold["counts"]
        check(observed["kv_strobed_bytes"] == counts["append"] and
              (observed["kv_scatter_writes"]>0 if masked_store_counts is not None else observed["kv_scatter_writes"]==counts["beats"]),
              "Private suffix writes changed")
    else:
        check(all(observed[k] == 0 for k in PHYSICAL[2:]) and
              all(observed[k] == totals[k] for k in PHYSICAL[:2]), "Bypass changed native transactions")
    fast = {}
    if build.get("fast_reads"):
        samples = counters(lines, "BATCH_FAST", ("forwarded", "padding"))
        check(samples == run["fast_reads"], "Fast path counters differ")
        fast = {k: sum(r[k] for r in samples) for k in samples[0]}
    return dict(cycles=totals["device_service_cycles"], npu_cycles=totals["npu_cycles"],
                mxu_advances=totals["mxu_advances"], physical=observed, physical_read_bytes=64*observed["read_beats"],
                physical_write_beat_bytes=64*observed["write_beats"], mapped_frame_bytes=cfg["active_bytes"] if mode=="mapped" else None,
                fast=fast, command_counters=cq)


def audit(z):
    metadata = read(GOLD / "stores.json")
    check(sha(GOLD / "stores-raw.zip") == metadata["raw_sha256"], "Changed independent physical store replay")
    pack = blob(z, "pack/summary.json")
    with ZipFile(GOLD / "stores-raw.zip") as stores:
        check(digest(stores.read("batch.json")) == pack["inputs"]["batch.json"], "Different four-Worker schedule")
        job = blob(stores, "batch.json")
        runs = {row[0]: native_case(z, stores, pack, job, *row) for row in CASES}
    protocol = z.read("protocol/events.log").decode().splitlines()
    check(protocol == ["NATIVE_FAST_READ_PASS 1 1 4", "NATIVE_KV_PAGER_PASS 1 1 1 4 127"], "Missing ordered padding or stalled transfer")
    build = blob(z, "build/fast/summary.json")
    proto = blob(z, "protocol/summary.json")
    check(all(proto["rtl_sources"][f] == build["rtl_sources"][f] for f in RTL[:2]), "Directed check used a different bridge")
    masks = blob(z, "mask/summary.json")
    for mode, expected in ((0, [0,48,48,3072]), (1, [1,0,48,54])):
        witness = z.read(f"mask/{mode}.log").decode().split()
        check(witness[0] == "NATIVE_SW_MASK_PASS" and list(map(int,witness[1:])) == expected == masks["runs"][str(mode)]["values"],
              "Byte-enable or split-handshake witness changed")
    return dict(runs=runs, issued_int8_macs=job["issued_int8_macs"], matrix_operand_bytes=job["matrix_operand_bytes"],
                physical_capacity_saved_bytes=runs["private"]["mapped_frame_bytes"]-runs["shared"]["mapped_frame_bytes"],
                legacy_shared_saved_cycles=runs["private"]["cycles"]-runs["shared"]["cycles"],
                legacy_protocol_witness=sha(GOLD / "admission-raw.zip"), seed=7440, stall_percent=10)


def collect(a):
    out = a.output
    with ZipFile(out / "npu-raw.zip", "x") as z:
        receipt(z, "pack", a.pack)
        for name in ("legacy", "pipe", "fast"):
            folder = getattr(a,name+"_build")
            source = receipt(z, "build/"+name, folder)
            for f in RTL:
                file = folder / Path(f).name
                if not file.is_file():
                    file = ROOT / f
                check(sha(file) == source["rtl_sources"][f], "Provide the exact RTL used by the executable")
                add(z, "build/"+name+"/"+file.name, file.read_bytes())
        for label, _, _, _ in CASES:
            folder = getattr(a,label)
            info = receipt(z, label, folder)
            options = [w for w in info["simulation_command"] if w.startswith(("+axi_", "+nat_", "+page_"))]
            add(z, label+"/options.json", json.dumps(options).encode())
            numeric_log(z, label+"/events.log", folder/"simulation.log", ("BATCH_",))
        receipt(z, "protocol", a.protocol)
        numeric_log(z, "protocol/events.log", a.protocol/"simulation.log", ("NATIVE_",))
        receipt(z, "mask", a.mask)
        for mode in (0,1):
            numeric_log(z, f"mask/{mode}.log", a.mask/f"mode{mode}"/"events.log", ("NATIVE_SW_MASK_PASS ",))
    with ZipFile(out/"npu-raw.zip") as z:
        result = audit(z)
    save(out/"npu.json", dict(status="passed", scope="warm four-Worker two-step batch, native RTL, no host scheduling window",
                              raw_sha256=sha(out/"npu-raw.zip"), result=result))
    return result


def verify(out):
    saved = read(out/"npu.json")
    check(sha(out/"npu-raw.zip") == saved["raw_sha256"], "Integrated native archive changed")
    with ZipFile(out/"npu-raw.zip") as z:
        result = audit(z)
    check(saved["result"] == result, "Changed native traffic or computation")
    return result


def audit_area(z):
    legacy = routed_pair(z, (("early", "pager16"), ("early_pipe", "pager16pipe")))
    fixed = routed_pair(z, (("fixed_pipe", "pager16pipe"), ("fixed_fast", "pager16fast")))
    for label in ("early","early_pipe","fixed_pipe","fixed_fast"):
        cfg = blob(z, "ooc/"+label+"/summary.json")
        check(cfg["metrics"]["period_ns"]=="20.000" and cfg["metrics"]["part"]=="xcvu440-flga2892-1-c",
              "Wrong VU440 constraints")
        rtl=z.read("ooc/"+label+"/bind.log").decode()
        generics={k:int(bits,2) for k,bits in re.findall(r"Parameter (\w+) bound to: \d+'s?b([01]+)",rtl)}
        check("synthesizing module 'rkv_native_kv_pager'" in rtl and generics.get("P")==16 and
              generics.get("REGISTER_MAP")==int(label!="early") and generics.get("FAST_READS",0)==int(label=="fixed_fast"),
              "Wrong physical top or elaborated page bridge")
    return dict(register_translation=legacy, fast_reads=fixed)


def area(a):
    out=a.output
    with ZipFile(out/"npu-area-raw.zip","x") as z:
        for name in ("early","early_pipe","fixed_pipe","fixed_fast"):
            folder=getattr(a,name);prefix="ooc/"+name+"/"
            info=receipt(z,prefix[:-1],folder,status="routed")
            check(sha(folder/"routed.dcp")==info["checkpoint_sha256"],"Changed native routed checkpoint")
            for f in (*info["reports"],"metrics.tsv"):
                add(z,prefix+f,(folder/f).read_bytes())
            lines=(folder/"vivado.log").read_text(errors="replace").splitlines()
            start=next(i for i,l in enumerate(lines) if "synthesizing module 'rkv_native_kv_pager'" in l)
            end=next(i for i in range(start+1,len(lines)) if "synthesizing module " in lines[i])
            add(z,prefix+"bind.log",("\n".join(lines[start:end])+"\n").encode())
    with ZipFile(out/"npu-area-raw.zip") as z:
        result=audit_area(z)
    save(out/"npu-area.json",dict(status="routed",scope="paired native bridge on VU440, 20 ns, zero external IO delays",
                                  raw_sha256=sha(out/"npu-area-raw.zip"),result=result))
    return result


def verify_area(out):
    saved=read(out/"npu-area.json")
    check(sha(out/"npu-area-raw.zip")==saved["raw_sha256"],"Changed native bridge route archive")
    with ZipFile(out/"npu-area-raw.zip") as z:
        result=audit_area(z)
    check(saved["result"]==result,"Changed native bridge area or timing")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action",required=True)
    c = sub.add_parser("collect")
    for name in ("pack","legacy-build","pipe-build","fast-build",*(r[0] for r in CASES),"protocol","mask"):
        c.add_argument("--"+name,type=Path,required=True)
    route=sub.add_parser("area")
    for name in ("early","early-pipe","fixed-pipe","fixed-fast"):
        route.add_argument("--"+name,type=Path,required=True)
    for cmd in (c,sub.add_parser("verify"),route,sub.add_parser("verify-area")):
        cmd.add_argument("--output",type=Path,required=True)
    a = p.parse_args()
    if a.action in ("area","verify-area"):
        result=area(a) if a.action=="area" else verify_area(a.output)
        print({k:v["delta"] for k,v in result.items()})
    else:
        result=collect(a) if a.action=="collect" else verify(a.output)
        print({k:v["cycles"] for k,v in result["runs"].items()})
