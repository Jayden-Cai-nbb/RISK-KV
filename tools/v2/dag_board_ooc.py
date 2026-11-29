"""Elaborate, synthesize or route the delivered four-context board service at its native DDR boundary."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess

from common import ROOT, manifest, save, sha
from dag_board_kit import reference
from dag_board_sim import sources
from w1_rtl import check


def production_sources():
    return [p for p in sources() if p.is_relative_to(ROOT/"rtl") or p.is_relative_to(ROOT/"platform")
            or p.is_relative_to(ROOT/"vendor/openTPU/rtl") or p==ROOT/"vendor/picorv32/picorv32.v"]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase",choices=("elaborate","synthesize","route"))
    p.add_argument("--firmware",type=Path,required=True)
    p.add_argument("--vivado",default="vivado")
    p.add_argument("--threads",type=int,choices=(1,2),default=2,help="Vivado worker count for local service diagnostics")
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    exe=shutil.which(a.vivado)
    if not exe:p.error("Vivado executable not found")
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    tcl=ROOT/"platform/v2/dag_service_ooc.tcl";files=production_sources()
    r=manifest([Path(__file__),tcl,*files])
    r.update(status="running",phase=a.phase,threads=a.threads,scope="actual four-slot digital service, externally supplied 50/100 MHz clocks, native memory boundary")
    save(out/"summary.json",r)
    try:
        rom=reference()[3]
        check(a.firmware.read_bytes()==rom,"Use the delivered four-slot cold DAG ROM")
        (out/"firmware.hex").write_bytes(rom);r["firmware_sha256"]=hashlib.sha256(rom).hexdigest()
        version=subprocess.check_output([exe,"-version"],cwd=out,text=True,stderr=subprocess.STDOUT)
        r["vivado_version"]=version.splitlines()[0]
        inputs=[];frontend={"otpu_tech_ram.sv":5,"otpu_tmem.sv":1}
        for source in files:
            if source.name in frontend and "v2019.1" in version:
                data=source.read_bytes()
                check(data.count(b"parameter string STYLE")==frontend[source.name],"Unknown block RAM style declaration")
                source=out/source.name
                source.write_bytes(data.replace(b"parameter string STYLE",b"parameter STYLE"))
                r.setdefault("frontend_sha256",{})[source.name]=sha(source)
            inputs.append(source.as_posix())
        (out/"sources.list").write_text("\n".join(inputs)+"\n",encoding="utf8")
        cmd=[exe,"-mode","batch","-nolog","-nojournal","-source",str(tcl),"-tclargs",a.phase,str(a.threads)]
        r["vivado_command"]=cmd;save(out/"summary.json",r)
        with (out/"vivado.log").open("w",encoding="utf8") as log:
            subprocess.run(cmd,cwd=out,stdout=log,stderr=subprocess.STDOUT,check=True)
        log=(out/"vivado.log").read_text(errors="replace")
        check("RKV_DAG_SERVICE_COMPLETED "+a.phase in log,"Vivado ended before the requested phase")
        if a.phase!="elaborate":
            r["checkpoint_sha256"]=sha(out/"service.dcp")
            r["reports"]={f.name:sha(f) for f in sorted(out.glob("*.rpt"))}
            util=(out/"utilization.rpt").read_text()
            metrics={}
            for name in ("CLB LUTs","CLB Registers","Block RAM Tile","DSPs"):
                row=re.search(r"^\|\s*"+name+r"\s*\*?\s*\|\s*([\d.]+)\s*\|",util,re.M)
                check(row is not None,"Missing service resource "+name)
                metrics[name]=float(row[1]) if "." in row[1] else int(row[1])
            r["utilization"]=metrics
        r["status"]={"elaborate":"elaborated","synthesize":"synthesized","route":"routed"}[a.phase]
        print(r["status"],r.get("utilization",{}),flush=True)
    except BaseException as exc:
        r.update(status="failed",error=str(exc));raise
    finally:
        if (out/"vivado.log").is_file():r["log_sha256"]=sha(out/"vivado.log")
        save(out/"summary.json",r)


if __name__=="__main__":main()
