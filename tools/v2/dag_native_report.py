"""Recompute the prospective cold-graph forecast and the native retirement ledger from raw events."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from common import ROOT,read,save,sha
from dag_forecast import service_costs
from dag_native import GraphTrace,REFERENCE,reference
from rtl_report import add,receipt
from w1_rtl import check


def audit_forecast(z):
    summary=json.loads(z.read("predict/summary.json"))
    data=z.read("service.json")
    check(hashlib.sha256(data).hexdigest()==summary["costs_sha256"] and
          json.loads(data)==json.loads(json.dumps(service_costs())),"Forecast training inputs or resource demands changed")
    costs=json.loads(data)
    result={}
    fixed=None
    for name in ("fixed-cycle","fixed-skip","rows1","rows2","rows3","rows4"):
        raw=z.read(name+"/issued.json");issued=json.loads(raw)
        ref=summary["fixed_delay_equivalence"] if name.startswith("fixed") else summary["predictions"][name[-1]]
        check(hashlib.sha256(raw).hexdigest()==ref["issued_sha256"],"Changed RV32 predicted issues")
        e=[l.split() for l in z.read(name+"/events.log").decode().splitlines()]
        def records(k):return [list(map(int,r[1:])) for r in e if r[0]==k]
        accepted=records("PRED_ACCEPT");available=records("PRED_CQ");consumed=records("PRED_CONSUME")
        for d,a,b,c in zip(issued,accepted,available,consumed,strict=True):
            expect=(8192 if name.startswith("fixed") else costs["scrub"] if d["op"]==24 else costs["programs"][str(d["code"])]["cycles"])
            check(a==[d["tag"],d["accept"],d["instructions"]] and b==[d["tag"],d["cq"]] and c==[d["tag"],d["consume"]] and
                  c[1]>=b[1] and b[1]-a[1]==d["predicted_service"]==expect,"Changed predicted service or handoff")
        begin,=records("PRED_START");end,=records("PRED_FINISH");tools=dict(records("PRED_TOOL"));sinks=dict(records("PRED_SINK"))
        measure=dict(dispatches=len(issued),firmware_cycles=end[0]-begin[0],instructions=end[1]-begin[1],
            first_accept_to_final_cq=available[-1][1]-accepted[0][1],first_tool_to_last_sink=max(sinks.values())-min(tools.values()),
            workflow_cycles=dict(W1=sinks[10]-min(tools[0],tools[1]),W2=sinks[15]-min(tools[2],tools[3])),issued_sha256=hashlib.sha256(raw).hexdigest())
        check(measure==ref,"Forecast window changed")
        if name=="fixed-cycle":fixed=(raw,e)
        elif name=="fixed-skip":check((raw,e)==fixed,"The parked-CPU time jump changed the visible trajectory")
        else:result[name[-1]]=measure
    return result


def freeze(a,out):
    out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"forecast-raw.zip","x") as z:
        receipt(z,"predict",a.run);receipt(z,"cpu",a.build)
        add(z,"service.json",(a.run/"service.json").read_bytes())
        for key in ("fixed-cycle","fixed-skip","rows1","rows2","rows3","rows4"):
            add(z,key+"/issued.json",(a.run/key/"issued.json").read_bytes())
            lines=[l for l in (a.run/key/"events.log").read_text().splitlines() if l.startswith(("PRED_","ISA_"))]
            add(z,key+"/events.log",("\n".join(lines)+"\n").encode())
    with ZipFile(out/"forecast-raw.zip") as z:result=audit_forecast(z)
    save(out/"forecast.json",dict(scope="prospective full cold graphs; warm worker kernels and two previous cold FEED probes used for training",
         status="frozen",raw_sha256=sha(out/"forecast-raw.zip"),predictions=result))
    return result


def verify_forecast(out):
    f=read(out/"forecast.json")
    check(sha(out/"forecast-raw.zip")==f["raw_sha256"],"Forecast archive changed")
    with ZipFile(out/"forecast-raw.zip") as z:result=audit_forecast(z)
    check(result==f["predictions"],"Different prospective forecast")
    return result


def audit_native(z,forecasts,*,arms=(("1","rows1",1,0),("4","rows4",4,0)),firmware=None):
    with ZipFile(REFERENCE/"raw.zip") as ref:
        oracle=json.loads(ref.read("deploy/oracle.json"))
        dep=json.loads(ref.read("deploy/summary.json"))
    gold=reference(oracle);results={};identity=[];shapes=service_costs()["programs"]
    for label,member,width,policy in arms:
        key=member+"/";run=json.loads(z.read(key+"summary.json"))
        numbers={(v["tag"],v["slot"]):v for v in json.loads(z.read(key+"numerical.json"))}
        def snapshot(tag,owner,expected):
            row=numbers.pop((tag,owner["slot"]))
            check(owner["generation"]==row["generation"] and owner["task"]==row["task"] and
                  row.get("token")==expected.get("token"),"Changed retired numerical identity")
            return {k:row[k] for k in ("slot_sha256","logits","valid_kv") if k in row}
        tr=GraphTrace(oracle,gold,width)
        for line in z.read(key+"events.log").decode().splitlines():tr.event(line,snapshot)
        observed=tr.result()
        check(not numbers and observed==run["result"] and run["row_limit"]==width and run.get("schedule",0)==policy and
              run["initial_image_sha256"]==dep["inputs"]["dram_0.bin"] and run["deployed_hex_sha256"]==(firmware or dep["deployed_hex_sha256"]),
              "Different cold workload, results or physical image")
        options=json.loads(z.read(key+"options.json"))
        check(options==dict(row_limit=width,schedule=policy,ddr=sorted(("+axi_seed=7440","+axi_stall=10","+axi_lat=8",
              "+nat_wdl=12","+nat_cq=16","+nat_wq=16"))),"Different native memory timing or hardware dispatch selection")
        identity.append((run["build_sha256"],run["deploy_sha256"],options["ddr"]))
        work=0;totals=defaultdict(int)
        for row in tr.commands:
            service=row["service"]
            if row["op"]==9:
                shape=shapes[row["code"]]
                check(shape["mxu_advances"]==service["mxu_advances"],"Actual tile differs from issued matrix shapes")
                work+=shape["macs"]
            for k in ("npu_cycles","mxu_advances","chunk_wait","scale_wait","row_wait","native_stall"):totals[k]+=service[k]
        estimate=forecasts[label]
        per_flow={n:100*(estimate["workflow_cycles"][n]-f["cycles"])/f["cycles"] for n,f in observed["flows"].items()}
        results[label]=dict(**observed,issued_int8_macs=work,counters=dict(totals),forecast_error_percent=per_flow,
              makespan_error_percent=100*(estimate["first_tool_to_last_sink"]-observed["first_tool_to_last_sink"])/observed["first_tool_to_last_sink"])
    check(len(set(r["issued_int8_macs"] for r in results.values()))==1 and all(i==identity[0] for i in identity),"Different hardware, memory timing or model work")
    return results


def archive_trial(z,key,folder,build):
    r=receipt(z,key,folder)
    check(r["build_sha256"]==sha(build/"summary.json") and all(sha(folder/n)==h for n,h in r["artifacts"].items()),"Changed live trial")
    argv=r["simulation_command"]
    select=dict(arg[1:].split("=",1) for arg in argv if arg.startswith(("+row_limit=","+schedule=")))
    options=dict(row_limit=int(select["row_limit"]),schedule=int(select.get("schedule",0)),
                 ddr=sorted(arg for arg in argv if arg.startswith(("+axi_","+nat_"))))
    add(z,key+"/options.json",json.dumps(options,sort_keys=True).encode())
    add(z,key+"/numerical.json",(folder/"numerical.json").read_bytes())
    events=[l for l in (folder/"simulation.log").read_text().splitlines() if l.startswith("DAG_")]
    add(z,key+"/events.log",("\n".join(events)+"\n").encode())


def collect(a,out):
    forecast=verify_forecast(out)
    with ZipFile(out/"raw.zip","x") as z:
        receipt(z,"native",a.build)
        for w,folder in ((1,a.rows1),(4,a.rows4)):
            archive_trial(z,f"rows{w}",folder,a.build)
    with ZipFile(out/"raw.zip") as z:result=audit_native(z,forecast)
    save(out/"summary.json",dict(status="passed",scope="continuous cold four-context native RTL, actual RV32 and tool releases",
         forecast_sha256=sha(out/"forecast.json"),raw_sha256=sha(out/"raw.zip"),runs=result))
    return result


def verify(out):
    summary=read(out/"summary.json")
    check(sha(out/"raw.zip")==summary["raw_sha256"] and sha(out/"forecast.json")==summary["forecast_sha256"],"Changed cold native evidence")
    with ZipFile(out/"raw.zip") as z:result=audit_native(z,verify_forecast(out))
    check(json.loads(json.dumps(result))==summary["runs"],"Changed full native report")
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    for name,fields in (("freeze",("run","build","output")),("collect",("rows1","rows4","build","output")),
                        ("verify",("output",)),("verify-forecast",("output",))):
        cmd=sub.add_parser(name)
        for field in fields:cmd.add_argument("--"+field,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve()
    values={"freeze":lambda:freeze(a,out),"collect":lambda:collect(a,out),"verify":lambda:verify(out),
            "verify-forecast":lambda:verify_forecast(out)}[a.action]()
    print({k:r["first_tool_to_last_sink"] for k,r in values.items()})
