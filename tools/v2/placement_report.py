"""Audit the real MAServeBench placement-admission application on its two resource budgets."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import Path as ZipPath,ZipFile

from common import ROOT,read,save,sha
from replay import load_trace,schedule
from rtl_report import add
from w1_rtl import check
from workload import MAS_COMMIT,placement_case


def payload(z,key):
    return json.loads(z.read(key))


def evidence(z,backend,budget,manifest):
    case=placement_case(budget);canonical=f"W6-vu440-{budget}"
    # The first capture used a provisional ID before the PRD's W4/W5 reservations were reconciled.
    summary,=[w for w in manifest["workloads"] if w["workload"] in (canonical,f"W4-vu440-{budget}")]
    name=summary["workload"];key=f"{backend}/{name}/"
    trace=z.read(key+"workload.jsonl")
    check(hashlib.sha256(trace).hexdigest()==summary["trace_sha256"] and
          hashlib.sha256(z.read(key+"native.jsonl")).hexdigest()==summary["native_events_sha256"],"Application trace identity changed")
    header,ops=load_trace(ZipPath(z,at=key+"workload.jsonl"))
    timeline=schedule(ops);model=header["model"];graph=payload(z,key+"graph.json");native=payload(z,key+"native-summary.json")
    sources={p:sha(ROOT/p) for p in case["provenance"]}
    check(header["model"]==manifest["model"] and header["workload"]==name and header["placement_lut_budget"]==budget and
          header["evidence_sha256"]==summary["sources"]==sources and header["prompt_policy"]=="grounded" and
          header["dtype"]=={"bf16":"bfloat16","int8":"native_int8"}[backend] and header["max_new"]==8 and
          set(graph["operations"])=={op["id"] for op in ops},"Model, experiment or measured source differs")
    workers={};token_ids={};npu=0
    tool_evidence=[{k:r[k] for k in ("title","content")} for r in case["sources"]]
    for op in ops:
        i=op["id"];record=graph["operations"][i]
        check(record["kind"]==op["kind"] and record["status"]=="completed","Unfinished application operation")
        if op["kind"]=="tool":
            check(record["snapshot"]==op["snapshot"]==tool_evidence,"Incomplete or altered routed-MXU tool evidence")
            continue
        role=op["role"];request=record["payload"]
        u=json.loads(request["messages"][-1]["content"])
        check(u["task"]==case["query"] and request["model"]==model["id"] and request["temperature"]==0 and
              request["chat_template_kwargs"]=={"enable_thinking":False},"Different application request or decoding")
        artifact,=[a for a in graph["artifacts"].values() if a["producer"]==i]
        text=artifact["content"]
        check(hashlib.sha256(text.encode()).hexdigest()==artifact["hash"],"Changed model output")
        if role=="Worker":
            check(len(op["parents"])==1 and u["tool_evidence"]==tool_evidence,"Worker did not consume its own evidence")
            workers[i]=(u["role_index"],text)
        else:
            check(role=="Reducer" and len(workers)==2 and set(op["parents"])==set(workers) and
                  [r["content"] for r in u["inputs"]]==[text for _,text in sorted(workers.values())],
                  "Reducer did not see both actual Worker messages")
            check(native["final_answer_hash"]==artifact["hash"] and summary["answer"]==text,"Different published answer")
        token_ids[i]=op["output_ids"]
        if backend=="int8":
            commands=op["isa_commands"]
            check(sum(c.get("tokens",0) for c in commands)==len(op["input_ids"])+len(op["output_ids"])-1,
                  "Wrong number of retired cold model inputs")
            npu+=sum(c["op"] in ("prefill","decode") for c in commands)
    calls=[o for o in ops if o["kind"]=="llm"]
    answer=summary["answer"];admit=answer.strip()==case["expected"]
    check(len(ops)==5 and len(calls)==3 and len(workers)==2 and summary["quality"]["expected"]==case["expected"] and
          summary["quality"]["exact_answer"]==admit,"Incomplete decision or wrong application quality")
    return dict(workload=canonical,capture_id=name,lut_budget=budget,reference_columns=int(case["expected"]),
                worker_messages=[s for _,s in sorted(workers.values())],answer=answer,
                exact_answer=admit,admission="accepted" if admit else "review_required",prompt_tokens=sum(len(c["input_ids"]) for c in calls),
                output_ids=[token_ids[c["id"]] for c in calls],stop=[c["stop"] for c in calls],
                tool_operations=len(ops)-len(calls),isa_kernel_calls=npu,application_host_ns=summary["application_wall_ns"],
                host_service_replay_ns=max(r["finish_ns"] for r in timeline.values()))


def audit(z):
    arms={};models=[]
    for backend in ("bf16","int8"):
        report=payload(z,backend+"/manifest.json")
        check(report["status"]=="completed" and report["benchmark_commit"]==MAS_COMMIT and len(report["workloads"])==2,
              "Expected both completed placement requests")
        arms[backend]=[evidence(z,backend,n,report) for n in (80000,140000)]
        models.append(report["model"])
    check(models[0]==models[1],"Different model or tokenizer")
    replay=payload(z,"bf16/replay.json")
    check(replay["status"]=="passed" and replay["native_manifest_sha256"]==hashlib.sha256(z.read("bf16/manifest.json")).hexdigest() and
          all(w["independent_generate_tokens_checked"]==sum(map(len,r["output_ids"])) for w,r in zip(replay["workflows"],arms["bf16"],strict=True)),
          "Independent greedy generation did not reproduce every BF16 output")
    if "first-failure.json" in z.namelist():
        bad=payload(z,"first-failure.json")
        check(bad["status"]=="failed" and "qwen3" in bad["error"].lower() and bad["versions"]["transformers"]!="4.51.3",
              "Incorrect first frontend failure")
    return dict(scope="Qwen placement decision using real OOC and NPU pilot measurements; host application times",runs=arms)


def collect(a):
    from transformers import AutoTokenizer
    tokenizer=AutoTokenizer.from_pretrained(a.model,local_files_only=True)
    a.output.mkdir(parents=True,exist_ok=False)
    with ZipFile(a.output/"raw.zip","x") as z:
        if a.first:add(z,"first-failure.json",(a.first/"manifest.json").read_bytes())
        for backend,folder in (("bf16",a.bf16),("int8",a.int8)):
            report=read(folder/"manifest.json")
            check(report["status"]=="completed" and sha(a.model/"tokenizer.json")==report["model"]["files"]["tokenizer.json"],"Wrong tokenizer")
            add(z,backend+"/manifest.json",(folder/"manifest.json").read_bytes())
            for case in report["workloads"]:
                name=case["workload"];d=folder/name;key=backend+"/"+name+"/"
                graph_file,=d.rglob("*_execution_graph.json");graph=read(graph_file)
                native_summary,=d.rglob("*_summary.json");events,=graph_file.parent.glob("*.jsonl")
                _,ops=load_trace(d/"workload.jsonl")
                for op in (o for o in ops if o["kind"]=="llm"):
                    messages=graph["operations"][op["id"]]["payload"]["messages"]
                    art,=[r for r in graph["artifacts"].values() if r["producer"]==op["id"]]
                    check(tokenizer.apply_chat_template(messages,tokenize=True,add_generation_prompt=True,enable_thinking=False)==op["input_ids"]
                          and tokenizer.decode(op["output_ids"],skip_special_tokens=True)==art["content"],"Different actual prompt or model emission")
                for n,f in (("workload.jsonl",d/"workload.jsonl"),("graph.json",graph_file),("native-summary.json",native_summary),("native.jsonl",events)):
                    add(z,key+n,f.read_bytes())
        add(z,"bf16/replay.json",(a.replay/"summary.json").read_bytes())
    with ZipFile(a.output/"raw.zip") as z:result=audit(z)
    save(a.output/"summary.json",dict(status="verified",raw_sha256=sha(a.output/"raw.zip"),result=result))
    attach_sources(a)
    return result


def attach_sources(a):
    out=a.output
    with ZipFile(out/"raw.zip") as z:
        sources=payload(z,"bf16/manifest.json")["sources"]
        check(sources==payload(z,"int8/manifest.json")["sources"],"Backends used different workload adapters")
    entries={}
    for name,h in sources.items():
        path=(ROOT/name).resolve()
        check(path.is_relative_to(ROOT),"Unknown capture source")
        if name=="tools/v2/workload.py" and a.adapter_source:path=a.adapter_source
        check(sha(path)==h,"Supply the measured source revision for "+name)
        entries[name]=path
    with ZipFile(out/"capture-source.zip","x") as z:
        for name,path in sorted(entries.items()):add(z,name,path.read_bytes())
    record=read(out/"summary.json");record["source_sha256"]=sha(out/"capture-source.zip");save(out/"summary.json",record)
    return verify(out)


def verify(out):
    record=read(out/"summary.json");check(record["raw_sha256"]==sha(out/"raw.zip"),"Changed placement evidence")
    with ZipFile(out/"raw.zip") as z:
        result=audit(z);sources=payload(z,"bf16/manifest.json")["sources"]
    if "source_sha256" in record:
        check(sha(out/"capture-source.zip")==record["source_sha256"],"Changed capture sources")
        with ZipFile(out/"capture-source.zip") as z:
            check({k:hashlib.sha256(z.read(k)).hexdigest() for k in z.namelist()}==sources,"Actual capture adapter differs")
    check(record["result"]==result,"Changed workload result");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest="action",required=True)
    c=subs.add_parser("collect")
    for k in ("bf16","int8","model","replay"):c.add_argument("--"+k,type=Path,required=True)
    c.add_argument("--first",type=Path)
    snapshot=subs.add_parser("sources")
    for cmd in (c,snapshot):cmd.add_argument("--adapter-source",type=Path,help="Exact workload adapter from the captured revision")
    for sub in (c,snapshot,subs.add_parser("verify")):sub.add_argument("--output",type=Path,required=True)
    a=p.parse_args();data={"collect":lambda:collect(a),"sources":lambda:attach_sources(a),"verify":lambda:verify(a.output)}[a.action]()
    print({arm:[(c["answer"],c["admission"]) for c in runs] for arm,runs in data["runs"].items()})
