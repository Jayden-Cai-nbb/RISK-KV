"""Check full board-service W1 schedules and PMUs at the native boundary, and the shipped cold reboot."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from board_kit import reference
from common import read,save,sha
from rtl_report import add
from w1_rtl import check


def audit(z):
    _,_,spec,prior=reference();results={}
    for name,source in (("workflow","normal"),("cancel","cancel"),("reset",None)):
        r=json.loads(z.read(name+"/summary.json"));b=json.loads(z.read(name+"/build.json"))
        check(r["status"]==b["status"]=="passed" and r["executable_sha256"]==b["executable_sha256"] and
              r["native_image_sha256"]==prior["packed_image_sha256"] and r["deployed_hex_sha256"]==prior["deployed_hex_sha256"],
              "Different model, ROM or hardware receipt")
        lines=z.read(name+"/events.log").decode().splitlines();commands=[list(map(int,l.split()[1:])) for l in lines if l.startswith("BOARD_CMD ")]
        check(lines[-1]==r["result"] and all(u[-1]<v[-1] for u,v in zip(commands,commands[1:])),"Wrong board receipt order")
        if source is None:
            check(lines[-1].split()==["BOARD_RECOVERY_PASS","2","2","1","4"] and
                  [c[:4] for c in commands]==[[1,0,0,1],[2,1,0,1],[3,3,0,1],[4,0,0,2]],"Wrong restarted owner")
            results[name]=dict(reopened_epoch=2,reopened_generation=2,cancelled_outstanding_writes=1);continue
        plan=spec["schedules"][source]
        for c,p in zip(commands,plan,strict=True):
            check(c[:4]==[p["tag"],("open","compute","restore","scrub").index(p["op"]),p["slot"],p["gen"]],
                  "CPU dispatched an unexpected owner or program class")
        marker,*values=r["result"].split();n,device,tools,reads,writes,retired=map(int,values)
        check(marker=="BOARD_WORKFLOW_PASS" and n==len(plan) and tools>device>commands[-1][-1]-commands[0][-1] and
              writes==retired>0 and reads>0,"Incomplete W1 or outstanding native writes")
        results[name]=dict(commands=n,device_cycles=device,with_tools_cycles=tools,native_read_bytes=64*reads,
             native_write_beat_bytes=64*writes,retired_writes=retired,firmware_checked_tokens=spec["tokens"])
    return results


def verify(out):
    d=read(out/"service.json");check(sha(out/"service-raw.zip")==d["raw_sha256"],"Changed board service evidence")
    with ZipFile(out/"service-raw.zip") as z:check(audit(z)==d["runs"],"Wrong board-service evidence")
    return d["runs"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("workflow","cancel","reset","workflow-build","cancel-build","reset-build","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve()
        raw=out/"service-raw.zip";pending=out/"service-raw.pending.zip"
        check(not raw.exists() and not (out/"service.json").exists(),"Preserve the published service measurements")
        with ZipFile(pending,"x") as z:
            for n in ("workflow","cancel","reset"):
                run=getattr(a,n);built=getattr(a,n+"_build");r=read(run/"summary.json");b=read(built/"summary.json")
                check(r["status"]==b["status"]=="passed" and sha(built/"obj/Vtb_v2_board_service")==b["executable_sha256"],
                      "Unverified run "+n)
                for name,folder,data in (("summary",run,r),("build",built,b)):
                    row={k:v for k,v in data.items() if k not in ("command","compile_command","options")}
                    row["original_summary_sha256"]=sha(folder/"summary.json");add(z,n+"/"+name+".json",json.dumps(row,sort_keys=True).encode())
                msg="\n".join(l for l in (run/"simulation.log").read_text().splitlines() if l.startswith("BOARD_"))
                add(z,n+"/events.log",msg.encode())
        with ZipFile(pending) as z:res=audit(z)
        pending.replace(raw)
        save(out/"service.json",dict(status="passed",scope="production board service on native simulator; cancel uses readback pauses",
             runs=res,raw_sha256=sha(out/"service-raw.zip")));print(res)
    else:print(verify(a.evidence))
