"""Exercise the board's actual native bridge, retirement and generated AXI clock converter in Xsim."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess

from common import ROOT,manifest,save,sha
from w1_rtl import check

SOURCES=("platform/m1/rkv_m1_clock_guard.v","platform/m1/rkv_m1_axi_reset.v",
         "platform/m1/rkv_m1_native_axi.sv","platform/m1/rkv_m1_native_axi_cdc.v",
         "rtl/m1/rkv_m1_native_retirement.sv","tb/m1/tb_rkv_m1_native_axi_cdc.sv")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("export","vivado","output"):p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args();vendor=a.export.resolve();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__),*(ROOT/f for f in SOURCES)]);r.update(status="running",runs=[],stages=[])
    save(out/"summary.json",r)
    def tool(name):return str(a.vivado.resolve().parent/(name+(".bat" if os.name=="nt" else "")))
    def invoke(name,cmd,timeout=300):
        with (out/(name+".log")).open("w") as log:rc=subprocess.run(cmd,cwd=out,stdout=log,stderr=subprocess.STDOUT,timeout=timeout).returncode
        r["stages"].append(dict(name=name,returncode=rc,log_sha256=sha(out/(name+".log"))))
        check(rc==0,"Xsim stage failed: "+name)
        return (out/(name+".log")).read_text(errors="replace")
    try:
        r["vivado_version"]=invoke("version",[str(a.vivado.resolve()),"-version"],60).splitlines()[0]
        generated={}
        for name,frontend in (("vlog.prj","xvlog"),("vhdl.prj","xvhdl")):
            source=vendor/name
            def absolute(match):
                q=Path(match[1]);q=(vendor/q).resolve() if not q.is_absolute() else q
                if q.is_file():generated[q.name]=sha(q)
                return '"'+q.as_posix()+'"'
            prepared=re.sub(r'"([^"]+)"',absolute,source.read_text())
            (out/name).write_text(prepared,encoding="utf8",newline="\n")
        shutil.copyfile(vendor/"xsim.ini",out/"xsim.ini")
        r["export_sha256"]={f:sha(vendor/f) for f in ("vlog.prj","vhdl.prj","xsim.ini","elab.opt")}
        r["generated_sources"]=generated
        invoke("vendor-verilog",[tool("xvlog"),"--relax","-prj","vlog.prj"])
        invoke("vendor-vhdl",[tool("xvhdl"),"--relax","-prj","vhdl.prj"])
        invoke("bridge",[tool("xvlog"),"--relax","--sv","--work","xil_defaultlib",*map(str,(ROOT/f for f in SOURCES))])
        libs=re.findall(r"(?:^|\s)-L\s+([^\s]+)",(vendor/"elab.opt").read_text())
        check(any(v.startswith("axi_clock_converter_") for v in libs) and any(v.startswith("fifo_generator_") for v in libs),
              "Generated clock-converter libraries missing")
        r["libraries"]=libs
        invoke("elaborate",[tool("xelab"),"--relax","--debug","typical","--mt","2",*[a for lib in libs for a in ("-L",lib)],
              "xil_defaultlib.tb_rkv_m1_native_axi_cdc","xil_defaultlib.glbl","-s","v2_native_cdc"])
        for seed,phase in ((1,3333),(17,1101),(12345,1979)):
            # The native options-file parser keeps '=' intact even behind the Windows batch launcher.
            opts=out/f"seed-{seed}.opt"
            opts.write_text(f"--testplusarg seed={seed} --testplusarg ui_phase_ps={phase}\n",encoding="ascii",newline="\n")
            log=invoke("seed-"+str(seed),[tool("xsim"),"v2_native_cdc","-runall","-f",opts.name],180)
            marker=re.search(r"M1_NATIVE_AXI_CDC_PASS seed=(\d+) checks=(\d+) axi_writes=(\d+) axi_reads=(\d+)",log)
            check(marker is not None and int(marker[1])==seed,"Missing real CDC/retirement verdict")
            r["runs"].append(dict(seed=seed,ui_phase_ps=phase,checks=int(marker[2]),axi_writes=int(marker[3]),axi_reads=int(marker[4])))
        r["status"]="passed";print(r["runs"])
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)


if __name__=="__main__":main()
