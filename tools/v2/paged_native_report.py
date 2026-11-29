"""Verify real NPU write enables, physical page contents and integrated native memory traffic."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from common import ROOT,read,save,sha
from paged_store_trace import classify,encode,restore
from paged_writeback import validate_map
from rtl_report import add,receipt
from w1_rtl import check


def blob(z,key):
    return json.loads(z.read(key))


def audit_stores(z):
    capture=blob(z,"capture/summary.json");build=blob(z,"capture-build/summary.json")
    check(hashlib.sha256(z.read("observer.sv")).hexdigest()==build["rtl_sources"]["tb/v2/tb_agent_batch.sv"] and
          capture["build_sha256"]==build["original_summary_sha256"],"Different passive capture")
    with ZipFile(ROOT/"evidence/v2/four-worker-batch/raw.zip") as prior:
        baseline=json.loads(prior.read("batch/summary.json"))
        check(all(capture[k]==baseline[k] for k in ("counters","total","numeric","issued_int8_macs","matrix_operand_bytes")),
              "Passive monitor changed the native computation or timing")
    plan=blob(z,"batch.json");delta=z.read("writebacks.delta");output={}
    for group in ("private","shared"):
        cfg=blob(z,group+"/map.json");validate_map(cfg)
        gold=blob(z,group+"/software/summary.json");rtl=blob(z,group+"/rtl/summary.json")
        fields=classify(delta,cfg,plan["launches"]);counts=Counter()
        for r in fields.values():counts.update(r)
        check(fields==gold["fields"] and dict(counts)==gold["counts"] and len(gold["numerical"])==8 and
              all(r["slot_sha256"]==next(a["slot_sha256"] for a in plan["expected"] if a["step"]==r["tag"]-1 and a["slot"]==r["slot"])
                  for r in gold["numerical"]),"Native byte ownership or complete slot disagrees with independent reference")
        check(gold["share"]==cfg["share"]==(group=="shared") and
              gold["trace_sha256"]==rtl["trace_sha256"]==capture["kv_writes_sha256"] and rtl["frame_hashes"]==gold["frame_hashes"],
              "Different physical input or output pool")
        log=z.read(group+"/events.log").decode().split()
        keys=("virtual_writes","cycles","validation_reads","verification_reads","physical_writes","strobed_bytes")
        pmu=dict(zip(keys,map(int,log[1:]),strict=True))
        check(log[0]=="PAGED_WRITE_PASS" and pmu==rtl["counts"] and pmu["virtual_writes"]==counts["beats"] and
              pmu["strobed_bytes"]==counts["append"],"Incorrect physical write accounting")
        output[group]=dict(bytes=cfg["active_bytes"],pmu=pmu,frame_hashes=gold["frame_hashes"])
    check(output["private"]["pmu"]==output["shared"]["pmu"],"Changed write workload")
    fault=blob(z,"fault/summary.json")
    check(z.read("fault/events.log").decode().split()==["PAGED_WRITE_FAULT_PASS","127","1","4"] and fault["fault_window"]==[127,1,4],
          "Missing published/padding rejection or pending physical write")
    replay=blob(z,"lossless.json")
    check(replay["delta_sha256"]==hashlib.sha256(delta).hexdigest() and replay["restored_text_sha256"]==capture["kv_writes_sha256"],
          "Mismatched lossless trace")
    return dict(counts=dict(counts),fields=fields,cases=output,late_write_hold_cycles=127,full_trace_sha256=capture["kv_writes_sha256"],
                checkpoint_sha256=gold["checkpoint_sha256"],capture_work_macs=capture["issued_int8_macs"])


def stores(a,out):
    out.mkdir(parents=True,exist_ok=False)
    seed=a.isa/"checkpoint.bin";trial=read(a.isa/"summary.json");check(sha(seed)==trial["checkpoint_sha256"],"Wrong initial KV")
    cfg=read(a.shared_input/"map.json");trace=a.trace/"kv-writes.txt";delta=encode(trace,seed,cfg)
    restored=restore(delta,seed,cfg);check(restored==sha(trace),"Unable to reproduce exact write address, masks and values")
    with ZipFile(out/"stores-raw.zip","x") as z:
        receipt(z,"capture",a.trace);receipt(z,"capture-build",a.trace_build);receipt(z,"write-build",a.write_build)
        add(z,"observer.sv",(a.trace_build/"observer-source.sv").read_bytes())
        add(z,"batch.json",(a.pack/"batch.json").read_bytes());add(z,"writebacks.delta",delta)
        add(z,"lossless.json",json.dumps(dict(restored_text_sha256=restored,delta_sha256=hashlib.sha256(delta).hexdigest(),
            initial_checkpoint_sha256=sha(seed),original_bytes=trace.stat().st_size)).encode())
        for name,source,gold,rtl in (("private",a.private_input,a.private_gold,a.private_run),("shared",a.shared_input,a.shared_gold,a.shared_run)):
            add(z,name+"/map.json",(source/"map.json").read_bytes())
            receipt(z,name+"/software",gold);receipt(z,name+"/rtl",rtl)
            add(z,name+"/events.log","\n".join(l for l in (rtl/"simulation.log").read_text().splitlines() if l.startswith("PAGED_WRITE_PASS")).encode())
        receipt(z,"fault",a.fault);add(z,"fault/events.log","\n".join(l for l in (a.fault/"simulation.log").read_text().splitlines() if l.startswith("PAGED_WRITE_FAULT_PASS")).encode())
    with ZipFile(out/"stores-raw.zip") as z:result=audit_stores(z)
    save(out/"stores.json",dict(status="passed",scope="actual native writes to all four KV planes; standalone physical translation and verification",
         raw_sha256=sha(out/"stores-raw.zip"),result=result))
    return result


def verify_stores(out):
    r=read(out/"stores.json");check(r["raw_sha256"]==sha(out/"stores-raw.zip"),"Changed native writeback evidence")
    with ZipFile(out/"stores-raw.zip") as z:result=audit_stores(z)
    check(result==r["result"],"Changed store analysis")
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("stores")
    for n in ("isa","pack","trace","trace-build","write-build","private-input","shared-input","private-gold","shared-gold",
              "private-run","shared-run","fault","output"):c.add_argument("--"+n,type=Path,required=True)
    s.add_parser("verify-stores").add_argument("--output",type=Path,required=True)
    restore_cmd=s.add_parser("restore-writes")
    for n in ("checkpoint","trace","output"):restore_cmd.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve()
    if a.action=="restore-writes":
        r=verify_stores(out);check(sha(a.checkpoint)==r["checkpoint_sha256"],"Wrong warm checkpoint")
        with ZipFile(out/"stores-raw.zip") as z:
            check(restore(z.read("writebacks.delta"),a.checkpoint,blob(z,"shared/map.json"),a.trace)==r["full_trace_sha256"],"Bad trace reconstruction")
        print(r["full_trace_sha256"])
    else:print((stores(a,out) if a.action=="stores" else verify_stores(out))["counts"])
