"""Qualify the cold DAG firmware's four-token data binding on the physical NPU RTL."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess

from common import ROOT,manifest,read,save,sha
from dag_rtl import TOP,sources
from w1_rtl import check


def gold(a,out,r):
    from agent_batch_trial import Config,MODEL,PROFILE,fresh,image_file,model_image,np,qwen3,static_program
    source=a.input.resolve();deploy=read(source/"summary.json");oracle=read(source/"oracle.json");layout=read(a.isa/"layout.json")
    check(deploy["status"]=="passed" and oracle["complete"] and sha(source/"dram_0.bin")==deploy["inputs"]["dram_0.bin"],
          "Expected fully cold native image")
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),4);m=fresh(cfg,im)
    image_file(source/"dram_0.bin",m,(source/"dram_0.bin").stat().st_size,load=True)
    expected={}
    for i,n in enumerate(oracle["nodes"]):
        if i>=9 or n["kind"]!=1 or i==4:continue
        s=n["slot"];prompt=[t for p in n["parts"] for t in (oracle["events"][oracle["nodes"][p]["event"]]["tokens"] if isinstance(p,int) else p)]
        for pos in (0,4):
            ids=prompt[pos:pos+4];m.backend.run([static_program(im,[(s,pos+j) for j in range(4)],ids)])
            blob=b"".join(m.backend.read(0,at,size).tobytes() for at,size in layout["slots"][s])
            expected[f"{s}/{pos}"]=dict(inputs=ids,sha256=hashlib.sha256(blob).hexdigest())
    check(len(expected)==8,"Incomplete independent cold probe");save(out/"expected.json",expected)
    r.update(expected_sha256=sha(out/"expected.json"),deploy_sha256=sha(source/"summary.json"))


def run(a,out,r):
    dep=a.input.resolve();build=a.build.resolve();ref=a.gold.resolve();d=read(dep/"summary.json");b=read(build/"summary.json");g=read(ref/"summary.json")
    exe=build/"obj"/("V"+TOP);check(d["status"]==b["status"]==g["status"]=="passed" and
        sha(exe)==b["executable_sha256"] and g["deploy_sha256"]==sha(dep/"summary.json") and
        b["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()} and
        g["expected_sha256"]==sha(ref/"expected.json"),"Stale cold-prefix experiment")
    for n in ("dram_0.bin","firmware.hex","events.txt"):
        check(sha(dep/n)==d["inputs"][n],"Changed "+n)
        try:os.link(dep/n,out/n)
        except OSError:shutil.copyfile(dep/n,out/n)
    cmd=[str(exe),"+dir="+str(out),"+firmware="+str(out/"firmware.hex"),"+boot","+row_limit=4","+dag_case=2",
         "+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
    expected=read(ref/"expected.json");pos=[0]*4;observed=[];passed=False
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        with (out/"simulation.log").open("w") as log:
            for line in proc.stdout:
                log.write(line)
                if line.startswith("DAG_COLD_CHECK"):
                    w=line.split();tag,mask,binding=map(int,w[1:4]);s=mask.bit_length()-1
                    check(mask==1<<s and binding==12 and tag==len(observed)+1,"Not a four-token CPU bind")
                    tokens=[int(struct.unpack("<f",int(v,16).to_bytes(4,"little"))[0]) for v in w[4:]]
                    oracle=expected[f"{s}/{pos[s]}"];slot=out/f"slot-{s}.bin"
                    check(tokens==oracle["inputs"] and sha(slot)==oracle["sha256"],"Cold CPU parameter or complete KV differs")
                    observed.append(dict(tag=tag,slot=s,position=pos[s],tokens=tokens,slot_sha256=oracle["sha256"]));pos[s]+=4
                    slot.unlink();(out/f"logits-{s}.bin").unlink()
                    proc.stdin.write("+");proc.stdin.flush();print(observed[-1],flush=True)
                elif line.startswith("DAG_COLD_PREFIX_PASS"):passed=line.split()[-1]=="2"
        check(proc.wait()==0 and passed and len(observed)==2,"Cold native prefix incomplete")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    r.update(observed=observed,deploy_sha256=sha(dep/"summary.json"),gold_sha256=sha(ref/"summary.json"),build_sha256=sha(build/"summary.json"))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("gold");v=s.add_parser("run")
    for sub,keys in ((c,("isa","input","output")),(v,("input","build","gold","output"))):
        for k in keys:sub.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__)]);r.update(action=a.action,status="running")
    try:save(out/"summary.json",r);{"gold":gold,"run":run}[a.action](a,out,r);r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
