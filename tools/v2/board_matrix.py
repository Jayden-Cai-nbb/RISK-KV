"""Plan or execute the same-bit W1 station matrix, with an independent cold image per measurement."""
import argparse
from pathlib import Path
import subprocess
import sys

from board_accept import compare
from board_kit import verify
from common import ROOT,read,save,sha
from w1_rtl import check

CASES=(("numeric","auto"),("cancel","auto"),("perf","flat"),("perf","auto"))


def plan(base,out):
    rows=[]
    for i,(case,policy) in enumerate(CASES):
        name=case+"-"+policy;work=out/name;profile=dict(base)
        profile["session_output"]=str(work/"session")
        if i:
            profile.update(state_path=str(work/"state.json"),cold_start_receipt=str(work/"incarnation.json"))
        rows.append(dict(name=name,case=case,policy=policy,work=work,profile=profile))
    return rows


def execute(a,out,base,info):
    sys.path.insert(0,str(ROOT/"tools/m1"))
    from board_binding import station_arguments
    from board_suite import qualified_input
    station_arguments(base);qualified_input(a.qualification,base)
    check(base.get("design")=="rkv-v2-board" and base["firmware_sha256"]==read(a.kit/"manifest.json")["files"]["firmware.hex"],
          "Matrix requires the reviewed V2 ROM")
    entry=read(base["cold_start_receipt"]);old=read(base["state_path"])
    check(entry["incarnation"]==old["incarnation"] and old["image"]["status"]=="UNKNOWN" and old["status"]=="NEW",
          "The first run needs a fresh qualified board incarnation")
    check(entry["bit_sha256"]==base["bit_sha256"] and entry["ltx_sha256"]==base["ltx_sha256"],"Cold receipt has different hardware")
    def invoke(work,label,program,*args):
        cmd=[sys.executable,"-B","-X","utf8",str(ROOT/program),*map(str,args)]
        with (work/(label+".log")).open("w") as log:
            result=subprocess.run(cmd,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        info["stages"].append(dict(case=work.name,stage=label,returncode=result.returncode,command=cmd));save(out/"summary.json",info)
        check(result.returncode==0,"Station first failure at "+work.name+"/"+label)
    sequence(a,out,base,info,invoke)


def sequence(a,out,base,info,invoke):
    previous=None
    for row in plan(base,out):
        work=row["work"];work.mkdir();cfg=row["profile"];file=work/"station.json";save(file,cfg)
        if previous is not None:
            journal=Path(previous["state_path"])
            invoke(work,"cold","tools/m1/board_cold_start.py","--platform",file,"--qualification",a.qualification.resolve(),
                "--previous-state",journal,"--previous-state-sha256",sha(journal),"--previous-ltx",previous["ltx"],
                "--reason","Independent W1 "+row["name"],"--output",work/"cold")
        invoke(work,"accept","tools/v2/board_accept.py","run","--platform",file,"--kit",a.kit.resolve(),"--case",row["case"],
                   "--policy",row["policy"],"--clock-window",a.clock_window,"--timeout",a.timeout,"--output",work/"result")
        observed=read(work/"result/summary.json")
        check(observed["status"]=="passed" and observed["incarnation"] not in info["incarnations"],"Reused physical incarnation")
        info["incarnations"].append(observed["incarnation"]);previous=cfg
    pair=compare(out/"perf-flat/result",out/"perf-auto/result");save(out/"paired.json",pair)
    info.update(status="passed",pair=pair)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("action",choices=("plan","run"))
    for n in ("kit","platform","output"):p.add_argument("--"+n,type=Path,required=True)
    p.add_argument("--qualification",type=Path,help="Final-bit DDR qualification summary, required when running")
    p.add_argument("--clock-window",type=float,default=2.0);p.add_argument("--timeout",type=float,default=7200)
    a=p.parse_args()
    if a.action=="run" and not a.qualification:p.error("Run requires the actual station DDR qualification")
    check(a.clock_window>0 and a.timeout>0,"Timing windows must be positive")
    sys.path.insert(0,str(ROOT/"tools/m1"))
    from board_binding import load_profile
    base=load_profile(a.platform);check(base.get("design")=="rkv-v2-board","Wrong station profile")
    verify(a.kit);out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    info=dict(status="planned",kit_sha256=sha(a.kit/"manifest.json"),cases=[dict(case=c,policy=k) for c,k in CASES],
              stages=[],incarnations=[],hardware_actions=[])
    save(out/"summary.json",info)
    if a.action=="plan":print(info["cases"]);return
    info.update(status="running",hardware_actions=["issue host AXI transactions","reconfigure the bound VU440 between cases"])
    try:execute(a,out,base,info)
    except BaseException as exc:info.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",info)


if __name__=="__main__":main()
