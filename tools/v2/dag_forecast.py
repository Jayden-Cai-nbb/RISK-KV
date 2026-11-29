"""Prospective complete-graph timing using measured kernel demands and the actual RV32 scheduler."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median
import struct
import subprocess
from zipfile import ZipFile

from common import ROOT,manifest,read,save,sha
from dag_isa import TOP,sources
from dag_native import REFERENCE,reference,natural_float
from resource_model import value
from w1_rtl import check
from w1_tile_report import matrix_issues


def service_costs():
    calfile=ROOT/"evidence/v2/resource-model/calibration.json"
    cal=read(calfile)
    with ZipFile(REFERENCE/"raw.zip") as z:
        graph=json.loads(z.read("deploy/oracle.json"))
        programs=json.loads(z.read("deploy/programs.json"))
        feed4=median(int(l.split()[-1]) for l in z.read("prefix/events.log").decode().splitlines() if l.startswith("DAG_CQ "))
        rows={}
        for mask,addr,insns,*_ in graph["catalog"]:
            h=programs[str(addr)];code=z.read("programs/"+h+".bin")
            feed=mask>>8;n=feed or (mask&15).bit_count()
            payload=adv=macs=0
            for _,repeat,out,k,m in matrix_issues(code):
                payload+=repeat*out*k*128
                adv+=repeat*out*k*((m+3)//4)
                macs+=repeat*out*k*m*128
            traffic=payload+value(cal,n,"nonoperand_read")+value(cal,n,"write")
            raw=max(adv,traffic/cal["bytes_per_cycle"])+value(cal,n,"nonoverlap")+cal["loader_miss_cycles_per_instruction"]*insns
            rows[addr]=dict(kind="feed" if feed else "greedy",rows=n,insns=insns,program=h,
                            operand_bytes=payload,mxu_advances=adv,macs=macs,uncorrected_cycles=raw)
    workers=ROOT/"evidence/v2/dag-workers/raw.zip"
    trials=defaultdict(list);scrub=[]
    with ZipFile(workers) as z:
        for key in ("serial","batch","cancel"):
            run=json.loads(z.read(key+"/summary.json"))
            for a,c in zip(run["accepts"],run["completions"],strict=True):
                if c[2]:continue
                if a[2]==24:scrub.append(c[3])
                else:trials[a[1].bit_count()].append(c[3])
    check(set(trials)=={1,3,4} and scrub and feed4>0,"Incomplete prior kernel training")
    observed={n:median(vals) for n,vals in trials.items()}
    observed[2]=(observed[1]+observed[3])/2
    def raw(kind,n):
        return median(v["uncorrected_cycles"] for v in rows.values() if v["kind"]==kind and v["rows"]==n)
    residual={("greedy",n):observed[n]-raw("greedy",n) for n in observed}
    for n in range(1,5):residual["feed",n]=feed4-raw("feed",4)
    for row in rows.values():
        row["cycles"]=round(row["uncorrected_cycles"]+residual[row["kind"],row["rows"]])
        check(row["cycles"]>row["mxu_advances"],"Fit is below the compute floor")
    return dict(programs=rows,scrub=round(median(scrub)),training=dict(cold_prefix_cycles=feed4,greedy_cycles=observed,
                warm_archive_sha256=sha(workers),reference_archive_sha256=sha(REFERENCE/"raw.zip"),resource_calibration_sha256=sha(calfile)))


def replay(exe,dep,costs,gold,width,folder,*,skip=True,constant=None,schedule=0):
    options=[str(exe),"+dir="+str(dep),"+firmware="+str(dep/"firmware.hex"),"+row_limit="+str(width),"+forecast"]
    graph=read(dep/"oracle.json");nodes=graph["nodes"];tool_ids={n["event"] for n in nodes if n["kind"]==0}
    options.append("+tool_mask="+str(sum(1<<i for i in tool_ids)))
    if skip:options.append("+skip_idle")
    if schedule:options.append("+schedule="+str(schedule))
    outputs=defaultdict(list)
    owners={}
    for o in gold["observations"]:
        key=(o["slot"],o["generation"]);outputs[key].append(o["token"]);owners[key]=o["task"]
    positions=[0]*4;generations=[0]*4;live=[False]*4
    picks=defaultdict(int);messages=defaultdict(list);issued=[];tools={};published={};clock={};sinks=set()
    proc=subprocess.Popen(options,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        with (folder/"events.log").open("x",encoding="utf8") as log:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith(("ISA_","PRED_")):continue
                kind,*w=line.split()
                if kind=="ISA_ISSUE":
                    tag,op,mask=map(int,w[:3]);addr=int(w[3],16);insns=int(w[4]);binding=int(w[6]);gen=list(map(int,w[11:15]))
                    replies=[0]*4;slots=[s for s in range(4) if mask&(1<<s)]
                    cost=costs["scrub"] if op==24 else costs["programs"][addr]["cycles"]
                    if op==9:
                        row=costs["programs"][addr]
                        check(insns==row["insns"] and (binding&7 or len(slots))==row["rows"],"Unknown kernel")
                        count=binding&7;step=natural_float(w[5])
                        check(any(k[0]==(count<<8)|mask and k[1:3]==[addr,insns] and step<k[3] and
                                  all(k[4+s]+step==positions[s] for s in slots) for k in graph["catalog"]),"Wrong runtime position binding")
                        for j,s in enumerate(slots):
                            if not live[s]:
                                check(gen[s]==generations[s]+1,"Slot reused before scrub");live[s]=True;generations[s]=gen[s]
                            key=(s,gen[s]);check(gen[s]==generations[s] and key in owners,"Wrong owner")
                            task=owners[key];prompt=gold["model_inputs"][str(task)];pos=positions[s]
                            ids=[natural_float(x) for x in (w[7:7+count] if count else [w[7+j]])]
                            check(ids==(prompt+outputs[key][:-1])[pos:pos+len(ids)] and
                                  (pos+count<len(prompt) if count else pos==len(prompt)-1+picks[key]),"Real CPU supplied different input or feedback")
                            positions[s]+=len(ids)
                            if not binding:
                                tok=outputs[key][picks[key]];picks[key]+=1;replies[j]=int.from_bytes(struct.pack("<f",tok),"little")
                    else:
                        check(op==24 and len(slots)==1 and live[slots[0]] and gen[slots[0]]==generations[slots[0]],"Wrong scrub owner")
                        live[slots[0]]=False;positions[slots[0]]=0
                    cycles=constant or cost
                    proc.stdin.write(" ".join(f"{v:x}" for v in [*replies,cycles])+"\n");proc.stdin.flush()
                    issued.append(dict(tag=tag,op=op,mask=mask,code=addr,binding=binding,predicted_service=cycles))
                elif kind=="ISA_SINK_TOKEN":
                    tid,i,tok=map(int,w);check(i==len(messages[tid]),"Unordered modeled sink");messages[tid].append(tok)
                elif kind=="ISA_SINK":
                    tid,n=map(int,w);check(n==len(messages[tid]) and messages[tid]==gold["sinks"][str(tid)],"Wrong predicted application")
                    sinks.add(tid)
                elif kind.startswith("PRED_"):
                    x=list(map(int,w))
                    if kind=="PRED_TOOL":tools[x[0]]=x[1]
                    elif kind=="PRED_SINK":published[x[0]]=x[1]
                    elif kind in ("PRED_START","PRED_FINISH"):clock[kind[5:].lower()]=x
                    else:
                        d=issued[x[0]-1];d[kind[5:].lower()]=x[1]
                        if kind=="PRED_ACCEPT":d["instructions"]=x[2]
        check(proc.wait()==0 and sinks==set(published)==set(map(int,gold["sinks"])) and set(tools)==tool_ids and
              all(picks[k]==len(v) for k,v in outputs.items()) and "finish" in clock and
              all(d["cq"]-d["accept"]==d["predicted_service"] and d["consume"]>=d["cq"] for d in issued),
              "Incomplete prospective firmware run")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    save(folder/"issued.json",issued)
    flows={}
    for flow in sorted({n["flow"] for n in nodes}):
        first=min(tools[n["event"]] for n in nodes if n["flow"]==flow and n["kind"]==0)
        last=max(t for i,t in published.items() if nodes[i]["flow"]==flow)
        flows["W"+str(flow+1)]=last-first
    return dict(dispatches=len(issued),firmware_cycles=clock["finish"][0]-clock["start"][0],instructions=clock["finish"][1]-clock["start"][1],
                first_accept_to_final_cq=issued[-1]["cq"]-issued[0]["accept"],first_tool_to_last_sink=max(published.values())-min(tools.values()),
                workflow_cycles=flows,
                issued_sha256=sha(folder/"issued.json"))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("input","build","output"):p.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    dep=a.input.resolve();build=a.build.resolve();b=read(build/"summary.json");exe=build/"obj"/("V"+TOP)
    oracle=read(dep/"oracle.json");gold=reference(oracle)
    check(b["status"]=="passed" and sha(exe)==b["executable_sha256"] and b["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()},
          "Stale CPU timing transactor")
    with ZipFile(REFERENCE/"raw.zip") as z:
        for name in ("events.txt","firmware.hex","oracle.json"):check((dep/name).read_bytes()==z.read("deploy/"+name),"Different frozen deployment")
    # This blocked CPU has no IRQ, and elapsed cycle/time CSRs cannot affect its decisions.
    words=struct.iter_unpack("<I",(dep/"firmware.bin").read_bytes())
    check(not any(w&127==0x73 and w>>20 in (0xc00,0xc01,0xc80,0xc81) for w, in words),"Time-reading firmware requires cycle-by-cycle execution")
    r=manifest([Path(__file__),*sources()]);r.update(status="running",scope="prospective modeled accelerator time with actual RV32 issue logic",
        build_sha256=sha(build/"summary.json"),firmware_sha256=sha(dep/"firmware.hex"))
    save(out/"summary.json",r)
    try:
        costs=service_costs();save(out/"service.json",costs);r["costs_sha256"]=sha(out/"service.json")
        fixed=[]
        for name,skip in (("cycle",False),("skip",True)):
            folder=out/("fixed-"+name);folder.mkdir();fixed.append(replay(exe,dep,costs,gold,4,folder,skip=skip,constant=8192))
        check(fixed[0]==fixed[1],"Skipping a parked CPU changed a clock, instruction count or dispatch")
        r["fixed_delay_equivalence"]=fixed[0];r["predictions"]={}
        for w in (1,2,3,4):
            folder=out/f"rows{w}";folder.mkdir()
            r["predictions"][str(w)]=replay(exe,dep,costs,gold,w,folder)
        r["status"]="passed";print(r["predictions"],flush=True)
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)


if __name__=="__main__":main()
