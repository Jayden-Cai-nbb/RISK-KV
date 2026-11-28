"""Resource-event replay for native Worker kernels, with a separated timing calibration and holdout."""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
from math import ceil
from pathlib import Path
from statistics import mean,median
from zipfile import ZipFile

from common import ROOT, read, save, sha
from w1_rtl import check

TRAIN=ROOT/"evidence/v2/four-worker-batch/raw.zip"


@dataclass
class Work:
    id:str
    resource:str
    parents:tuple=()
    before:float=0.0
    compute:float=0.0
    memory:float=0.0
    reserve:int=0
    release:int=0
    priority:int=0
    merge_key:str=""
    cacheable:float=0


def replay(work,limits,ddr_bytes_per_cycle,kv_bytes,*,merge=None,sram_bytes=0,tile_bytes=128<<10):
    """Share DDR among active transfers. A resource stays occupied until compute AND traffic retire."""
    check(ddr_bytes_per_cycle>0 and kv_bytes>=0,"Invalid resource capacity")
    defs={w.id:w for w in work}
    check(len(defs)==len(work) and all(min(w.before,w.compute,w.memory,w.reserve,w.release)>=0 and
          set(w.parents)<=set(defs) and limits.get(w.resource,0)>0 for w in work),"Invalid resource DAG")
    waiting=list(work);pending={};done=set();start={};end={};now=0.0;available=kv_bytes
    area=Counter();peak_kv=0;eps=1e-6;groups={};lanes={};cache=set();ddr_traffic=0;dispatches=Counter()
    while waiting or pending:
        occupied=Counter(defs[k].resource for k in pending)
        ready=[w for w in sorted(waiting,key=lambda x:x.priority) if set(w.parents)<=done]
        for w in ready:
            if w not in waiting or occupied[w.resource]>=limits[w.resource] or w.reserve>available:continue
            members=[w];d=w
            if merge is not None and w.merge_key:
                peers=[x for x in ready if x in waiting and x.resource==w.resource and x.merge_key==w.merge_key]
                members,d=merge(peers)
                check(members and members[0]==w and all(not x.reserve and not x.release for x in members),"Invalid grouped service")
            for x in members:waiting.remove(x);start[x.id]=now
            slot=next(i for i in range(limits[w.resource]) if (w.resource,i) not in lanes.values())
            lane=(w.resource,slot);lanes[w.id]=lane;groups[w.id]=members
            warm=min(d.cacheable,(sram_bytes//tile_bytes)*tile_bytes) if lane in cache else 0
            if d.cacheable:cache.add(lane)
            traffic=d.memory-warm;check(traffic>=0,"SRAM demand exceeds payload")
            occupied[w.resource]+=1;available-=sum(x.reserve for x in members);ddr_traffic+=traffic;dispatches[w.resource]+=1
            peak_kv=max(peak_kv,kv_bytes-available)
            pending[w.id]=[float(d.before),float(d.compute),float(traffic)]
        completed=[k for k,v in pending.items() if max(v)<=eps]
        if completed:
            for k in completed:
                del pending[k],lanes[k]
                for m in groups.pop(k):end[m.id]=now;done.add(m.id);available+=m.release
                check(available<=kv_bytes,"Unowned KV release")
            continue
        check(pending,"Cyclic DAG or insufficient resident KV capacity")
        readers=sum(tail<=eps and data>eps for tail,_,data in pending.values())
        share=ddr_bytes_per_cycle/max(readers,1)
        deadlines=[]
        for tail,compute,data in pending.values():
            if tail>eps:deadlines.append(tail)
            else:
                if compute>eps:deadlines.append(compute)
                if data>eps:deadlines.append(data/share)
        dt=min(deadlines)
        for k,v in pending.items():
            area[defs[k].resource]+=dt
            if v[0]>eps:v[0]=max(0.0,v[0]-dt)
            else:v[1]=max(0.0,v[1]-dt);v[2]=max(0.0,v[2]-share*dt)
        now+=dt
    return dict(cycles=now,start=start,end=end,occupied_cycles=dict(area),peak_kv_bytes=peak_kv,
                ddr_bytes=ddr_traffic,dispatches=dict(dispatches))


def read_arm(z,arm):
    trial=json.loads(z.read("isa/summary.json"))["arms"][arm]
    ops=json.loads(z.read("isa/"+arm+"-ops.json"));launches=trial["launches"]
    run=json.loads(z.read(arm+"/summary.json"))
    return launches,ops,run


def fit(native):
    import csv
    with native.open(encoding="utf8",newline="") as stream:
        records=list(csv.DictReader(stream))
    anchor=next(int(r["cycles"]) for r in records if r["memory"]=="nominal" and r["variant"]=="d16")
    factors={r["memory"]+"/"+r["variant"]:int(r["cycles"])/anchor for r in records}
    with ZipFile(TRAIN) as z:
        samples=[read_arm(z,a) for a in ("serial","batch")]
    # No timing from the held-out GSM workloads enters this fit. Estimate
    # delivered bytes/cycle from the fastest training kernel under the same memory model.
    rate=max(64*(c["read_beats"]+c["write_beats"])/c["npu_cycles"] for _,_,run in samples for c in run["counters"])
    check(rate<=128,"Observed bandwidth exceeds two 64-byte channels")
    points={};load_miss=[];load_hit=[]
    for launches,ops,run in samples:
        n=len(launches[0]["slots"]);count=len(launches)
        check(all(len(d["slots"])==n for d in launches),"Training shape changed inside an arm")
        operand=sum(o["payload_bytes"] for o in ops)/count
        extra=[];reads=[];writes=[];previous=None
        for d,c in zip(launches,run["counters"],strict=True):
            rb=c["read_beats"]*64;wb=c["write_beats"]*64
            reads.append(rb-operand);writes.append(wb)
            extra.append(c["npu_cycles"]-max(c["mxu_advances"],(rb+wb)/rate))
            ticks=c["device_service_cycles"]-c["npu_cycles"]
            if previous==d["program"]:load_hit.append(ticks)
            else:load_miss.append(ticks/d["insns"])
            previous=d["program"]
        points[str(n)]=dict(nonoperand_read=mean(reads),write=mean(writes),nonoverlap=max(0,mean(extra)))
    check(load_hit and load_miss and set(points)=={"1","4"},"Missing loader or shape calibration")
    return dict(training_sha256=sha(TRAIN),qkv_csv_sha256=sha(native),bytes_per_cycle=rate,
                loader_hit_cycles=median(load_hit),loader_miss_cycles_per_instruction=median(load_miss),
                points=points,operator_time_ratios=factors)


def value(cal,n,key):
    a,b=cal["points"]["1"][key],cal["points"]["4"][key]
    return a+(n-1)*(b-a)/3


def demand(ops,launches):
    n=len(launches);width=len(launches[0]["slots"])
    check(all(len(d["slots"])==width and all(p//256==0 for p in d["positions"]) for d in launches),
          "This calibration requires uniform row widths within a single attention bucket")
    accum=Counter()
    for r in ops:
        accum["operands"]+=r["payload_bytes"];accum["macs"]+=r["issued_int8_macs"]
        if r["operand"].startswith("kv_"):accum["kv_operand_bytes"]+=r["payload_bytes"]
        else:accum["matrix_bytes"]+=r["payload_bytes"]
    return {k:v/n for k,v in accum.items()}


def forecast(cal,ops,launches,*,npus=1,columns=4,bandwidth=128,depth=16,latency=8,sram=0,tile=128<<10,
             page=16,kv_budget=1<<30,cpu_cycles=0,copy_bytes=0,schedule="fifo",fixed_order=True):
    check(npus>0 and columns>0 and 0<bandwidth<=128 and tile>0 and page>0 and latency>0,"Invalid DSE point")
    n=len(launches[0]["slots"]);shape=demand(ops,launches);count=len(launches)
    # Each ISA tile supplies its actual N, K and live M. Recompute row passes
    # for a different column count without treating a packed four-row MAC as one MAC.
    advances=sum(o["issued"]*o["n"]*o["k_blocks"]*ceil(o["m"]/columns) for o in ops)/count
    case="nominal" if latency==8 else "long_read"
    factor=cal["operator_time_ratios"].get(f"{case}/d{depth}",1)
    rate=min(bandwidth,cal["bytes_per_cycle"]/factor,2*depth*64/latency)
    state={};work=[];prior=[];last_kernel={};cached=set()
    # The four private contexts exist at this warm checkpoint. DSE counts the
    # required frame allocation explicitly and returns capacity-infeasible points.
    lengths={s:max(p+1 for d in launches for slot,p in zip(d["slots"],d["positions"]) if slot==s)
             for s in set(s for d in launches for s in d["slots"])}
    physical=sum(ceil(n/page)*page*28*8*(2*128+8) for n in lengths.values())
    work.append(Work("resident","allocator",reserve=physical))
    if copy_bytes:work.append(Work("copy","dma",("resident",),memory=2*copy_bytes))
    for i,d in enumerate(launches):
        key=f"k{i}";slots=d["slots"];parents={state.get(s,"resident") for s in slots}
        if fixed_order and prior:parents.add(prior[-1])
        if i==0 and copy_bytes:parents.add("copy")
        cpu="issue"+str(i);work.append(Work(cpu,"cpu",tuple(parents),before=cpu_cycles))
        # Fixed-order prediction models the actual single loader; exploratory
        # multi-NPU points pin kernels to lanes by round robin.
        lane=i%npus;hit=last_kernel.get(lane)==d["program"]
        loader=cal["loader_hit_cycles"] if hit else cal["loader_miss_cycles_per_instruction"]*d["insns"]
        last_kernel[lane]=d["program"]
        resident=min(shape["matrix_bytes"],(sram//tile)*tile)
        removed=resident if lane in cached else 0;cached.add(lane)
        traffic=shape["operands"]+value(cal,n,"nonoperand_read")+value(cal,n,"write")-removed
        rank=(-len(slots) if schedule=="wide_first" else i)
        work.append(Work(key,"npu"+str(lane),(cpu,),before=loader+value(cal,n,"nonoverlap"),compute=advances,
                         memory=traffic,priority=rank))
        for slot in slots:state[slot]=key
        prior.append(key)
    work.append(Work("reclaim","allocator",tuple(set(state.values())),release=physical))
    info=replay(work,{"cpu":1,"dma":1,"allocator":1,**{"npu"+str(i):1 for i in range(npus)}},rate,kv_budget)
    return dict(cycles=info["cycles"],ddr_bytes=info["ddr_bytes"],peak_kv_bytes=info["peak_kv_bytes"],
                machine_macs=shape["macs"]*count,rate=rate,resource_occupancy=info["occupied_cycles"])


def predict(cal,trial):
    data=read(trial/"summary.json")
    check(data["status"]=="passed" and all(m.startswith("gsm128/") for m in data["members"]),"Use independent GSM traces")
    arms={}
    for arm in ("serial","batch"):
        launches=data["arms"][arm]["launches"];ops=read(trial/(arm+"-ops.json"))
        arms[arm]=forecast(cal,ops,launches)
    return dict(traces=data["members"],isa_summary_sha256=sha(trial/"summary.json"),arms=arms)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("calibrate");c.add_argument("--native",type=Path,required=True)
    h=s.add_parser("predict");h.add_argument("--isa",type=Path,required=True);h.add_argument("--calibration",type=Path,required=True)
    v=s.add_parser("compare");v.add_argument("--prediction",type=Path,required=True);v.add_argument("--arm",choices=("serial","batch"),required=True)
    v.add_argument("--rtl",type=Path,required=True);v.add_argument("--input",type=Path,required=True)
    for f in (c,h,v):f.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    if a.action=="calibrate":result=fit(a.native)
    elif a.action=="predict":
        result=predict(read(a.calibration/"summary.json"),a.isa);result["calibration_sha256"]=sha(a.calibration/"summary.json")
    else:
        pred=read(a.prediction/"summary.json");rtl=read(a.rtl/"summary.json")
        pack=read(a.input/"summary.json")
        check(rtl["status"]==pack["status"]=="passed" and rtl["arm"]==a.arm and
              rtl["pack_sha256"]==sha(a.input/"summary.json") and pack["isa_summary_sha256"]==pred["isa_summary_sha256"],
              "Missing matched native holdout")
        t=rtl["total"]["device_service_cycles"];estimate=pred["arms"][a.arm]["cycles"]
        result=dict(arm=a.arm,observed=t,predicted=estimate,error_percent=100*(estimate-t)/t,
                    rtl_sha256=sha(a.rtl/"summary.json"),prediction_sha256=sha(a.prediction/"summary.json"))
    result["status"]="passed";result["model_sha256"]=sha(Path(__file__));save(out/"summary.json",result);print(result)
