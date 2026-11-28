"""Exercise the synthesizable V2 board service with the deployed W1 ROM and native memory."""
import argparse
import subprocess
from pathlib import Path

from common import ROOT, manifest, read, save, sha
from n0_rtl import compile_sim
from w1_rtl import check, sources as workflow_sources

TOP="tb_v2_board_service"
AXI_TOP="tb_v2_board_axi_retire"


def sources(axi=False):
    rtl=[p for p in workflow_sources() if not p.is_relative_to(ROOT/"tb")]
    if axi:rtl.append(ROOT/"platform/m1/rkv_m1_native_axi.sv")
    return [*rtl,ROOT/"platform/v2/rkv_v2_board_service.sv",ROOT/f"tb/v2/{AXI_TOP if axi else TOP}.sv"]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build")
    b.add_argument("--jobs",type=int,default=4)
    b.add_argument("--threads",type=int,default=1)
    b.add_argument("--max-prefill-rows",type=int,choices=(4,8),default=4)
    b.add_argument("--axi-bridge",action="store_true",help="Use the production native-to-AXI bridge with a functional AXI memory")
    r=sub.add_parser("run")
    r.add_argument("--build",type=Path,required=True)
    r.add_argument("--runtime",type=Path,required=True,help="Qualified W1 runtime with geometry, ROM and native image")
    r.add_argument("--case",choices=("workflow","reset","cancel","prefix","axi-reset"),required=True)
    r.add_argument("--tile-rows",type=int,choices=(4,8),default=4)
    r.add_argument("--kit",type=Path,help="Expanded wide kit for checking switchable ROM, programs and first KV state")
    for s in (b,r):s.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report=manifest([Path(__file__)])
    report.update(status="running",scope="production board service at native boundary in Verilator")
    save(out/"summary.json",report)
    try:
        if a.action=="build":
            report.update(max_prefill_rows=a.max_prefill_rows,axi_bridge=a.axi_bridge)
            compile_sim(a,out,report,AXI_TOP if a.axi_bridge else TOP,sources(a.axi_bridge),
                        ["-CFLAGS","-O3 -march=native","-GMAX_ROWS="+str(a.max_prefill_rows)])
        else:
            build=a.build.resolve();runtime=a.runtime.resolve()
            axi=a.case=="axi-reset";built=read(build/"summary.json");exe=build/"obj"/("V"+(AXI_TOP if axi else TOP))
            check(built["status"]=="passed" and sha(exe)==built["executable_sha256"] and
                  built.get("axi_bridge",False)==axi and built["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources(axi)},"Stale board service")
            original=read(ROOT/"evidence/v2/w1-restore-ablation/summary.json")
            rom=original["deployed_hex_sha256"];image=original["packed_image_sha256"];target=31;spec=None
            if a.kit:
                from board_kit import verify
                verify(a.kit);m=read(a.kit/"manifest.json");spec=read(a.kit/"expected.json")
                check(m.get("max_prefill_rows")==built.get("max_prefill_rows",4)==8,"Wrong board personality")
                rom=m["files"]["firmware.hex"];image=m["native_image_sha256"]
                schedule=spec["wide_schedules" if a.tile_rows==8 else "schedules"]["normal"]
                target=next(c["tag"] for c in schedule if c["op"]=="restore")
            check(a.tile_rows<=built.get("max_prefill_rows",4) and (a.tile_rows==4 or spec) and
                  (a.case!="prefix" or spec) and sha(runtime/"firmware.hex")==rom and
                  sha(runtime/"dram_0.bin")==image,"Unqualified board ROM or image")
            options=["+dir="+str(runtime),"+firmware="+str(runtime/"firmware.hex"),"+boot"]
            if axi:
                check(a.tile_rows==4,"The AXI recovery probe uses the first four real input tokens")
                report["scope"]="production V2 service and single-outstanding AXI bridge, functional aligned memory"
            else:
                options+=["+board_case="+str(("workflow","reset","cancel","prefix").index(a.case)),"+cancel_tag="+str(target),
                          "+tile_rows="+str(a.tile_rows),"+snapshot_dir="+str(out),
                          "+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
            report.update(case=a.case,tile_rows=a.tile_rows,executable_sha256=sha(exe),deployed_hex_sha256=rom,
                          native_image_sha256=image,options=options)
            save(out/"summary.json",report)
            with (out/"simulation.log").open("w") as log:
                subprocess.run([str(exe),*options],cwd=runtime,stdout=log,stderr=subprocess.STDOUT,check=True)
            rows=[s for s in (out/"simulation.log").read_text().splitlines() if s.startswith(("BOARD_WORKFLOW_PASS","BOARD_RECOVERY_PASS","BOARD_TILE_PREFIX_PASS","BOARD_AXI_RECOVERY_PASS"))]
            check(len(rows)==1,"Missing board service verdict")
            if a.case=="prefix":
                hashes=[sha(out/f"slot-{slot}.bin") for slot in range(2)]
                check(hashes==spec["prefix_kv"]["8"],"Board-selected eight-token prefix differs from cold native reference")
                report["slot_sha256"]=hashes
            report["result"]=rows[0];print(rows[0],flush=True)
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",report)


if __name__=="__main__":main()
