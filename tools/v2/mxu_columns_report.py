"""Audit an eight-column MXU against the executed four-column eight-row W1 programs."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace
from zipfile import ZipFile

from common import ROOT,read,save,sha
from mxu_columns import COMPUTE
from rtl_report import add,receipt,write_csv
from w1_prefill import differences,events,reference_logits,summarize
from w1_report import collect_run,log_events,workflow_timeline
from w1_rtl import NPU_FIELDS,check
from w1_tile_report import NATIVE,matrix_issues,stage_traffic

FULL=ROOT/"evidence/v2/w1-prefill-wide"
PILOT=ROOT/"evidence/v2/prefill-tile"


def hardware(original,new,staged):
    key=COMPUTE.relative_to(ROOT).as_posix();after=dict(new["rtl_sources"]);before=dict(original["rtl_sources"])
    known=before.pop(key);actual=after.pop("staged/"+COMPUTE.name)
    original_source=COMPUTE.read_bytes()
    check(sha(COMPUTE)==known and hashlib.sha256(staged).hexdigest()==actual and
          original_source.replace(b".MCOLS(CFG_MCOLS),",b".MCOLS(8),")==staged and before==after and
          original["verilator"]==new["verilator"] and original["cxx"]==new["cxx"] and new["mxu_columns"]==8,
          "Changed hardware outside the physical column binding")


def shapes(code,cols):
    macs=adv=0
    for _,repeat,n,k,m in matrix_issues(code):
        macs+=repeat*n*k*128*m;adv+=repeat*n*k*((m+cols-1)//cols)
    return macs,adv


def full_shape():
    counts={4:0,8:0};macs=n8=0
    with ZipFile(FULL/"raw.zip") as z,ZipFile(NATIVE) as old:
        info=json.loads(z.read("runs/tile8/summary.json"))
        for c in info["commands"]:
            if c["op"]!="compute":continue
            h=c["program"];path="wide/"+h+".bin"
            body=z.read(path) if path in z.namelist() else old.read("fixture/programs/"+h+".bin")
            check(hashlib.sha256(body).hexdigest()==h,"Changed W1 kernel")
            w,a=shapes(body,4);v,b=shapes(body,8)
            check(w==v and a==info["npu_profiles"][str(c["tag"])]["mxu_advances"],"Wrong baseline compute work")
            counts[4]+=a;counts[8]+=b;macs+=w;n8+=int(c["count"]==8)
    return macs,counts,n8


def forecast(z):
    with ZipFile(PILOT/"raw.zip") as prior:
        a=json.loads(prior.read("tile8/summary.json"));orig=json.loads(prior.read("build/summary.json"))
    b=json.loads(z.read("candidate/summary.json"));hw=json.loads(z.read("build/summary.json"))
    hardware(orig,hw,z.read("staged-compute.sv"))
    check(a["status"]==b["status"]=="passed" and all(a[k]==b[k] for k in ("fixture_sha256","golden_sha256","seed","stall_percent",
        "minimum_read_latency","write_notice_lag")),"Unmatched eight-token pilot")
    observations=[]
    for x,y in zip(a["events"],b["events"],strict=True):
        check(all(x.get(k)==y.get(k) for k in ("tag","slot","phase","position","program_sha256","instructions","kv_sha256","logits_sha256","output_id")),
              "Physical column change altered numerical work or results")
        observations.append(dict(c4_cycles=x["completion_cycle"]-x["accepted_cycle"],c8_cycles=y["completion_cycle"]-y["accepted_cycle"],
            c4_read_bytes=64*x["retired_read_beats"],c8_read_bytes=64*y["retired_read_beats"],
            c4_write_bytes=64*x["retired_write_beats"],c8_write_bytes=64*y["retired_write_beats"]))
    h=[int(x) for x in z.read("elaborated-columns.txt").decode().split()]
    check(h==list(range(8)) and len(observations)==2 and a["events"][1]["output_id"]==902,"Missing elaborated columns or common downstream witness")
    r=read(FULL/"summary.json");macs,adv,n8=full_shape();cycle=r["runs"]["tile8"]["jct"]["device_cycles"]
    saving=observations[0]["c4_cycles"]-observations[0]["c8_cycles"]
    check(macs==r["runs"]["tile8"]["issued_int8_macs"] and n8==30,"Wrong end-to-end baseline")
    return dict(scope="same-W1 prospective extrapolation from one eight-token pilot and issued native shapes",pilot=observations,
        baseline_jct=cycle,issued_int8_macs=macs,baseline_advances=adv[4],candidate_advances=adv[8],wide_tiles=n8,
        expected_jct_equal_pilot_saving=cycle-n8*saving,expected_jct_fixed_other_cycles=cycle-(adv[4]-adv[8]),
        pilot_fixture_sha256=a["fixture_sha256"],full_reference_sha256=sha(FULL/"summary.json"))


def freeze(a,out):
    out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"pilot-raw.zip","x") as z:
        build=receipt(z,"build",a.build);run=receipt(z,"candidate",a.run)
        check(run["build_sha256"]==sha(a.build/"summary.json") and sha(a.build/"obj/Vtb_n0_rtl")==build["executable_sha256"] and
              sha(a.run/"simulation.log")==run["log_sha256"],"Unverified pilot")
        add(z,"staged-compute.sv",(a.build/"staged"/COMPUTE.name).read_bytes())
        header=(a.build/"obj/Vtb_n0_rtl___024root.h").read_text()
        columns=sorted(set(map(int,re.findall(r"u_mxu__DOT__g_col_end__BRA__(\d+)__KET__",header))))
        add(z,"elaborated-columns.txt"," ".join(map(str,columns)).encode())
        add(z,"candidate/events.log","\n".join(l for l in (a.run/"simulation.log").read_text().splitlines() if l.startswith("N0_CHECK ")).encode())
    with ZipFile(out/"pilot-raw.zip") as z:result=forecast(z)
    save(out/"forecast.json",dict(status="frozen",raw_sha256=sha(out/"pilot-raw.zip"),result=result));return result


def verify_forecast(out):
    r=read(out/"forecast.json");check(sha(out/"pilot-raw.zip")==r["raw_sha256"],"Different column pilot")
    with ZipFile(out/"pilot-raw.zip") as z:result=forecast(z)
    check(result==r["result"],"Changed column forecast");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    f=s.add_parser("freeze")
    for n in ("build","run","output"):f.add_argument("--"+n,type=Path,required=True)
    s.add_parser("verify-forecast").add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve()
    print(freeze(a,out) if a.action=="freeze" else verify_forecast(out))
