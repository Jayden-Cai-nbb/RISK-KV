"""Check that the two short RTL benches detect loss of program identity and tail-byte preservation."""
import argparse
from pathlib import Path
import subprocess

from common import ROOT, manifest, save, sha
from n0_rtl import compile_sim


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--jobs",type=int,default=2)
    args=p.parse_args()
    args.threads=1
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    cases=[
        ("count_only_key","rkv_n0_dispatch","tb_n0_dispatch",
         "loaded && loader_addr == cmd_addr && loader_count == cmd_insns","loaded && loader_count == cmd_insns","wrong load"),
        ("one_extra_byte","rkv_kv_copy","tb_kv_copy_faults",
         "32'(lane)>=bytes_left","32'(lane)>bytes_left","trailing byte overwritten"),
        ("premature_retirement","rkv_context_control","tb_context_control",
         "wire barrier=quiet && quiet_q;","wire barrier=!fabric_fault && !isolated && !orphan;",
         "reuse before write retirement"),
        ("free_on_cancel","rkv_context_control","tb_context_control",
         "else if(cq_status==2 || cq_status==3) slot_state[cq_slot]<=DIRTY;",
         "else if(cq_status==2 || cq_status==3) slot_state[cq_slot]<=cq_status==3 ? FREE : DIRTY;",
         "cancel failed to retain dirty owner"),
    ]
    report=manifest([Path(__file__).resolve(),ROOT/"tools/v2/n0_rtl.py",ROOT/"tools/v2/common.py"])
    report.update(status="running",cases=[])
    try:
        for name,dut,top,before,after,witness in cases:
            folder=out/name
            folder.mkdir()
            original=ROOT/"rtl/v2"/(dut+".sv")
            text=original.read_text()
            if text.count(before)!=1:
                raise ValueError(f"Mutation no longer matches {dut}")
            changed=folder/original.name
            changed.write_text(text.replace(before,after),encoding="utf-8",newline="\n")
            case=dict(name=name,original_sha256=sha(original),mutated_sha256=sha(changed),before=before,after=after)
            exe=compile_sim(args,folder,case,top,[changed,ROOT/"tb/v2"/(top+".sv")])
            with (folder/"simulation.log").open("w") as log:
                run=subprocess.run([str(exe)],cwd=folder,stdout=log,stderr=subprocess.STDOUT,timeout=60)
            lines=(folder/"simulation.log").read_text().splitlines()
            observed=next((line for line in lines if witness in line),None)
            if run.returncode==0 or observed is None:
                raise ValueError(f"Regression did not catch {name} at its expected check")
            case.update(status="detected",returncode=run.returncode,witness=witness,log_sha256=sha(folder/"simulation.log"))
            save(folder/"summary.json",case)
            report["cases"].append({k:v for k,v in case.items() if k not in ("compile_command","rtl_sources")})
            print(name,witness)
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__=="__main__":
    main()
