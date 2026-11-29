"""Run the production four-slot board service with the actual RV32, NPU and cold DAG payload."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
from common import ROOT,manifest,read,save,sha
from dag_board_kit import reference
from dag_native import run_full
from dag_rtl import sources as dag_sources
from n0_rtl import compile_sim
from w1_rtl import check

TOP="tb_v2_dag_board"


def sources():
    base=[f for f in dag_sources() if f.name!="tb_dag_batch.sv"]
    return list(dict.fromkeys(base+[ROOT/f for f in (ROOT/"platform/v2/dag-board.f").read_text().splitlines()]+[ROOT/f"tb/v2/{TOP}.sv"]))


def run(a,out,r):
    dep=a.input.resolve();build=a.build.resolve();d=read(dep/"summary.json");b=read(build/"summary.json");exe=build/"obj"/("V"+TOP)
    check(b["status"]==d["status"]=="passed" and b["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()} and
          sha(exe)==b["executable_sha256"] and all(sha(dep/n)==h for n,h in d["inputs"].items()),"Wrong DAG board build or payload")
    orig,oracle,events,rom,gold,_,_=reference()
    check(d["inputs"]["dram_0.bin"]==orig["inputs"]["dram_0.bin"] and (dep/"events.txt").read_bytes()==events,"Different native board image")
    for n in ("dram_0.bin","firmware.hex","events.txt"):
        try:os.link(dep/n,out/n)
        except OSError:shutil.copyfile(dep/n,out/n)
    if a.case!="retry":check((dep/"firmware.hex").read_bytes()==rom and read(dep/"oracle.json")==oracle,"Different cold DAG firmware")
    r.update(case=a.case,inspect=a.inspect,build_sha256=sha(build/"summary.json"),input_sha256=sha(dep/"summary.json"),
             deployed_hex_sha256=sha(dep/"firmware.hex"),native_image_sha256=d["inputs"]["dram_0.bin"])
    if a.case=="graph":
        return run_full(a,out,r,exe,oracle,extra_options=("+board_case=0","+inspect="+str(int(a.inspect))),
                        scope="full four-context DAG, production board service and CPU/NPU, native boundary")
    if a.case=="reset":
        check(a.prefix_gold is not None,"Supply the independently calculated cold prefix")
        g=read(a.prefix_gold/"summary.json")
        check(g["status"]=="passed" and sha(a.prefix_gold/"expected.json")==g["expected_sha256"],"Wrong initial cold reference")
        expected=read(a.prefix_gold/"expected.json")["1/0"]["sha256"]
    else:expected=read(dep/"expected.json")
    options=[str(exe),"+dir="+str(out),"+firmware="+str(out/"firmware.hex"),"+boot","+row_limit="+str(a.rows),
        "+board_case="+("1" if a.case=="reset" else "2"),"+inspect="+str(int(a.inspect)),
        "+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
    r["simulation_command"]=options;save(out/"summary.json",r);checked=[];result=None
    proc=subprocess.Popen(options,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        with (out/"simulation.log").open("w") as log:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith("BOARD4_"):continue
                log.flush();kind,*x=line.split();fields=list(map(int,x))
                if kind in ("BOARD4_RESET_CHECK","BOARD4_RETRY_CHECK"):
                    s=1 if a.case=="reset" else 0;slot=out/f"slot-{s}.bin";lg=out/f"logits-{s}.bin"
                    wanted=expected if s else expected[{2:"zero",3:"four",4:"five"}[fields[0]]]
                    check(sha(slot)==wanted,"Recovery did not reproduce a clean full slot")
                    if not s and fields[0]==4:check(sha(lg)==expected["logits"],"New generation changed full logits")
                    checked.append(dict(identity=fields,slot_sha256=wanted));r["checked"]=checked;save(out/"summary.json",r);slot.unlink();lg.unlink()
                    proc.stdin.write("+");proc.stdin.flush()
                elif kind==("BOARD4_RESET_PASS" if a.case=="reset" else "BOARD4_RETRY_PASS"):result=fields
                print(line.strip(),flush=True)
        check(proc.wait()==0 and result is not None,"Missing board verdict")
        if a.case=="reset":check(result[:4]==[2,2,3,127] and len(checked)==1 and checked[0]["identity"]==[3,1,2],"Bad board rearm")
        else:check(result[0:2]==[4,2] and result[2]>0 and result[3]==127 and [x["identity"] for x in checked]==[[2,1],[3,2],[4,2]],"Bad board retry")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    r.update(checked=checked,result=result,log_sha256=sha(out/"simulation.log"))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    b=s.add_parser("build");b.add_argument("--jobs",type=int,default=4);b.add_argument("--threads",type=int,default=1)
    e=s.add_parser("events");e.add_argument("--jobs",type=int,default=2);e.add_argument("--threads",type=int,default=1)
    v=s.add_parser("run");v.add_argument("--case",choices=("graph","retry","reset"),required=True)
    v.add_argument("--rows",choices=(1,4),type=int,default=4);v.add_argument("--inspect",action="store_true");v.add_argument("--prefix-gold",type=Path)
    v.add_argument("--save-readback",action="store_true",help="Keep compressed, hash-addressed actual full slots/logits for the physical host driver replay")
    for n in ("build","input"):v.add_argument("--"+n,type=Path,required=True)
    for sub in (b,v,e):sub.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__)]);r.update(status="running",scope="synthesizable four-context DAG board service at native memory boundary")
    try:
        save(out/"summary.json",r)
        if a.action=="build":compile_sim(a,out,r,TOP,sources(),["-CFLAGS","-O3 -march=native"])
        elif a.action=="events":
            top="tb_dag_events";exe=compile_sim(a,out,r,top,[ROOT/"rtl/v2/rkv_dag_events.sv",ROOT/f"tb/v2/{top}.sv"])
            with (out/"events.log").open("w") as log:subprocess.run([str(exe)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=30)
            check("DAG_EVENTS_PASS 128 2 7" in (out/"events.log").read_text().splitlines(),"Incomplete event mailbox")
        else:run(a,out,r)
        r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
