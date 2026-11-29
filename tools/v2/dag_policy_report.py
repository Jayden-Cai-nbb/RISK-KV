"""Recompute scheduler-policy effects from actual RV32 issue/consume times and frozen modeled service."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile
from common import read,save,sha
from dag_forecast import service_costs
from dag_native import REFERENCE,natural_float
from dag_policy_study import POLICIES,SCENARIOS,make_case,waits
from dag_rtl import deployment_hex
from rtl_report import add,receipt
from w1_rtl import check


def audit(z):
    with ZipFile(REFERENCE/"raw.zip") as ref:
        oracle=json.loads(ref.read("deploy/oracle.json"));gold=json.loads(ref.read("reference/cold.json"))
    f=z.read("firmware.bin");r=json.loads(z.read("study/summary.json"));costs=service_costs()
    check(hashlib.sha256(f).hexdigest()==r["firmware_sha256"] and r["calibration_sha256"]==
          hashlib.sha256(json.dumps(costs,sort_keys=True).encode()).hexdigest(),"Wrong timing inputs")
    matrix={}
    for name in SCENARIOS:
        g,e=make_case(oracle,gold,name);nodes=g["nodes"];points={}
        check(z.read(name+"/firmware.hex")==deployment_hex(f,nodes,g["catalog"]),"Changed scheduler program or DAG recipe")
        model=defaultdict(list)
        for o in e["observations"]:model[o["slot"],o["generation"]].append(o)
        for width in (1,4):
            for label in POLICIES:
                key=f"r{width}-{label}";prefix=name+"/"+key+"/"
                buf=z.read(prefix+"issued.json");issued=json.loads(buf)
                events=[l.split() for l in z.read(prefix+"events.log").decode().splitlines()]
                def rows(kind):return [list(map(int,line[1:])) for line in events if line[0]==kind]
                ac=rows("PRED_ACCEPT");cq=rows("PRED_CQ");ack=rows("PRED_CONSUME");start,=rows("PRED_START");finish,=rows("PRED_FINISH")
                bind=[line[1:] for line in events if line[0]=="ISA_ISSUE"]
                pos=[0]*4;seen=defaultdict(int)
                for d,v,a,b,c in zip(issued,bind,ac,cq,ack,strict=True):
                    t,op,mask=map(int,v[:3]);addr=int(v[3],16);slots=[s for s in range(4) if mask&(1<<s)]
                    check(t==d["tag"] and op==d["op"] and mask==d["mask"] and addr==d["code"] and
                          a==[t,d["accept"],d["instructions"]] and b==[t,d["cq"]] and c==[t,d["consume"]] and
                          d["cq"]-d["accept"]==d["predicted_service"]==(costs["scrub"] if op==24 else costs["programs"][addr]["cycles"]),
                          "Wrong actual firmware issue or predicted completion")
                    if op==24:pos[slots[0]]=0;continue
                    check(0<len(slots)<=width,"Row budget exceeded")
                    for j,s in enumerate(slots):
                        gen=int(v[11+s]);group=model[s,gen];tid=group[0]["task"];prompt=e["model_inputs"][str(tid)]
                        expected=prompt+[a["token"] for a in group[:-1]];k=d["binding"]&7
                        live=[natural_float(x) for x in (v[7:7+k] if k else [v[7+j]])]
                        check(live==expected[pos[s]:pos[s]+len(live)],"Different real tool input or generated feedback")
                        pos[s]+=len(live);seen[tid]+=int(not k)
                tools=dict(rows("PRED_TOOL"));sinks=dict(rows("PRED_SINK"));messages=defaultdict(list)
                for tid,index,token in rows("ISA_SINK_TOKEN"):
                    check(index==len(messages[tid]),"Unordered actual sink");messages[tid].append(token)
                check({str(k):v for k,v in messages.items()}==e["sinks"] and set(sinks)==set(messages) and
                      set(tools)=={n["event"] for n in nodes if n["kind"]==0} and all(tools[i]-start[0]==g["events"][i]["cycles"] for i in tools),
                      "Application or external workload changed")
                flows={f"W{f+1}":max(t for i,t in sinks.items() if nodes[i]["flow"]==f)-min(tools[n["event"]] for n in nodes if n["flow"]==f and n["kind"]==0)
                       for f in {n["flow"] for n in nodes}}
                points[key]=dict(dispatches=len(issued),firmware_cycles=finish[0]-start[0],instructions=finish[1]-start[1],
                    first_accept_to_final_cq=cq[-1][1]-ac[0][1],first_tool_to_last_sink=max(sinks.values())-min(tools.values()),
                    workflow_cycles=flows,issued_sha256=hashlib.sha256(buf).hexdigest(),**waits(issued,events,g,e,costs))
        check(len({(v["issued_int8_macs"],v["model_outputs"]) for v in points.values()})==1,"Policies changed arithmetic")
        matrix[name]=points
    for key,row in matrix["recorded"].items():
        ratios={f:j/matrix[f.lower()+"-alone"][key]["workflow_cycles"][f] for f,j in row["workflow_cycles"].items()}
        service=[1/s for s in ratios.values()];row["slowdown_relative_to_same_policy_in_isolation"]=ratios
        row["jain_normalized_service"]=sum(service)**2/(len(service)*sum(x*x for x in service))
    check(matrix==r["matrix"],"Archived strategy results differ from CPU events")
    return matrix


def freeze(a,out):
    out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"raw.zip","x") as z:
        receipt(z,"study",a.study);receipt(z,"cpu",a.build)
        add(z,"firmware.bin",(a.input/"firmware.bin").read_bytes())
        for name in SCENARIOS:
            folder=a.study/name;add(z,name+"/firmware.hex",(folder/"firmware.hex").read_bytes())
            for w in (1,4):
                for label in POLICIES:
                    key=f"r{w}-{label}"
                    add(z,name+"/"+key+"/issued.json",(folder/key/"issued.json").read_bytes())
                    lines=[l for l in (folder/key/"events.log").read_text().splitlines() if l.startswith(("ISA_","PRED_"))]
                    add(z,name+"/"+key+"/events.log",("\n".join(lines)+"\n").encode())
    with ZipFile(out/"raw.zip") as z:m=audit(z)
    save(out/"summary.json",dict(status="passed",scope="modeled NPU time, actual recorded RV32 dispatches; forty same-work policy and pressure points",
         raw_sha256=sha(out/"raw.zip"),recorded=m["recorded"],selected_native=[dict(rows=4,schedule=0),dict(rows=4,schedule=3)]))
    return m


def verify(out):
    r=read(out/"summary.json");check(r["raw_sha256"]==sha(out/"raw.zip"),"Changed policy archive")
    with ZipFile(out/"raw.zip") as z:m=audit(z)
    check(r["recorded"]==m["recorded"],"Wrong published policy projection");return m


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("freeze")
    for n in ("study","input","build","output"):c.add_argument("--"+n,type=Path,required=True)
    s.add_parser("verify").add_argument("--output",type=Path,required=True);a=p.parse_args()
    m=freeze(a,a.output) if a.action=="freeze" else verify(a.output)
    print({k:v["workflow_cycles"] for k,v in m["recorded"].items() if k.startswith("r4")})
