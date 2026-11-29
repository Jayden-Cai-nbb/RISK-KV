"""Deploy two measured W6 fork/join applications using the delivered ROM code and unchanged native DDR image."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from zipfile import ZipFile

from common import manifest,read,save,sha
from dag_board_kit import reference
from dag_rtl import deployment_hex,fork_join_tasks
from placement_report import verify
from w1_rtl import check


def deploy(a,out,r):
    from transformers import AutoTokenizer
    study=verify(a.evidence)
    dep,stock,events,rom,_,_,_=reference()
    original=a.base/"dram_0.bin"
    check(sha(original)==dep["inputs"]["dram_0.bin"] and (a.base/"firmware.hex").read_bytes()==rom and
          (a.base/"events.txt").read_bytes()==events,"Supply the restored four-slot station payload")
    tokenizer=AutoTokenizer.from_pretrained(a.model,local_files_only=True)
    traces=[];digests=[];limits=[]
    with ZipFile(a.evidence/"raw.zip") as z:
        for trial in study["runs"]["int8"]:
            data=z.read(f"int8/{trial['capture_id']}/workload.jsonl");header,*ops=map(json.loads,data.splitlines())
            check(sha(a.model/"tokenizer.json")==header["model"]["files"]["tokenizer.json"] and
                  all(len(o["input_ids"])+header["max_new"]-1<=256 for o in ops if o["kind"]=="llm"),
                  "Captured W6 exceeds the pinned tokenizer or kernel position window")
            traces.append(ops);digests.append(hashlib.sha256(data).hexdigest());limits.append(header["max_new"])
    nodes,tools,reducers=fork_join_tasks(traces,tokenizer)
    sinks=[]
    for flow in range(2):
        for task,n in enumerate(nodes):
            if n["flow"]!=flow:continue
            if n["kind"]==1:n.update(warm=0,limit=limits[flow])
            elif n["kind"]==2:
                n.update(kind=1,slot=flow*2,warm=0,limit=limits[flow])
                sinks.append((flow,task))
    check(len(sinks)==2,"Expected both captured reducers")
    sink_ids=[]
    for flow,parent in sinks:
        sink_ids.append(len(nodes))
        nodes.append(dict(kind=2,flow=flow,parents=1<<parent,parts=[parent],slot=0,warm=0,limit=0,event=0))
    catalog=stock["catalog"]
    code=b"".join(int(w,16).to_bytes(4,"little") for w in rom.splitlines()[:8192])
    deployed=deployment_hex(code,nodes,catalog)
    check(deployed.splitlines()[:8192]==rom.splitlines()[:8192] and len(deployed.splitlines())==16384,
          "The executable or reserved RV32 memory changed")
    (out/"firmware.hex").write_bytes(deployed)
    lines=events.decode().splitlines()
    for e in tools:
        i=1+e["event"]*29
        lines[i]=" ".join(map(str,[e["cycles"],len(e["tokens"]),*e["tokens"]]))
    (out/"events.txt").write_text("\n".join(lines)+"\n",encoding="ascii",newline="\n")
    try:os.link(original,out/"dram_0.bin")
    except OSError:shutil.copyfile(original,out/"dram_0.bin")
    save(out/"oracle.json",dict(complete=True,nodes=nodes,events=tools,reducers=reducers,reviews=[],catalog=catalog,
         expected_sink_ids=sink_ids,expected_skipped=[],application_names=[x["workload"] for x in study["runs"]["int8"]],
         traces_sha256=digests))
    r.update(application="two measured W6 placement decisions",base_deploy_hex_sha256=dep["deployed_hex_sha256"],
             deployed_hex_sha256=sha(out/"firmware.hex"),executable_region_sha256=hashlib.sha256(code).hexdigest(),
             placement_sha256=sha(a.evidence/"summary.json"),inputs={n:sha(out/n) for n in ("dram_0.bin","firmware.hex","events.txt","oracle.json")})
    check(r["inputs"]["dram_0.bin"]==dep["inputs"]["dram_0.bin"],"Native DDR image differs from the station image")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("base","evidence","model","output"):p.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__).resolve()]);r.update(status="running");save(out/"summary.json",r)
    try:
        deploy(a,out,r);r["status"]="passed";print("W6 descriptor image",r["deployed_hex_sha256"])
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)


if __name__=="__main__":main()
