"""Targeted real-NPU retry: withhold the last physical write retirement of a complete scrub."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

from common import ROOT,manifest,read,save,sha
from dag_rtl import TOP,bind_rom,sources
from w1_rtl import check


def link(src,dst):
    try:os.link(src,dst)
    except OSError:shutil.copyfile(src,dst)


def prepare(a,out,r):
    from agent_batch_trial import Config,MODEL,PROFILE,corpus,fresh,image_file,model_image,np,qwen3,static_program
    base=a.input.resolve();d=read(base/"summary.json");config=read(base/"oracle.json")
    check(d["status"]=="passed" and config["complete"] and all(sha(base/n)==h for n,h in d["inputs"].items()),"Wrong full DAG image")
    layout=read(a.isa/"layout.json");tokens=corpus()[0]["tokens"][:5]
    nodes=[dict(kind=1,flow=0,parents=0,parts=[tokens],slot=0,warm=0,limit=1,event=0),
           dict(kind=2,flow=0,parents=1,parts=[0],slot=0,warm=0,limit=0,event=0)]
    bind_rom(a,out,r,nodes,config["catalog"])
    for name in ("dram_0.bin","events.txt"):link(base/name,out/name)
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),4);m=fresh(cfg,im)
    image_file(base/"dram_0.bin",m,(base/"dram_0.bin").stat().st_size,load=True)
    def slot():return b"".join(m.backend.read(0,at,n).tobytes() for at,n in layout["slots"][0])
    initial=slot();check(not any(initial),"Probe starts with an owned prefix")
    zero=hashlib.sha256(initial).hexdigest()
    m.backend.run([static_program(im,[(0,i) for i in range(4)],tokens[:4])])
    four=hashlib.sha256(slot()).hexdigest()
    m.backend.run([static_program(im,[(0,4)],tokens[4:],True)])
    logits=m.backend.read(0,im.io["logits"],im.spec.vocab*4);token=int(np.argmax(logits.view("<f4")))
    (out/"logits.f32le").write_bytes(logits.tobytes());save(out/"expected.json",dict(zero=zero,four=four,
         five=hashlib.sha256(slot()).hexdigest(),logits=sha(out/"logits.f32le"),token=token,input=tokens))
    r.update(base_deploy_sha256=sha(base/"summary.json"),inputs={n:sha(out/n) for n in
             ("dram_0.bin","firmware.hex","events.txt","expected.json","logits.f32le")})


def run(a,out,r):
    dep=a.input.resolve();build=a.build.resolve();b=read(build/"summary.json");d=read(dep/"summary.json")
    check(b["status"]==d["status"]=="passed" and b["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()}
          and all(sha(dep/n)==h for n,h in d["inputs"].items()),"Stale retry input")
    exe=build/"obj"/("V"+TOP);check(sha(exe)==b["executable_sha256"],"Wrong native simulator")
    for n in ("dram_0.bin","events.txt","firmware.hex"):link(dep/n,out/n)
    gold=read(dep/"expected.json");receipts=[];owners=[];checks=[];tokens=[];release=[];cancel=[];pmu=None
    cmd=[str(exe),"+dir="+str(out),"+firmware="+str(out/"firmware.hex"),"+boot","+row_limit=1","+dag_case=3",
         "+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        with (out/"simulation.log").open("w") as log:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith("DAG_"):continue
                log.flush();event,*parts=line.split();vals=list(map(int,parts))
                if event=="DAG_CQ":receipts.append(vals)
                elif event=="DAG_RETRY_OWNER":owners.append(vals);print("owner",vals,flush=True)
                elif event=="DAG_CANCEL_EVENT":cancel.append(vals[0])
                elif event=="DAG_RETRY_RELEASE":release.append(vals)
                elif event=="DAG_MESSAGE":tokens.append(vals[-1])
                elif event=="DAG_RETRY_CHECK":
                    tag,gen=vals;slot=out/"slot-0.bin";lg=out/"logits-0.bin"
                    check(tag in (2,3,4) and sha(slot)==gold[{2:"zero",3:"four",4:"five"}[tag]],"Stale KV after cancel/scrub/retry")
                    if tag==4:check(sha(lg)==gold["logits"],"Recovered logits differ from clean execution")
                    slot.unlink();lg.unlink();checks.append([tag,gen]);proc.stdin.write("+");proc.stdin.flush()
                elif event=="DAG_PASS":pmu=vals
        check(proc.wait()==0 and pmu and checks==[[2,1],[3,2],[4,2]] and [c[2] for c in receipts]==[3,0,0,0] and
              [o[1] for o in owners]==[1,1,2,2] and len(cancel)==len(release)==1 and release[0][0]>cancel[0] and
              release[0][1]==127 and tokens==([] if gold["token"] in (151643,151645) else [gold["token"]]),"Incomplete native retry")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    r.update(owners=owners,receipts=receipts,checks=checks,release=release,cancel=cancel,token_ids=tokens,pmu=pmu,
             input_sha256=sha(dep/"summary.json"),build_sha256=sha(build/"summary.json"));print(checks,tokens)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    b=s.add_parser("prepare");v=s.add_parser("run")
    for sub,keys in ((b,("isa","input","toolchain","output")),(v,("input","build","output"))):
        for k in keys:sub.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);r=manifest([Path(__file__)])
    r.update(status="running",action=a.action)
    try:save(out/"summary.json",r);{"prepare":prepare,"run":run}[a.action](a,out,r);r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
