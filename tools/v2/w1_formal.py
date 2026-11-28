"""Prove the retirement cut on the actual context and native RTL; also check lifecycle reachability."""
import argparse
import subprocess
from pathlib import Path

from common import ROOT, manifest, save, sha


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sv2v",required=True,type=Path)
    p.add_argument("--yosys",required=True,type=Path)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--maintenance",action="store_true",help="Prove the shared segment, response and flush barrier")
    p.add_argument("--max-prefill-rows",type=int,choices=(4,8),default=4)
    a=p.parse_args()
    out=a.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    sources=[ROOT/"rtl/v2/rkv_context_control.sv",ROOT/"rtl/m1/rkv_m1_native_retirement.sv",ROOT/"rtl/m1/rkv_m1_memory_arbiter.sv",
             ROOT/"tb/v2/formal_w1_context.sv"]
    if a.maintenance:
        sources=[ROOT/"rtl/v2/rkv_kv_copy.sv",ROOT/"rtl/v2/rkv_context_maintenance.sv",ROOT/"tb/v2/formal_w1_restore.sv"]
    report=manifest([Path(__file__).resolve(),*sources])
    report.update(status="running",checks=[],max_prefill_rows=a.max_prefill_rows,sv2v_sha256=sha(a.sv2v),yosys_sha256=sha(a.yosys))
    try:
        sv,yosys=str(a.sv2v.resolve()),str(a.yosys.resolve())
        report["sv2v_version"]=subprocess.check_output([sv,"--version"],text=True).strip()
        report["yosys_version"]=subprocess.check_output([yosys,"-V"],text=True).strip()
        with (out/"model.v").open("w") as dest:
            subprocess.run([sv,*map(str,sources)],stdout=dest,check=True)
        read_taps=("expose rkv_context_control/w:phase rkv_context_control/w:op\n"
                   "cd formal_w1_context\nconnect -port dut phase monitor_phase\n"
                   "connect -port dut op monitor_op\ncd ..\n")
        specs=[("formal_w1_native","native_safe","-seq 1 -tempinduct -maxsteps 4"),
               ("formal_w1_arbiter","arbiter_safe","-seq 1 -tempinduct -maxsteps 4"),
               ("formal_w1_context","retirement_safe","-seq 2 -tempinduct -maxsteps 8"),
               ("formal_w1_context","lifecycle_safe","-seq 20 -set-at 1 cold_reset 1"),
               ("formal_w1_context","inductive_lifecycle","-seq 2 -tempinduct -maxsteps 8")]
        if a.maintenance:
            specs=[("formal_w1_restore","service_retirement_safe","-seq 2 -tempinduct -maxsteps 8")]
        width_change=("chparam -set MAX_ROWS 8 rkv_context_control\n"
                      "chparam -set MONITOR_MAX_ROWS 8 formal_w1_context\n") if not a.maintenance and a.max_prefill_rows==8 else ""
        for top,property_name,options in specs:
            script=out/(property_name+".ys")
            taps=read_taps if top=="formal_w1_context" else ""
            prepare=f"proc\n{taps}prep -top {top} -flatten\n"
            if a.maintenance:
                prepare=(f"hierarchy -top {top}\nproc\nflatten\n"
                         "connect -set monitor_parent dut.state\nconnect -set monitor_copy dut.copy.state\nopt\n")
            script.write_text(f"read_verilog model.v\n{width_change}{prepare}"
                              f"opt_clean\nsat -verify -set-init-zero {options} -prove {property_name} 1 "
                              f"-dump_vcd {property_name}-counterexample.vcd\n",encoding="ascii")
            log=out/(property_name+".log")
            with log.open("w") as stream:
                subprocess.run([yosys,"-s",script.name],cwd=out,stdout=stream,stderr=subprocess.STDOUT,check=True,timeout=600)
            text=log.read_text()
            induct="-tempinduct" in options
            evidence="Induction step proven: SUCCESS!" if induct else "SAT proof finished - no model found: SUCCESS!"
            if evidence not in text:
                raise ValueError("No proof result for "+property_name)
            report["checks"].append(dict(property=property_name,method="temporal induction" if induct else "bounded 20",
                                         script_sha256=sha(script),log_sha256=sha(log)))
            save(out/"summary.json",report)
        if a.maintenance:
            report.update(status="passed",model_sha256=sha(out/"model.v"))
            return
        cover=out/"recovery.ys"
        cover.write_text("read_verilog model.v\n"+width_change+"proc\n"+read_taps+"prep -top formal_w1_context -flatten\n"
                         "sat -set-init-zero -seq 24 -set-at 1 cold_reset 1 -set-at 24 recovery_reachable 1 "
                         "-show recovery_reachable -show cancel_take -show ack_take -show cq_status "
                         "-show cq_tag -show cq_gen -dump_vcd recovery.vcd\n",encoding="ascii")
        with (out/"recovery.log").open("w") as stream:
            subprocess.run([yosys,"-s",cover.name],cwd=out,stdout=stream,stderr=subprocess.STDOUT,check=True,timeout=600)
        if not (out/"recovery.vcd").is_file() or "SAT solving finished - model found" not in (out/"recovery.log").read_text():
            raise ValueError("Missing non-vacuous pending-cancel, scrub, generation-2 recovery witness")
        report["recovery_witness_sha256"]=sha(out/"recovery.vcd")
        report["model_sha256"]=sha(out/"model.v")
        report["recovery_script_sha256"]=sha(cover)
        report["recovery_log_sha256"]=sha(out/"recovery.log")
        if a.max_prefill_rows==8:
            script=out/"wide_accept.ys"
            script.write_text("read_verilog model.v\n"+width_change+"proc\n"+read_taps+"prep -top formal_w1_context -flatten\n"
                "sat -set-init-zero -seq 12 -set-at 1 cold_reset 1 -set-at 12 maximum_rows_reachable 1 "
                "-show maximum_rows_reachable -show cmd_count -show cmd_valid -dump_vcd wide_accept.vcd\n",encoding="ascii")
            with (out/"wide_accept.log").open("w") as log:
                subprocess.run([yosys,"-s",script.name],cwd=out,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=600)
            if not (out/"wide_accept.vcd").is_file() or "SAT solving finished - model found" not in (out/"wide_accept.log").read_text():
                raise ValueError("No reachable legal eight-row compute")
            report["maximum_rows_witness_sha256"]=sha(out/"wide_accept.vcd")
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__=="__main__":
    main()
