"""Separate the effect of direct reads and native byte enables on the same corrected physical pager."""
import argparse
from collections import Counter
import json
from pathlib import Path
from zipfile import ZipFile
from common import ROOT,read,save,sha
from native_sw_mask import ADAPTER,source as masked_adapter
from paged_npu_report import RTL,blob,digest,native_case,verify as verify_history
from paged_store_trace import classify,encode,restore
from rtl_report import add,numeric_log,receipt
from w1_rtl import check

ARMS=("registered","fast","masked")


def audit(z,out):
    prior=verify_history(out)
    pack=blob(z,"pack/summary.json");gold=blob(z,"masked-software/summary.json")
    with ZipFile(out/"stores-raw.zip") as stores:
        job=blob(stores,"batch.json");mapping=blob(stores,"shared/map.json")
        check(pack["inputs"]["batch.json"]==digest(stores.read("batch.json")) and
              gold["frame_hashes"]==blob(stores,"shared/software/summary.json")["frame_hashes"] and
              gold["trace_sha256"]==blob(z,"masked/summary.json")["kv_writes_sha256"],"Changed independent masked write reference")
        fields=classify(z.read("masked.delta"),mapping,job["launches"]);counts=Counter()
        for row in fields.values():counts.update(row)
        check(dict(counts)==gold["counts"] and fields==gold["fields"] and len(gold["numerical"])==8 and
              all(r["slot_sha256"]==next(n["slot_sha256"] for n in job["expected"] if n["slot"]==r["slot"] and n["step"]+1==r["tag"])
                  for r in gold["numerical"]),"Native strobe classification or full slot differs")
        builds={};results={}
        for arm in ARMS:
            b=blob(z,"build/"+arm+"/summary.json");builds[arm]=b
            check(bool(b.get("masked_sw"))==(arm=="masked"),"Wrong native byte-enable mode")
            results[arm]=native_case(z,stores,pack,job,arm,arm,"mapped","shared",fast_reads=arm!="registered",
                                     masked_store_counts=gold["counts"] if arm=="masked" else None)
    orig=ADAPTER.relative_to(ROOT).as_posix()
    base=builds["registered"]["rtl_sources"];fast=builds["fast"]["rtl_sources"];masked=dict(builds["masked"]["rtl_sources"])
    correct=digest(z.read("masked-adapter.sv"))
    check(masked.pop("staged/"+ADAPTER.name)==correct==digest(masked_adapter()) and sha(ADAPTER)==fast[orig],
          "Native store adapter changes more than its gathered strobes and fill eligibility")
    masked[orig]=fast[orig]
    check(base==fast==masked and results["fast"]==prior["runs"]["fast"],"Different source besides the selected native store path")
    losses=blob(z,"lossless.json")
    check(losses["delta_sha256"]==digest(z.read("masked.delta")) and losses["text_sha256"]==gold["trace_sha256"] and
          losses["checkpoint_sha256"]==pack["checkpoint_sha256"],"Changed lossless strobe trace")
    def improvement(old,new):
        x,y=results[old],results[new]
        return dict(cycles_saved=x["cycles"]-y["cycles"],service_saved_percent=100*(x["cycles"]-y["cycles"])/x["cycles"],
                    physical_read_bytes_saved=x["physical_read_bytes"]-y["physical_read_bytes"],
                    write_validation_reads_saved=x["physical"]["kv_validation_reads"]-y["physical"]["kv_validation_reads"])
    return dict(arms=results,issued_int8_macs=job["issued_int8_macs"],store_fields=fields,store_counts=dict(counts),
                direct_reads=improvement("registered","fast"),native_strobes=improvement("fast","masked"))


def collect(a):
    out=a.output;gold=read(a.gold/"summary.json");seed=a.isa/"checkpoint.bin";pack=read(a.pack/"summary.json")
    check(gold["status"]=="passed" and gold["share"] and sha(seed)==pack["checkpoint_sha256"]==gold["checkpoint_sha256"],
          "Unqualified initial model or shared physical write replay")
    trace=a.masked/"kv-writes.txt"
    with ZipFile(out/"stores-raw.zip") as stores:cfg=blob(stores,"shared/map.json")
    encoded=encode(trace,seed,cfg);check(restore(encoded,seed,cfg)==sha(trace),"Unable to reconstruct actual masked WR data")
    with ZipFile(out/"masked-raw.zip","x") as z:
        receipt(z,"pack",a.pack);receipt(z,"masked-software",a.gold)
        add(z,"masked.delta",encoded);add(z,"lossless.json",json.dumps(dict(delta_sha256=digest(encoded),text_sha256=sha(trace),
            checkpoint_sha256=pack["checkpoint_sha256"],text_bytes=trace.stat().st_size)).encode())
        for name in ARMS:
            build=getattr(a,name+"_build");folder=getattr(a,name)
            b=receipt(z,"build/"+name,build);r=receipt(z,name,folder)
            check(sha(build/"obj/Vtb_agent_batch")==b["executable_sha256"] and r["build_sha256"]==sha(build/"summary.json"),
                  "Wrong physical batch executable")
            for k in RTL:
                f=build/Path(k).name
                if not f.is_file():f=ROOT/k
                check(sha(f)==b["rtl_sources"][k],"Different actual page RTL")
                add(z,"build/"+name+"/"+f.name,f.read_bytes())
            opts=[w for w in r["simulation_command"] if w.startswith(("+axi_","+nat_","+page_"))]
            add(z,name+"/options.json",json.dumps(opts).encode())
            numeric_log(z,name+"/events.log",folder/"simulation.log",("BATCH_",))
        add(z,"masked-adapter.sv",(a.masked_build/"staged"/ADAPTER.name).read_bytes())
    with ZipFile(out/"masked-raw.zip") as z:result=audit(z,out)
    save(out/"masked.json",dict(status="passed",scope="same warm four-Worker native RTL and corrected registered physical map",
                                 raw_sha256=sha(out/"masked-raw.zip"),result=result));return result


def verify(out):
    r=read(out/"masked.json");check(sha(out/"masked-raw.zip")==r["raw_sha256"],"Changed matched native mask evidence")
    with ZipFile(out/"masked-raw.zip") as z:result=audit(z,out)
    check(r["result"]==result,"Changed separate pager or native-writer effects");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest="action",required=True);c=subs.add_parser("collect")
    for k in (*ARMS,*(a+"-build" for a in ARMS),"gold","isa","pack"):c.add_argument("--"+k,type=Path,required=True)
    for cmd in (c,subs.add_parser("verify")):cmd.add_argument("--output",type=Path,required=True)
    a=p.parse_args();r=collect(a) if a.action=="collect" else verify(a.output)
    print(r["direct_reads"],r["native_strobes"])
