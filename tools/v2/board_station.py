"""Prepare the V2 FPGA handoff, or build the reviewed bit/ltx inputs on a Vivado 2022.2 station."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

from board_kit import verify
from board_sources import PORT, service_filelist,stage_platform
from common import ROOT, read, save, sha
from mxu_columns import COMPUTE,select as select_columns
from w1_rtl import check


def stage(report,out,name,script,*options):
    command=[sys.executable,"-B","-X","utf8",str(ROOT/script),*map(str,options)]
    report["stages"].append(dict(name=name,command=command,returncode=None));save(out/"summary.json",report)
    with (out/(name+".log")).open("w") as log:
        proc=subprocess.run(command,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
    report["stages"][-1]["returncode"]=proc.returncode
    check(proc.returncode==0,"Station stage failed: "+name)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("action",choices=("preflight","build"))
    p.add_argument("--kit",type=Path,required=True);p.add_argument("--vivado",type=Path,required=True)
    p.add_argument("--mxu-columns",type=int,choices=(4,8),default=4,help="Physical MXU columns in the produced bitstream")
    p.add_argument("--check-cdc",action="store_true",help="Run the three-phase native/Xilinx CDC regression on the station-generated IP")
    p.add_argument("--output",type=Path,required=True);a=p.parse_args()
    kit=a.kit.resolve();viv=a.vivado.resolve();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report=dict(status="running",mode=a.action,hardware_actions=[],stages=[],kit_sha256=sha(kit/"manifest.json"))
    save(out/"summary.json",report)
    try:
        report["payload"]=verify(kit)
        meta=read(kit/"manifest.json");kind="dag4" if meta["schema"]=="rkv-v2-dag-board-kit-1" else "w1"
        report["personality"]=kind
        files=[p for n in ("platform/m1/platform.f",service_filelist(kind)) for p in (ROOT/n).read_text().splitlines()]
        check(all((ROOT/f).is_file() and not f.startswith("tb/") for f in files),"Invalid production source list")
        report["rtl_sources"]={f:sha(ROOT/f) for f in files}
        report["rtl_sources"][PORT]=sha(ROOT/PORT)
        compute,=select_columns([COMPUTE],out,a.mxu_columns,create=True)
        report.update(mxu_columns=a.mxu_columns,bound_compute_sha256=sha(compute))
        stage_platform(out/"rkv_m1_platform.v",meta.get("max_prefill_rows",4),kind)
        report["bound_platform_sha256"]=sha(out/"rkv_m1_platform.v")
        stage(report,out,"pins","tools/m1/prodigy_pin_plan.py","--pins",ROOT/"platform/m1/prodigy/j11-pins.json",
              "--output",out/"pins")
        options=["--execute"] if a.action=="build" else []
        stage(report,out,"ip","tools/release/prepare_board_inputs.py","--output",out/"ip","--vivado",viv,*options)
        plan=read(out/"ip/plan.json")
        check(len(plan["stages"])==4 and plan["required_version"]=="2022.2","Unexpected MIG/SmartConnect/CDC recipe")
        if a.action=="build":
            inputs=plan["board_build_inputs"]
            if a.check_cdc:
                stage(report,out,"cdc-check","tools/m1/axi_cdc_test.py","--fixture",Path(inputs["clocked_work"])/"cdc-copy",
                      "--vivado",viv,"--output",out/"cdc-check")
            stage(report,out,"implement","tools/m1/board_build.py","--design","v2","--ddr-example",inputs["ddr_example"],
                  "--ddr-input",inputs["ddr_input"],"--clocked-work",inputs["clocked_work"],"--firmware",kit,
                  "--vivado",viv,"--mxu-columns",a.mxu_columns,"--output",out/"route")
            for name,script in (("physical","board_review"),("image","board_bit")):
                stage(report,out,name,"tools/m1/"+script+".py","--build",out/"route","--vivado",viv,"--output",out/name)
            identity=read(out/"route/experiment-identity.json")["experiment_id"]
            route=read(out/"route/summary.json");bits=read(out/"image/summary.json")
            check(route["design"]=="rkv-v2-board" and route["kit_manifest_sha256"]==report["kit_sha256"] and
                  route["mxu_columns"]==a.mxu_columns and route["bound_compute_sha256"]==report["bound_compute_sha256"] and
                  bits["status"]=="paired_bit_generated_not_program_qualified","Incomplete V2 implementation")
            release=out/"release";release.mkdir()
            binding=read(ROOT/"configs/v2/vu440-station.json")
            binding.update(mxu_columns=a.mxu_columns,bound_compute_sha256=report["bound_compute_sha256"])
            binding.update(vivado=str(viv),personality=kind,experiment_id=identity,firmware_sha256=route["deployed_hex_sha256"],
                           session_script=str(ROOT/"platform/m1/prodigy/board_session.tcl"),vivado_version="2022.2")
            for ext in ("bit","ltx"):
                name=kind if a.mxu_columns==4 else kind+"-mxu8"
                old=out/"image"/("rkv-m1-board."+ext);new=release/("rkv-v2-"+name+"."+ext)
                check(sha(old)==bits["artifacts"][old.name],"Changed paired bit or debug probes")
                shutil.copyfile(old,new);binding[ext]=str(new);binding[ext+"_sha256"]=sha(new)
            save(release/"station.json",binding)
            review=read(ROOT/"configs/m1/physical-review-template.json")
            review.update({k:binding[k] for k in ("part","experiment_id","bit_sha256","ltx_sha256","firmware_sha256",
                                                   "vivado_version","validation_profile","vendor_supported","unsupported_reasons")})
            save(release/"physical-review-template.json",review)
            report["status"]="paired_bit_ltx_pending_station_review"
        else:report["status"]="offline_preflight_passed"
    except BaseException as exc:report.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",report)
    print(json.dumps(dict(status=report["status"],kit=report["kit_sha256"],hardware_actions=[])))


if __name__=="__main__":main()
