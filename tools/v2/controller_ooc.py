"""Place and route an isolated V2 controller on the M1 part with a 50 MHz core constraint."""
import argparse
import re
import shutil
import subprocess
from pathlib import Path

from common import ROOT,PROFILE,manifest,read,save,sha


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("variant",choices=["dispatch","flat","strided","native16","native32","page16","extent16","context4","context8",
                                      "pager16","pager16pipe","pager16fast","pager16lease","mxu4","mxu8"])
    p.add_argument("--vivado",default="vivado")
    p.add_argument("--reader-source",type=Path,help="Exact saved reader revision for a matched OOC experiment")
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    exe=shutil.which(a.vivado)
    if not exe:
        p.error("Vivado is not on PATH and --vivado did not resolve")
    script=ROOT/"platform/v2/controller_ooc.tcl"
    top="rkv_n0_dispatch" if a.variant=="dispatch" else "rkv_kv_copy"
    if a.variant in ("page16","extent16"):
        top="rkv_paged_reader"
    elif a.variant.startswith("context"):
        top="rkv_context_control"
    elif a.variant.startswith("pager16"):
        top="rkv_native_kv_pager"
    out=a.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    inputs=([ROOT/"vendor/openTPU/rtl/tech/generic/otpu_tech_ram.sv",ROOT/"vendor/openTPU/rtl/mem/otpu_native_dram.sv"]
            if a.variant.startswith("native") else [ROOT/f"rtl/v2/{top}.sv"])
    if a.variant.startswith("pager16"):inputs.insert(0,ROOT/"rtl/v2/rkv_paged_reader.sv")
    if a.variant.startswith("mxu"):
        profile=read(PROFILE);arch=profile["architecture"];micro=profile["microarchitecture"]
        settings=dict(D=arch["D"],MCOLS=int(a.variant[3:]),ROWS=arch["ACT_ROWS"],DEPTH=micro["FIFO_DEPTH"],LANES=micro["ULANES"],
                      TLANES=arch["LANES"],IMPL=micro["MXU_IMPL"],CL=micro["MXU_CL"],E=micro["MXU_E"],
                      TQ=int(micro["TMEM_IMPL"]==3 and micro["TMEM_RPL"]),SID=0)
        (out/"mxu-generics.txt").write_text(" ".join(f"{k}={v}" for k,v in settings.items())+"\n",encoding="ascii")
        inputs=[ROOT/"vendor/openTPU/rtl"/n for n in ("top/otpu_pkg.sv","vpu/otpu_fp.sv","vpu/otpu_fpipe.sv",
                "tech/generic/otpu_tech_dsp.sv","tech/generic/otpu_tech_ram.sv","mxu/otpu_mxu.sv")]+[PROFILE]
    report=manifest([Path(__file__).resolve(),ROOT/"tools/v2/common.py",*inputs,script,ROOT/"platform/v2/core50.xdc"])
    if a.variant.startswith("mxu"):report["generics"]=settings
    if a.reader_source:
        if a.variant not in ("page16","extent16"):p.error("--reader-source applies to a page reader")
        shutil.copyfile(a.reader_source,out/"reader-source.sv")
        report["sources"]["rtl/v2/rkv_paged_reader.sv"]=sha(out/"reader-source.sv")
        report["staged_reader_sha256"]=sha(out/"reader-source.sv")
    cmd=[exe,"-mode","batch","-nojournal","-nolog","-source",str(script),"-tclargs",a.variant]
    report.update(status="running",variant=a.variant,vivado_command=cmd,scope="standalone out-of-context routing; zero external I/O delays")
    save(out/"summary.json",report)
    try:
        with (out/"vivado.log").open("w") as log:
            subprocess.run(cmd,cwd=out,stdout=log,stderr=subprocess.STDOUT,check=True)
        log=(out/"vivado.log").read_text(errors="replace")
        if f"RKV_CONTROLLER_ROUTED {a.variant}" not in log or not (out/"routed.dcp").is_file():
            raise ValueError("Vivado did not finish the controller route")
        report["metrics"]=dict(line.split("\t") for line in (out/"metrics.tsv").read_text().splitlines())
        util=(out/"utilization.rpt").read_text()
        for label,key in (("CLB LUTs","luts"),("CLB Registers","registers"),("Block RAM Tile","bram_tiles"),("DSPs","dsps")):
            row=re.search(r"^\|\s*"+label+r"\s*\*?\s*\|\s*([\d.]+)\s*\|",util,re.M)
            if row is None:
                raise ValueError(f"Resource row missing: {label}")
            report["metrics"][key]=float(row[1]) if "." in row[1] else int(row[1])
        report["reports"]={f.name:sha(f) for f in sorted(out.glob("*.rpt"))}
        if (out/"ram-style-2019.sv").is_file():
            report["ram_frontend_sha256"]=sha(out/"ram-style-2019.sv")
        report["checkpoint_sha256"]=sha(out/"routed.dcp")
        report["status"]="routed"
        print(report["metrics"])
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__=="__main__":
    main()
