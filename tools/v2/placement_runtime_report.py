"""Verify the generic PicoRV32 executes W6 traces with the station image and exact independent numerics."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from common import read,save,sha
from dag_board_kit import reference
from dag_forecast import service_costs
from dag_rtl import deployment_hex
from placement_report import verify as verify_capture
from rtl_report import add,numeric_log,receipt
from w1_rtl import check


def audit(z,out):
    capture=verify_capture(out)
    item=lambda n:json.loads(z.read(n))
    base,stock,_,rom,_,_,_=reference()
    dep=item("deployment/summary.json");oracle=item("oracle.json");gold=item("cold.json");actual=item("actual.json")
    run=item("execution/summary.json");ref=item("reference/summary.json");comp=item("comparison/summary.json")
    code=b"".join(int(w,16).to_bytes(4,"little") for w in rom.splitlines()[:8192])
    candidate=z.read("firmware.hex")
    check(dep["inputs"]["dram_0.bin"]==base["inputs"]["dram_0.bin"] and oracle["catalog"]==stock["catalog"] and
          candidate==deployment_hex(code,oracle["nodes"],stock["catalog"]) and candidate.splitlines()[:8192]==rom.splitlines()[:8192] and
          hashlib.sha256(candidate).hexdigest()==dep["deployed_hex_sha256"]==dep["inputs"]["firmware.hex"],
          "Changed CPU code, model image or accelerator program catalog")
    check(run["deploy_sha256"]==dep["original_summary_sha256"] and run["build_sha256"]==item("cpu/summary.json")["original_summary_sha256"] and
          run["actual_sha256"]==comp["actual_sha256"]==hashlib.sha256(z.read("actual.json")).hexdigest() and
          ref["cold_sha256"]==comp["cold_sha256"]==hashlib.sha256(z.read("cold.json")).hexdigest(),"Changed execution or independent cold reference")
    check(hashlib.sha256(z.read("oracle.json")).hexdigest()==dep["inputs"]["oracle.json"] and
          hashlib.sha256(z.read("events.txt")).hexdigest()==dep["inputs"]["events.txt"] and
          dep["placement_sha256"]==hashlib.sha256(z.read("source-study.json")).hexdigest() and
          item("source-study.json")["raw_sha256"]==sha(out/"raw.zip"),"Changed descriptor or actual tool events")
    ids=oracle["expected_sink_ids"];costs=service_costs()["programs"];observed={}
    for row in gold["observations"]:observed.setdefault(row["task"],[]).append(row)
    check(gold["skipped"]==[] and gold["sinks"]==actual["sinks"] and set(map(int,gold["sinks"]))==set(ids) and
          sorted(actual["observations"],key=lambda x:(x["task"],x["index"]))==sorted(gold["observations"],key=lambda x:(x["task"],x["index"])),
          "Incorrect full logits, KV, generation or sink")
    with ZipFile(out/"raw.zip") as recordings:
        for flow,(name,trial) in enumerate(zip(oracle["application_names"],capture["runs"]["int8"],strict=True)):
            check(name in (trial["workload"],trial["capture_id"]),"Wrong placement application")
            data=recordings.read("int8/"+trial["capture_id"]+"/workload.jsonl")
            check(hashlib.sha256(data).hexdigest()==oracle["traces_sha256"][flow],"Different MAServeBench request")
            _,*ops=map(json.loads,data.splitlines())
            calls=[op for op in ops if op["kind"]=="llm"]
            tasks=[i for i,n in enumerate(oracle["nodes"]) if n["kind"]==1 and n["flow"]==flow]
            for task,call in zip(tasks,calls,strict=True):
                tokens=[o["token"] for o in observed[task]]
                check(tokens==call["output_ids"] and gold["model_inputs"][str(task)]==call["input_ids"] and
                      actual["inputs"][str(task)]==call["input_ids"]+tokens[:-1],"Firmware input or output differs from the captured live conversation")
    lines=[l.split() for l in z.read("events.log").decode().splitlines()]
    issues=[l for l in lines if l[0]=="ISA_ISSUE"];tags=[int(l[1]) for l in issues]
    check(tags==list(range(1,len(issues)+1)) and len(issues)==comp["calls"]==len(actual["accepts"]) and
          [l for l in lines if l[0]=="ISA_GRAPH_PASS"]==[["ISA_GRAPH_PASS",str(len(issues)),str(len(issues))]],"Unretired firmware command")
    work=0;rows=Counter()
    for l,a in zip(issues,actual["accepts"],strict=True):
        tag,op,mask=map(int,l[1:4]);binding=int(l[7]);addr=int(l[4],16)
        check(a==dict(tag=tag,op=op,mask=mask,binding=binding),"Incorrect accepted command")
        if op==9:
            shape=costs[addr];work+=shape["macs"];rows[str(shape["rows"])]+=1
    return dict(native_image_sha256=base["inputs"]["dram_0.bin"],executable_region_sha256=hashlib.sha256(code).hexdigest(),
                program_count=len(oracle["catalog"]),task_count=len(oracle["nodes"]),tool_payload_lengths=[len(t["tokens"]) for t in oracle["events"]],
                calls=len(issues),feed_dispatches=comp["feed_dispatches"],model_tasks=comp["model_tasks"],emissions=comp["model_outputs"],
                scrubs=len(actual["scrubs"]),answers=comp["answers"],kernel_rows=dict(rows),issued_int8_macs=work)


def collect(a):
    with ZipFile(a.output/"runtime-raw.zip","x") as z:
        for name,folder in (("deployment",a.deploy),("cpu",a.cpu),("execution",a.run),("reference",a.reference),("comparison",a.comparison)):
            receipt(z,name,folder)
        for name,folder in (("firmware.hex",a.deploy),("events.txt",a.deploy),("oracle.json",a.deploy),("actual.json",a.run),("cold.json",a.reference)):
            add(z,name,(folder/name).read_bytes())
        numeric_log(z,"events.log",a.run/"events.log",("ISA_",))
        add(z,"source-study.json",(a.source_study/"summary.json").read_bytes())
    with ZipFile(a.output/"runtime-raw.zip") as z:result=audit(z,a.output)
    save(a.output/"runtime.json",dict(status="passed",scope="actual RV32 instructions plus native openTPU ISA on two cold W6 workflows",
                                     raw_sha256=sha(a.output/"runtime-raw.zip"),result=result))
    return result


def verify(out):
    r=read(out/"runtime.json");check(r["raw_sha256"]==sha(out/"runtime-raw.zip"),"Changed W6 runtime data")
    with ZipFile(out/"runtime-raw.zip") as z:result=audit(z,out)
    check(r["result"]==result,"W6 numerical or workload result differs");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest="action",required=True);c=subs.add_parser("collect")
    for k in ("deploy","cpu","run","reference","comparison","source-study"):c.add_argument("--"+k,type=Path,required=True)
    for sub in (c,subs.add_parser("verify")):sub.add_argument("--output",type=Path,required=True)
    a=p.parse_args();print(collect(a) if a.action=="collect" else verify(a.output))
