"""Two-by-two firmware scheduling ablation with live messages, arrival stress and isolated workflows."""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile
from common import ROOT,manifest,read,save,sha
from dag_forecast import replay,service_costs
from dag_isa import TOP,sources
from dag_native import REFERENCE
from dag_rtl import deployment_hex
from w1_rtl import check

POLICIES=("wide-rr","eager-reclaim","short-flow","short-flow-eager")
SCENARIOS=("recorded","w1-alone","w2-alone","w2-plus-4s","one-output")


def make_case(oracle,gold,name):
    nodes=oracle["nodes"]
    flows={"w1-alone":{0},"w2-alone":{1}}.get(name,{0,1})
    ids=[i for i,n in enumerate(nodes) if n["flow"] in flows];index={i:j for j,i in enumerate(ids)}
    d=deepcopy(oracle);d["nodes"]=[]
    for i in ids:
        n=deepcopy(nodes[i]);n["parents"]=sum(1<<index[j] for j in ids if n["parents"]&(1<<j))
        n["parts"]=[index[v] if isinstance(v,int) else v for v in n["parts"]]
        if n["kind"]!=0 and n["event"]:
            g=n["event"];n["event"]=(g&0xffffff00)|index[g&15]|(index[(g>>4)&15]<<4)
        if name=="one-output" and n["kind"]==1:n["limit"]=1
        d["nodes"].append(n)
    expected=dict(model_inputs={str(index[int(k)]):v for k,v in gold["model_inputs"].items() if int(k) in index},
                  sinks={str(index[int(k)]):v for k,v in gold["sinks"].items() if int(k) in index},observations=[])
    for o in gold["observations"]:
        if o["task"] not in index:continue
        if name=="one-output" and o["index"]>0:
            check(o["token"] in (151643,151645),"Truncating this application would change a downstream message");continue
        expected["observations"].append(o|{"task":index[o["task"]]})
    if name=="w2-plus-4s":
        for i in (2,3):d["events"][i]["cycles"]+=200000000
    return d,expected


def scenario(dep,oracle,gold,name,folder):
    folder.mkdir();d,expected=make_case(oracle,gold,name)
    ev=(dep/"events.txt").read_text().splitlines()
    for i in range(4):
        line=1+i*29;words=ev[line].split();words[0]=str(d["events"][i]["cycles"]);ev[line]=" ".join(words)
    (folder/"events.txt").write_text("\n".join(ev)+"\n",encoding="ascii",newline="\n")
    (folder/"firmware.hex").write_bytes(deployment_hex((dep/"firmware.bin").read_bytes(),d["nodes"],d["catalog"]))
    save(folder/"oracle.json",d)
    return d,expected


def waits(issued,events,graph,gold,costs):
    bind=[v[1:] for v in events if v[0]=="ISA_ISSUE"]
    tools={int(v[1]):int(v[2]) for v in events if v[0]=="PRED_TOOL"}
    owner={(r["slot"],r["generation"]):r["task"] for r in gold["observations"]}
    count=Counter(r["task"] for r in gold["observations"]);done={i:tools[n["event"]] for i,n in enumerate(graph["nodes"]) if n["kind"]==0}
    picks=Counter();live={};peak=macs=weights=0;delays=[]
    for c,w in zip(issued,bind,strict=True):
        slots=[s for s in range(4) if c["mask"]&(1<<s)];gens=list(map(int,w[11:]))
        if c["op"]==24:
            s=slots[0];task=owner[s,gens[s]+1];parents=graph["nodes"][task]["parents"]
            earliest=max([done[owner[s,gens[s]]],*(done[i] for i in range(len(graph["nodes"])) if parents&(1<<i))])
            check(c["accept"]>=earliest,"Scrub issued before its release condition");delays.append(dict(successor=task,flow=graph["nodes"][task]["flow"],
                ready=earliest,scrub_accept=c["accept"],ready_to_scrub=c["accept"]-earliest))
            del live[s];continue
        shape=costs["programs"][c["code"]];macs+=shape["macs"];weights+=shape["operand_bytes"]
        for s in slots:
            tid=owner[s,gens[s]];live[s]=tid
            if not c["binding"]:
                picks[tid]+=1
                if picks[tid]==count[tid]:done[tid]=c["consume"]
        peak=max(peak,len(live))
    check(picks==count,"Missing genuine model output")
    return dict(ready_to_scrub=delays,peak_slots=peak,model_outputs=sum(count.values()),issued_int8_macs=macs,mxu_operand_bytes=weights)


def study(a,out,r):
    dep=a.input.resolve();built=read(a.build/"summary.json");d=read(dep/"summary.json")
    exe=a.build.resolve()/"obj"/("V"+TOP)
    check(d["status"]==built["status"]=="passed" and built["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()} and
          sha(exe)==built["executable_sha256"] and sha(dep/"firmware.bin")==d["firmware_sha256"],"Wrong scheduler build or firmware")
    with ZipFile(REFERENCE/"raw.zip") as z:
        graph=json.loads(z.read("deploy/oracle.json"));gold=json.loads(z.read("reference/cold.json"))
        check(read(dep/"oracle.json")==graph and (dep/"events.txt").read_bytes()==z.read("deploy/events.txt") and
              (dep/"firmware.hex").read_bytes().splitlines()[8192:]==z.read("deploy/firmware.hex").splitlines()[8192:],"Different DAG deployment")
    costs=service_costs();matrix={}
    for name in SCENARIOS:
        folder=out/name;g,expected=scenario(dep,graph,gold,name,folder);points={}
        for width in (1,4):
            for policy,label in enumerate(POLICIES):
                key=f"r{width}-{label}";trial=folder/key;trial.mkdir()
                result=replay(exe,folder,costs,expected,width,trial,schedule=policy)
                result.update(waits(read(trial/"issued.json"),[l.split() for l in (trial/"events.log").read_text().splitlines()],g,expected,costs))
                points[key]=result
        check(len({(x["issued_int8_macs"],x["model_outputs"]) for x in points.values()})==1,"Scheduling changed arithmetic or outputs")
        matrix[name]=points
        print(name,[(k,v["first_tool_to_last_sink"]) for k,v in points.items() if k.startswith("r4-")],flush=True)
    for key,row in matrix["recorded"].items():
        slowdown={flow:jct/matrix[flow.lower()+"-alone"][key]["workflow_cycles"][flow] for flow,jct in row["workflow_cycles"].items()}
        service=[1/s for s in slowdown.values()];row["slowdown_relative_to_same_policy_in_isolation"]=slowdown
        row["jain_normalized_service"]=sum(service)**2/(len(service)*sum(x*x for x in service))
    r.update(matrix=matrix,firmware_sha256=d["firmware_sha256"],firmware_bytes=d["bytes"],build_sha256=sha(a.build/"summary.json"),
             calibration_sha256=hashlib.sha256(json.dumps(costs,sort_keys=True).encode()).hexdigest())


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("input","build","output"):p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);r=manifest([Path(__file__),ROOT/"firmware/v2/dag_runtime.c",
         ROOT/"tools/v2/dag_forecast.py",ROOT/"tools/v2/dag_rtl.py"])
    r.update(status="running",scope="real RV32 dispatch and reference-checked input/output; calibrated accelerator service, not RTL JCT")
    try:save(out/"summary.json",r);study(a,out,r);r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
