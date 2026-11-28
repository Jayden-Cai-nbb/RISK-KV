"""Audit the CPU-selected native descriptors, timed tool releases, real successors and cancellation."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from common import read,save,sha
from rtl_report import add,receipt
from w1_rtl import check


def analyze(z):
    oracle=json.loads(z.read("deploy/oracle.json"));dep=json.loads(z.read("deploy/summary.json"))
    check(hashlib.sha256(z.read("deploy/firmware.hex")).hexdigest()==dep["deployed_hex_sha256"] and
          hashlib.sha256(z.read("deploy/oracle.json")).hexdigest()==dep["inputs"]["oracle.json"],"Changed firmware or graph")
    result={}
    for name in ("serial","batch","cancel"):
        r=json.loads(z.read(name+"/summary.json"))
        lines=[l.split() for l in z.read(name+"/events.log").decode().splitlines()]
        def values(label):return [[int(x) for x in words[1:]] for words in lines if words[0]==label]
        accepts,cqs=values("DAG_ACCEPT"),values("DAG_CQ")
        pmu,=values("DAG_PASS")
        check(accepts==r["accepts"] and cqs==r["completions"] and pmu==[r["pmu"][k] for k in
              ("dispatches","firmware_window_cycles","device_cycles","instructions","reads","writes","finish")] and
              len(accepts)==len(cqs)==pmu[0] and pmu[2]==accepts[-1][3]+cqs[-1][-1]-accepts[0][3],"Invalid DAG timing")
        start=pmu[-1]-pmu[1]
        check(sorted(values("DAG_TOOL"))==[[e["event"],start+e["cycles"]] for e in oracle["events"]],
              "Different external event timing")
        for i,(a,c) in enumerate(zip(accepts,cqs,strict=True),1):
            check(a[:2]==c[:2] and a[0]==i and (i==1 or accepts[i-2][3]+cqs[i-2][-1]<a[3]),"Overlapping owner")
        joins=values("DAG_JOIN");messages={}
        for task,index,token in values("DAG_MESSAGE"):
            buf=messages.setdefault(str(task),[]);check(index==len(buf),"Bad join ordering");buf.append(token)
        check(messages==r["messages"] and all(oracle["reducers"][k]==v for k,v in messages.items()) and
              all(n==len(messages[str(t)]) for t,n in joins),"Reducer input differs from independent live-token rendering")
        if name=="cancel":
            check(len(values("DAG_CANCEL_EVENT"))==1 and [c[2] for c in cqs].count(3)==1 and
                  cqs[3][:3]==[4,1,3] and accepts[-1][1:3]==[1,24] and cqs[-1][2]==0 and set(messages)=={"9"},
                  "Cancellation published a dependent or lost the unaffected workflow")
        else:
            checks=values("DAG_CHECK")
            check(checks==[a[:2] for a in accepts] and sum(a[1].bit_count() for a in accepts)==8 and
                  not any(c[2] for c in cqs) and set(messages)=={"4","9"},"Incomplete numerical checks")
        result[name]=dict(**r["pmu"],masks=[a[1] for a in accepts],joins=dict(joins),
                          read_bytes=64*pmu[4],write_beat_bytes=64*pmu[5])
    result["workflow_window_speedup"]=result["serial"]["firmware_window_cycles"]/result["batch"]["firmware_window_cycles"]
    return result


def verify(out):
    doc=read(out/"summary.json");check(sha(out/"raw.zip")==doc["raw_sha256"],"Changed DAG evidence")
    with ZipFile(out/"raw.zip") as z:data=analyze(z)
    check(json.loads(json.dumps(data))==doc["runs"],"Changed DAG summary")
    return data


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("build","deploy","serial","batch","cancel","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
        with ZipFile(out/"raw.zip","x") as z:
            b=receipt(z,"build",a.build);d=receipt(z,"deploy",a.deploy)
            check(sha(a.deploy/"dram_0.bin")==d["inputs"]["dram_0.bin"] and
                  sha(a.build/"obj/Vtb_dag_batch")==b["executable_sha256"],"Wrong executable or image")
            for f in ("oracle.json","events.txt","firmware.hex"):add(z,"deploy/"+f,(a.deploy/f).read_bytes())
            for n in ("serial","batch","cancel"):
                folder=getattr(a,n);r=receipt(z,n,folder)
                check(r["deploy_sha256"]==sha(a.deploy/"summary.json") and r["build_sha256"]==sha(a.build/"summary.json"),
                      "Unpaired DAG run")
                add(z,n+"/events.log",("\n".join(l for l in (folder/"simulation.log").read_text().splitlines() if l.startswith("DAG_"))+"\n").encode())
        with ZipFile(out/"raw.zip") as z:data=analyze(z)
        save(out/"summary.json",dict(status="passed",scope="RV32 graph start to two complete Reducer inputs, four real resident Worker tails",
                                     firmware_bytes=d["bytes"],runs=data,raw_sha256=sha(out/"raw.zip")))
        print(data)
    else:print(verify(a.evidence))
