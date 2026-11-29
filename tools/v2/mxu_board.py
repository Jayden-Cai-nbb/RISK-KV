"""Bind the measured physical MCOLS variants to the station top and package their offline source update."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from common import ROOT,read,save,sha
from mxu_columns import COMPUTE
from mxu_columns_report import verify_forecast,verify_full,verify_area
from rtl_report import add,receipt
from w1_rtl import check

DIR=ROOT/"evidence/v2/mxu-columns"
WIDE=ROOT/"evidence/v2/vu440-wide/delivery.json"
BRANCH="refs/heads/codex/v2-agent"


def bindings(z):
    wide=read(WIDE);f=[json.loads(z.read(k+"/summary.json")) for k in ("cols4","cols8","preflight")]
    a,b,p=f
    verify_forecast(DIR)
    with ZipFile(DIR/"pilot-raw.zip") as old:wrapper=old.read("staged-compute.sv")
    check(a["bound_compute_sha256"]==sha(COMPUTE) and hashlib.sha256(wrapper).hexdigest()==b["bound_compute_sha256"]==
          p["bound_compute_sha256"] and z.read("compute.sv")==wrapper,"Different compute binding from the real eight-column experiment")
    check(a["mxu_columns"]==4 and b["mxu_columns"]==p["mxu_columns"]==8 and a["max_prefill_rows"]==b["max_prefill_rows"]==8 and
          a["verilator"]==b["verilator"] and a["interfaces"]==b["interfaces"] and len(b["interfaces"])==9 and
          sum(v["port_count"] for v in b["interfaces"].values())==484 and a["top"]==b["top"]=="rkv_m1_board_top",
          "Changed board shell, vendor interface or row limit")
    check(a["bound_platform_sha256"]==b["bound_platform_sha256"]==p["bound_platform_sha256"] and p["personality"]=="w1" and
          p["status"]=="offline_preflight_passed" and p["kit_sha256"]==wide["clean_checkout"]["joint_manifest_sha256"],
          "Different station kit or source binding")
    return dict(physical_columns=[4,8],row_limit=8,vendor_interfaces=9,vendor_ports=484,joint_kit_sha256=p["kit_sha256"],
                base_source=wide["source_commit"],original_compute_sha256=a["bound_compute_sha256"],candidate_compute_sha256=b["bound_compute_sha256"])


def collect(a):
    out=a.output
    with ZipFile(out/"board-raw.zip","x") as z:
        for label,folder in (("cols4",a.cols4),("cols8",a.cols8)):
            receipt(z,label,folder)
        receipt(z,"preflight",a.preflight,"offline_preflight_passed")
        add(z,"compute.sv",(a.preflight/"staged"/COMPUTE.name).read_bytes())
    with ZipFile(out/"board-raw.zip") as z:result=bindings(z)
    save(out/"board.json",dict(status="elaborated",scope="production top up to the nine vendor IP interfaces",raw_sha256=sha(out/"board-raw.zip"),result=result))
    return result


def verify(out):
    r=read(out/"board.json");check(r["raw_sha256"]==sha(out/"board-raw.zip"),"Changed board column evidence")
    with ZipFile(out/"board-raw.zip") as z:result=bindings(z)
    check(r["result"]==result,"Changed station binding");return result


def physical_pair(arms,expected):
    (left,lnum),(right,rnum)=arms
    for (row,numeric),cols in zip(arms,(4,8),strict=True):
        check(row["status"]==numeric["status"]=="passed" and row["case"]=="perf" and numeric["case"]=="numeric" and
              row["mxu_columns"]==numeric["mxu_columns"]==cols and row["tile_rows"]==numeric["tile_rows"]==8 and
              row["policy"]==numeric["policy"]=="auto" and row["commands"]==numeric["commands"]==42 and
              row["incarnation"]!=numeric["incarnation"] and len(numeric["checkpoints"])==9 and
              row["pmu"]["write_beats"]==row["pmu"]["retired_writes"]>0,"Incomplete or unsettled eight-row W1")
        check(all(row[k]==numeric[k] for k in ("bit_sha256","ltx_sha256","kit_sha256","firmware_sha256","experiment_id",
              "target_serial","core_hz","work_sha256","bound_compute_sha256","tokens","messages")) and
              row["bound_compute_sha256"]==expected["original_compute_sha256" if cols==4 else "candidate_compute_sha256"],
              "A physical numerical receipt belongs to a different design")
    check(left["bit_sha256"]!=right["bit_sha256"] and left["experiment_id"]!=right["experiment_id"] and
          left["incarnation"]!=right["incarnation"] and lnum["checkpoints"]==rnum["checkpoints"] and
          left["kit_sha256"]==expected["joint_kit_sha256"] and len(left["work_sha256"])==64 and
          all(left[k]==right[k] for k in ("target_serial","core_hz","kit_sha256","firmware_sha256","work_sha256","tokens","messages","write_beat_bytes")),
          "Different physical station, logical work, image, results or write traffic")
    x,y=[r["pmu"]["device_cycles"] for r in (left,right)];clocks=[r["clock_measurement"] for r in (left,right)]
    check(min(x,y)>0 and max(c["lower_hz"] for c in clocks)<=min(c["upper_hz"] for c in clocks),"Physical core clock bounds do not overlap")
    lo,hi=left["device_seconds_bounds"];lo8,hi8=right["device_seconds_bounds"]
    return dict(scope="two independently qualified bitstreams, fixed eight-row plan and equal measured-clock range",
                columns=[4,8],bit_sha256=[r["bit_sha256"] for r in (left,right)],device_cycles=[x,y],
                saved_cycles=x-y,saved_percent=100*(x-y)/x,device_seconds=[r["device_seconds"] for r in (left,right)],
                saved_seconds_bounds=[lo-hi8,hi-lo8],native_read_byte_delta=right["read_bytes"]-left["read_bytes"],
                native_write_beat_bytes=left["write_beat_bytes"],numerical_checkpoints=len(lnum["checkpoints"]))


def compare_station(a):
    arms=[];builds=[];expected=verify(DIR)
    for columns,folder,build in ((4,a.cols4,a.build4),(8,a.cols8,a.build8)):
        matrix=read(folder/"summary.json");built=read(build/"summary.json");cfg=read(build/"release/station.json")
        perf=read(folder/"perf-8/result/summary.json");numeric=read(folder/"numeric-8/result/summary.json")
        cancel=read(folder/"cancel-8/result/summary.json")
        check(matrix["status"]=="passed" and matrix["study"]=="prefill" and matrix["kit_sha256"]==perf["kit_sha256"] and
              len(set(matrix["incarnations"]))==5 and all(r["incarnation"] in matrix["incarnations"] for r in (perf,numeric,cancel)) and
              cancel["status"]=="passed" and cancel["cancel_count"]==1 and cancel["cancel_outstanding_writes"]>0,
              "Incomplete independent physical station matrix")
        check(built["status"]=="paired_bit_ltx_pending_station_review" and built["mxu_columns"]==cfg["mxu_columns"]==columns and
              built["kit_sha256"]==expected["joint_kit_sha256"] and all(perf[k]==cfg[k] for k in
              ("experiment_id","bit_sha256","ltx_sha256","firmware_sha256","bound_compute_sha256")) and
              cancel["bit_sha256"]==perf["bit_sha256"],"Different placed design or late-retirement qualification")
        for kind in ("bit","ltx"):
            check(sha(build/"release"/Path(cfg[kind]).name)==cfg[kind+"_sha256"],"Wrong physical release artifact")
        builds.append(built);arms.append((perf,numeric))
    check(all(builds[0][k]==builds[1][k] for k in ("rtl_sources","bound_platform_sha256","payload","kit_sha256","personality")),
          "Changed source platform or joint payload besides the staged column binding")
    result=physical_pair(arms,expected);a.output.mkdir(parents=True,exist_ok=False);save(a.output/"summary.json",result);return result


def package(out):
    binding=verify(DIR);verify_full(DIR);verify_area(DIR)
    wide=read(WIDE);git=["git","-C",str(ROOT)];revision=subprocess.check_output([*git,"rev-parse",BRANCH],text=True).strip()
    check(subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()==revision,"Use the published integration branch")
    for f in (Path(__file__).resolve(),DIR/"board.json",DIR/"summary.json",DIR/"area.json",ROOT/"platform/v2/station-mxu-columns.md.in",
              ROOT/"tools/v2/board_station.py",ROOT/"tools/m1/board_build.py",ROOT/"tools/v2/mxu_columns.py"):
        check(subprocess.check_output([*git,"show",revision+":"+f.relative_to(ROOT).as_posix()])==f.read_bytes(),"Uncommitted package input "+f.name)
    subprocess.run([*git,"merge-base","--is-ancestor",wide["source_commit"],revision],check=True)
    out.mkdir(parents=True,exist_ok=False);archive=out/"risk-agent-v2-vu440-mxu8.zip"
    with TemporaryDirectory(dir=out) as scratch:
        path=Path(scratch)/"source.bundle"
        subprocess.run([*git,"-c","pack.threads=1","bundle","create",str(path),BRANCH,"^"+wide["source_commit"]],check=True)
        subprocess.run([*git,"bundle","verify",str(path)],check=True,stdout=subprocess.DEVNULL)
        check(subprocess.check_output([*git,"bundle","list-heads",str(path)],text=True).split()==[revision,BRANCH],"Wrong Git ref")
        spec=dict(source_commit=revision,wide_commit=wide["source_commit"],wide_zip_sha256=wide["sha256"],base_zip_sha256=wide["base_archive_sha256"],
                  joint_manifest_sha256=binding["joint_kit_sha256"],w1_summary_sha256=sha(DIR/"summary.json"),board_sha256=sha(DIR/"board.json"))
        members={"source.bundle":path.read_bytes(),"START.md":(ROOT/"platform/v2/station-mxu-columns.md.in").read_bytes(),
                 "manifest.json":(json.dumps(spec,sort_keys=True,indent=2)+"\n").encode()}
        with ZipFile(archive,"x") as z:
            for n,value in sorted(members.items()):add(z,n,value)
            add(z,"SHA256SUMS","".join(hashlib.sha256(v).hexdigest()+"  "+n+"\n" for n,v in sorted(members.items())).encode())
        with ZipFile(archive) as z:check(all(z.read(n)==v for n,v in members.items()),"Damaged source supplement")
    result=dict(status="verified",archive=archive.name,sha256=sha(archive),bytes=archive.stat().st_size,**spec)
    save(out/"receipt.json",result);return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest="action",required=True);c=subs.add_parser("collect")
    for k in ("cols4","cols8","preflight"):c.add_argument("--"+k,type=Path,required=True)
    pair=subs.add_parser("compare-station")
    for k in ("cols4","cols8","build4","build8"):pair.add_argument("--"+k,type=Path,required=True)
    for sub in (c,pair,subs.add_parser("verify"),subs.add_parser("package")):sub.add_argument("--output",type=Path,required=True)
    a=p.parse_args();print({"collect":lambda:collect(a),"verify":lambda:verify(a.output),"package":lambda:package(a.output.resolve()),
                           "compare-station":lambda:compare_station(a)}[a.action]())
