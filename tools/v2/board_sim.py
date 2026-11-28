"""Exercise the synthesizable V2 board service with the deployed W1 ROM and native memory."""
import argparse
import subprocess
from pathlib import Path

from common import ROOT, manifest, read, save, sha
from n0_rtl import compile_sim
from w1_rtl import check, sources as workflow_sources

TOP="tb_v2_board_service"


def sources():
    rtl=[p for p in workflow_sources() if not p.is_relative_to(ROOT/"tb")]
    return [*rtl,ROOT/"platform/v2/rkv_v2_board_service.sv",ROOT/f"tb/v2/{TOP}.sv"]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build")
    b.add_argument("--jobs",type=int,default=4)
    b.add_argument("--threads",type=int,default=1)
    r=sub.add_parser("run")
    r.add_argument("--build",type=Path,required=True)
    r.add_argument("--runtime",type=Path,required=True,help="Qualified W1 runtime with geometry, ROM and native image")
    r.add_argument("--case",choices=("workflow","reset","cancel"),required=True)
    for s in (b,r):s.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report=manifest([Path(__file__)])
    report.update(status="running",scope="production board service at native boundary in Verilator")
    save(out/"summary.json",report)
    try:
        if a.action=="build":
            compile_sim(a,out,report,TOP,sources(),["-CFLAGS","-O3 -march=native"])
        else:
            build=a.build.resolve();runtime=a.runtime.resolve()
            built=read(build/"summary.json");exe=build/"obj"/("V"+TOP)
            check(built["status"]=="passed" and sha(exe)==built["executable_sha256"] and
                  built["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()},"Stale board service")
            original=read(ROOT/"evidence/v2/w1-restore-ablation/summary.json")
            check(sha(runtime/"firmware.hex")==original["deployed_hex_sha256"] and
                  sha(runtime/"dram_0.bin")==original["packed_image_sha256"],"Unqualified board ROM or image")
            options=["+dir="+str(runtime),"+firmware="+str(runtime/"firmware.hex"),"+boot",
                     "+board_case="+str(("workflow","reset","cancel").index(a.case)),"+cancel_tag=31",
                     "+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
            report.update(case=a.case,executable_sha256=sha(exe),deployed_hex_sha256=original["deployed_hex_sha256"],
                          native_image_sha256=original["packed_image_sha256"],options=options)
            save(out/"summary.json",report)
            with (out/"simulation.log").open("w") as log:
                subprocess.run([str(exe),*options],cwd=runtime,stdout=log,stderr=subprocess.STDOUT,check=True)
            rows=[s for s in (out/"simulation.log").read_text().splitlines() if s.startswith(("BOARD_WORKFLOW_PASS","BOARD_RECOVERY_PASS"))]
            check(len(rows)==1,"Missing board service verdict")
            report["result"]=rows[0];print(rows[0],flush=True)
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",report)


if __name__=="__main__":main()
