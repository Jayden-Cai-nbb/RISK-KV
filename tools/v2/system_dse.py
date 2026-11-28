"""Trace-driven shared CPU/NPU/DDR/DMA/KV sensitivity study using measured W1 service demands."""
import argparse
from collections import defaultdict
import csv
import json
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from common import ROOT,read,save,sha
from replay import load_trace
from resource_model import Work,replay,value
from rtl_report import write_csv
from w1_rtl import check

TRACES=ROOT/"evidence/v2/first-round/traces.zip"
PREFILL=ROOT/"evidence/v2/w1-prefill/commands.csv"
MEMBERS=("grounded/W2/workload.jsonl","gsm128/W3-gsm8k-0001/workload.jsonl")
BASE=dict(tile=4,batch=1,npus=1,columns=4,bw=128,depth=16,latency=8,sram=0,
          weight_tile=128<<10,page=16,kv_mib=96,policy="fifo")


def samples(cal):
    with PREFILL.open(encoding="utf8",newline="") as f:rows=[r for r in csv.DictReader(f) if r["run"]=="qd16"]
    by=defaultdict(list)
    for r in rows:
        if r["op"]!="prefill":continue
        n=int(r["count"]);emit=bool(r["token"])
        rb=64*int(r["native_read_beats"]);wb=64*int(r["native_write_beats"]);ticks=int(r["available"])-int(r["accepted"])
        adv=int(r["mxu_advances"]);weight=128*int(r["mxu_matrix_chunks"]);wadv=int(r["mxu_matrix_chunks"])
        by[n,emit].append((rb+wb,weight,adv,wadv,max(0,ticks-max(adv,(rb+wb)/cal["bytes_per_cycle"]))))
    points={k:tuple(median(i) for i in zip(*rr,strict=True)) for k,rr in by.items()}
    handoff=median(int(b["accepted"])-int(a["available"]) for a,b in zip(rows,rows[1:]))
    return points,handoff


def application():
    with ZipFile(TRACES) as z,TemporaryDirectory() as temp:
        out=[]
        for fi,name in enumerate(MEMBERS):
            data=z.read(name);f=Path(temp)/str(fi);f.write_bytes(data);_,ops=load_trace(f)
            for row in ops:
                out.append(dict(row,id=str(fi)+"/"+row["id"],parents=[str(fi)+"/"+p for p in row["parents"]]))
        return out


def one(ops,cal,points,handoff,config):
    tile,batch,columns=(config[k] for k in ("tile","batch","columns"))
    qkey=("long_read" if config["latency"]==32 else "nominal")+f"/d{config['depth']}"
    rate=min(config["bw"],cal["bytes_per_cycle"]/cal["operator_time_ratios"][qkey],2*64*config["depth"]/config["latency"])
    work=[];pages=config["page"];model="qwen-native"
    with ZipFile(ROOT/"evidence/v2/four-worker-batch/raw.zip") as z:
        dec=json.loads(z.read("isa/serial-ops.json"))
    # Native ISA input demands for a one-row decode. Attention stays in a
    # 256-position bucket; multiply its KV terms across the subsequent buckets.
    dm=sum(r["payload_bytes"] for r in dec if not r["operand"].startswith("kv_"))/8
    dk=sum(r["payload_bytes"] for r in dec if r["operand"].startswith("kv_"))/8
    def decoder(k,bucket):
        raw=dm+k*dk*bucket+value(cal,k,"nonoperand_read")+value(cal,k,"write")
        compute=(dm/128)*ceil(k/columns)+(dk/128)*k*bucket
        return value(cal,k,"nonoverlap"),compute,raw
    for ordinal,op in enumerate(ops):
        oid=op["id"];parents=tuple(op["parents"])
        if op["kind"]=="tool":
            work.append(Work(oid,"tool",parents,before=op["service_ns"]/20));continue
        prompt=len(op["input_ids"]);output=len(op["output_ids"])
        check(prompt>0 and output>0,"Incomplete real token trace")
        reserved=ceil((prompt+output-1)/pages)*pages*28*8*(2*128+8)
        priority=ordinal if config["policy"]=="fifo" else prompt
        start=oid+"/open"
        work.append(Work(start,"cpu",parents,before=handoff,reserve=reserved,priority=priority))
        prev=oid+"/input"
        work.append(Work(prev,"dma",(start,),before=8,memory=ceil(prompt*4/64)*64,priority=priority))
        for pos in range(0,prompt,tile):
            n=min(tile,prompt-pos);emit=pos+n==prompt
            refn=min((n0 for n0,e in points if e==emit),key=lambda n0:abs(n0-n))
            total,weight,adv,wadv,tail=points[refn,emit]
            bytes_=weight+(total-weight)*n/refn
            comp=wadv*ceil(n/columns)/ceil(refn/4)+(adv-wadv)*n/refn
            prep=f"{oid}/issue{pos}";key=f"{oid}/prefill{pos}"
            work.append(Work(prep,"cpu",(prev,),before=handoff,priority=priority))
            work.append(Work(key,"npu",(prep,),before=tail,compute=comp,memory=bytes_,priority=priority,cacheable=weight));prev=key
        for step in range(1,output):
            bucket=ceil((prompt+step)/256);tail,comp,bytes_=decoder(1,bucket)
            prep=f"{oid}/sample{step}";key=f"{oid}/decode{step}"
            work.append(Work(prep,"cpu",(prev,),before=handoff,priority=priority))
            work.append(Work(key,"npu",(prep,),before=tail,compute=comp,memory=bytes_,priority=priority,
                             merge_key=model+str(bucket),cacheable=dm));prev=key
        work.append(Work(oid,"cpu",(prev,),before=handoff,release=reserved,priority=priority))
    def merge(ready):
        group=ready[:batch];first=group[0];n=len(group);bucket=int(first.merge_key[len(model):])
        tail,compute,traffic=decoder(n,bucket)
        return group,Work(first.id,"npu",before=tail,compute=compute,memory=traffic,cacheable=dm)
    try:
        stats=replay(work,{"cpu":1,"dma":1,"npu":config["npus"],"tool":len(ops)},rate,config["kv_mib"]<<20,
                     merge=merge,sram_bytes=config["sram"],tile_bytes=config["weight_tile"])
        return dict(**config,feasible=True,cycles=round(stats["cycles"]),ddr_bytes=round(stats["ddr_bytes"]),
                    peak_kv=stats["peak_kv_bytes"],npu_jobs=stats["dispatches"]["npu"],
                    cpu_cycles=round(stats["occupied_cycles"]["cpu"]),dma_cycles=round(stats["occupied_cycles"]["dma"]))
    except ValueError as exc:
        if "insufficient resident KV" not in str(exc):raise
        return dict(**config,feasible=False,cycles=0,ddr_bytes=0,peak_kv=0,npu_jobs=0,cpu_cycles=0,dma_cycles=0)


def run(cal,out):
    ops=application();points,handoff=samples(cal)
    configs=[dict(BASE)]
    for field,values in dict(tile=(2,6,8),batch=(2,4),npus=(2,),columns=(2,8),bw=(64,96),depth=(4,8,32,64),
            latency=(32,),sram=(256<<10,2<<20),weight_tile=(64<<10,512<<10),page=(4,64,256),
            kv_mib=(8,16,32),policy=("short_prompt",)).items():
        configs.extend(BASE|{field:v} for v in values)
    configs.extend(BASE|cfg for cfg in (dict(npus=2,batch=4,tile=8,sram=2<<20),dict(npus=2,batch=4,bw=64),
        dict(batch=4,page=4,kv_mib=32,policy="short_prompt"),dict(sram=384<<10,weight_tile=512<<10),
        dict(sram=384<<10,weight_tile=64<<10)))
    rows=[one(ops,cal,points,handoff,c) for c in configs];write_csv(out/"configurations.csv",rows)
    def costs(row):
        return (row["cycles"],row["npus"],row["columns"],row["sram"],row["peak_kv"],row["bw"],row["depth"])
    frontier=[i for i,r in enumerate(rows) if r["feasible"] and not any(other["feasible"] and
        all(q<=p for q,p in zip(costs(other),costs(r))) and costs(other)!=costs(r) for other in rows)]
    return dict(status="modeled",members=MEMBERS,workflows=2,calls=sum(x["kind"]=="llm" for x in ops),
                operations=len(ops),cpu_handoff_cycles=handoff,points=len(rows),feasible=sum(r["feasible"] for r in rows),
                pareto_indices=frontier,baseline=rows[0],csv_sha256=sha(out/"configurations.csv"),
                trace_sha256=sha(TRACES),prefill_csv_sha256=sha(PREFILL),
                scope="projected cold complete DAGs; held-out RTL validation reported separately for native Worker tails")


def n0_holdout(cal):
    """Independent earlier N0 schedule. Only its token counts, phases and head flags enter predictions."""
    raw=ROOT/"evidence/v2/native-rtl/raw.zip";profiles,_=samples(cal)
    with PREFILL.open(encoding="utf8",newline="") as f:
        decode=[r for r in csv.DictReader(f) if r["run"]=="qd16" and r["op"]=="decode"]
    dc=median(int(r["available"])-int(r["accepted"]) for r in decode)
    with ZipFile(raw) as z:
        steps=json.loads(z.read("n0/fixture/plan.json"))["steps"]
        observed=json.loads(z.read("n0/stall-10/summary.json"))["events"]
    rows=[]
    for s,o in zip(steps,observed,strict=True):
        check(o["tag"]==s["tag"] and o["program_sha256"]==s["program_sha256"],"Unmatched N0 record")
        if s["phase"]=="decode":prediction=dc
        else:
            n=len(s["input_ids"]);emit=s["output_id"] is not None
            nr=min((k for k,e in profiles if e==emit),key=lambda k:abs(k-n))
            total,w,adv,wadv,other=profiles[nr,emit]
            prediction=other+max(wadv+(adv-wadv)*n/nr,(w+(total-w)*n/nr)/cal["bytes_per_cycle"])
        actual=o["completion_cycle"]-o["accepted_cycle"]
        rows.append(dict(tag=s["tag"],phase=s["phase"],tokens=len(s["input_ids"]),emit=s["output_id"] is not None,
                         predicted=prediction,actual=actual,error_percent=100*(prediction-actual)/actual))
    predicted=sum(row["predicted"] for row in rows);actual=sum(row["actual"] for row in rows)
    return dict(reference_sha256=sha(raw),rows=rows,predicted=predicted,actual=actual,error_percent=100*(predicted-actual)/actual)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--calibration",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True);a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    result=run(read(a.calibration/"summary.json"),out)
    result["independent_n0"]=n0_holdout(read(a.calibration/"summary.json"))
    result["calibration_sha256"]=sha(a.calibration/"summary.json");save(out/"summary.json",result);print(result)
