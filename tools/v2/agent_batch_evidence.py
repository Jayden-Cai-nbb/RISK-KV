"""Collect and recheck the native Worker-tail pair independently of simulators or model weights."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZipFile

from common import ROOT, read, save, sha
from rtl_report import add, receipt
from w1_rtl import check

OLD=ROOT/"evidence/v2/w1-restore-ablation/raw.zip"


def metrics(z):
    isa=json.loads(z.read("isa/summary.json"));req=json.loads(z.read("isa/requests.json"))
    arms=isa["arms"];gold=arms["reference"]["observations"]
    check(isa["status"]=="passed" and len(req)==4 and len(gold)==8 and len({r["workflow"] for r in req})==2,
          "Unexpected logical workload")
    result={}
    with ZipFile(OLD) as old:
        for row in gold:
            h=row["logits"];name="numeric/logits/"+h+".f32le"
            data=(old if name in old.namelist() else z).read(name)
            check(hashlib.sha256(data).hexdigest()==h and len(data)==151936*4 and
                  max(enumerate(struct.iter_unpack("<f",data)),key=lambda x:x[1])[0]==row["token"],"Wrong golden greedy result")
    for name in ("serial","batch"):
        run=json.loads(z.read(name+"/summary.json"));arm=arms[name];launches=arm["launches"]
        check(arm["observations"]==gold and run["status"]=="passed" and len(launches)==(8 if name=="serial" else 2),
              "Changed logical work or retirement count")
        ops=json.loads(z.read("isa/"+name+"-ops.json"))
        total={field:sum(c[field] for c in run["counters"]) for field in run["counters"][0]}
        check(sum(o["issued_int8_macs"] for o in ops)==arm["issued_int8_macs"]==run["issued_int8_macs"] and
              sum(o["payload_bytes"] for o in ops if not o["operand"].startswith("kv_"))==
              arm["matrix_operand_bytes"]==run["matrix_operand_bytes"] and
              sum(o["mxu_advances"] for o in ops)==arm["mxu_advances"]==total["mxu_advances"] and total==run["total"],
              "ISA model and RTL measurement disagree")
        raw=[line.split() for line in z.read(name+"/events.log").decode().splitlines()]
        cqs=[list(map(int,w[1:])) for w in raw if w[0]=="BATCH_CQ"]
        check(len(cqs)==len(launches)==len(run["counters"]) and raw[-1]==["BATCH_RTL_PASS",str(len(cqs))],"Incomplete RTL pair")
        last=[w["tokens"][-1] for w in req];obs=[]
        for i,(cq,cmd,c) in enumerate(zip(cqs,launches,run["counters"],strict=True),1):
            check(cq==[i]+[c[k] for k in ("device_service_cycles","npu_cycles","mxu_advances","read_beats","write_beats")],
                  "Changed native counters")
            h=cmd["program"];program=z.read("programs/"+h+".bin")
            check(hashlib.sha256(program).hexdigest()==h and len(program)==32*cmd["insns"],"Changed native kernel")
            returns=[w for w in raw if w[0]=="BATCH_ROW" and int(w[1])==i]
            for w,s,t in zip(returns,cmd["slots"],cmd["tokens"],strict=True):
                numeric=next(r for r in gold if (r["step"],r["slot"])==(cmd["step"],s))
                src,dst=(struct.unpack("<f",int(x,16).to_bytes(4,"little"))[0] for x in w[3:])
                check(int(w[2])==s and src==last[s]==t and dst==numeric["token"],"Wrong live operand chain")
                obs.append(dict(tag=i,slot=s,input=t,token=int(dst)));last[s]=int(dst)
        check(obs==run["numeric"],"Wrong observed feedback")
        result[name]=dict(**total,read_bytes=64*total["read_beats"],write_beat_bytes=64*total["write_beats"],
                          launches=len(cqs),matrix_operand_bytes=arm["matrix_operand_bytes"],issued_int8_macs=arm["issued_int8_macs"])
    a,b=result["serial"],result["batch"]
    check(a["issued_int8_macs"]==b["issued_int8_macs"] and a["write_beats"]==b["write_beats"],"Changed work or write traffic")
    result["saved_cycles"]=a["device_service_cycles"]-b["device_service_cycles"]
    result["speedup"]=a["device_service_cycles"]/b["device_service_cycles"]
    result["output_ids"]=[[r["token"] for r in gold if r["slot"]==s] for s in range(4)]
    return result


def collect(a):
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"raw.zip","x") as z,ZipFile(OLD) as old:
        trial=receipt(z,"isa",a.isa)
        check(sha(a.isa/"checkpoint.bin")==trial["checkpoint_sha256"] and sha(a.isa/"requests.json")==trial["input_sha256"],
              "Changed common checkpoint or tasks")
        for n in ("layout.json","requests.json","reference-ops.json","serial-ops.json","batch-ops.json"):
            add(z,"isa/"+n,(a.isa/n).read_bytes())
        for f in sorted((a.isa/"programs").glob("*.bin")):add(z,"programs/"+f.name,f.read_bytes())
        for f in sorted((a.isa/"numeric").glob("*.f32le")):
            name="numeric/logits/"+f.name
            check(sha(f)==f.stem,"Changed native logits")
            if name not in old.namelist():add(z,name,f.read_bytes())
        pack=receipt(z,"pack",a.input);built=receipt(z,"build",a.build)
        for arm,folder in (("serial",a.serial),("batch",a.batch)):
            job=receipt(z,arm,folder)
            check(job["pack_sha256"]==sha(a.input/"summary.json") and job["build_sha256"]==sha(a.build/"summary.json") and
                  built["executable_sha256"]==sha(a.build/"obj"/"Vtb_agent_batch") and pack["isa_summary_sha256"]==sha(a.isa/"summary.json"),
                  "Different RTL build, checkpoint or native model")
            events=[s for s in (folder/"simulation.log").read_text().splitlines() if s.startswith("BATCH_")]
            add(z,arm+"/events.log",("\n".join(events)+"\n").encode())
    with ZipFile(out/"raw.zip") as z:res=metrics(z)
    save(out/"summary.json",dict(status="passed",scope="L2 four Worker tails from W1/W2, two live greedy steps at a warm checkpoint",
         results=res,checkpoint_sha256=trial["checkpoint_sha256"],prior_logits_archive_sha256=sha(OLD),archive_sha256=sha(out/"raw.zip")))
    print(res)


def verify(out):
    report=read(out/"summary.json")
    check(report["archive_sha256"]==sha(out/"raw.zip") and report["prior_logits_archive_sha256"]==sha(OLD),"Changed archive")
    with ZipFile(out/"raw.zip") as z:check(metrics(z)==report["results"],"Changed four-context results")
    return report["results"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for name in ("isa","input","build","serial","batch","output"):c.add_argument("--"+name,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True)
    a=p.parse_args()
    if a.action=="collect":collect(a)
    else:print(verify(a.evidence))
