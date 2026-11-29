"""Elaborate the full digital platform up to three independently generated Xilinx IP interfaces."""
import argparse
from pathlib import Path
import re
import subprocess

from common import ROOT, manifest, save, sha
from board_sources import PLATFORM, PORT, service_filelist, stage_platform
from mxu_columns import COMPUTE,select as select_columns
from w1_rtl import check

MODULES=("rkv_m1_host_router","rkv_m1_axi_fabric","rkv_m1_axi_clock_converter")
BOARD_IP=("rkv_ddr_candidate","rkv_m1_jtag_axi","clock_48_to_100_50","ddr_qualifier_vio","rkv_m1_board_vio","ila_ddrx")


def interface(path,name):
    # Port directions and ranges come from Vivado's generated synthesis sources.
    # The three underlying IP bodies remain outside this structural check.
    code=re.sub(r"/\*.*?\*/|\(\*.*?\*\)|//[^\n]*","",path.read_text(),flags=re.S)
    mod=re.search(r"\bmodule\s+"+name+r"\s*\(([^;]+)\)\s*;(?P<body>.*?)\bendmodule",code,re.S)
    check(mod is not None,"Missing generated IP "+name)
    ports=[p.strip() for p in mod[1].split(",")]
    if re.match(r"(input|output|inout)\b",ports[0]):
        check(all(re.match(r"(input|output|inout)\b",s) for s in ports),"Incomplete ANSI header "+name)
        return mod[0].split(";",1)[0]+";\nendmodule\n",len(ports)
    decls={}
    for m in re.finditer(r"(?m)^\s*((?:input|output|inout)\s*(?:wire\s*)?(?:\[[^\]]+\]\s*)?(\w+)\s*);",mod["body"]):
        if m[2] in ports:decls[m[2]]=m[1].strip()+";"
    check(len(ports)==len(decls) and len(ports)>=4,"Incomplete generated interface "+name)
    return mod[0].split(";",1)[0]+";\n"+"\n".join(decls[p] for p in ports)+"\nendmodule\n",len(ports)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for s in ("router","fabric","cdc","output"):p.add_argument("--"+s,type=Path,required=True)
    p.add_argument("--board-ip",type=Path,help="Example project's generated sources_1/ip with reviewed MIG clock exports")
    p.add_argument("--max-prefill-rows",choices=(4,8),type=int,default=4)
    p.add_argument("--mxu-columns",choices=(4,8),type=int,default=4)
    p.add_argument("--personality",choices=("w1","dag4"),default="w1")
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    files=[ROOT/n for f in ("platform/m1/platform.f",service_filelist(a.personality)) for n in (ROOT/f).read_text().splitlines() if n]
    modules=dict(zip(MODULES,(a.router,a.fabric,a.cdc),strict=True))
    if a.board_ip:
        for name in BOARD_IP:
            tail=("rtl/ip_top/"+name+".sv" if name=="rkv_ddr_candidate" else
                  name+".v" if name=="clock_48_to_100_50" else "synth/"+name+".v")
            modules[name]=a.board_ip/name/tail
        files.extend(ROOT/"platform/m1/prodigy"/f for f in ("rkv_m1_board_top.v","rkv_m1_board_memory.sv",
                     "rkv_m1_boot_mux.v","rkv_m1_jtag_mask.v","rkv_ddr_qualifier.v","rkv_ddr_first_guard.v"))
    info=manifest([Path(__file__),ROOT/PORT,ROOT/"tools/v2/board_sources.py",*files]);info.update(status="running",
        top="rkv_m1_board_top" if a.board_ip else "rkv_m1_platform",
        scope="production V2 digital RTL through real generated IP port declarations",interfaces={})
    save(out/"summary.json",info)
    try:
        bound=out/"rkv_m1_platform.v";stage_platform(bound,a.max_prefill_rows,a.personality)
        info["max_prefill_rows"]=a.max_prefill_rows
        info["bound_platform_sha256"]=sha(bound)
        files[files.index(ROOT/PLATFORM)]=bound
        files=select_columns(files,out,a.mxu_columns,create=True)
        compute,=[f for f in files if f.name==COMPUTE.name]
        info.update(mxu_columns=a.mxu_columns,bound_compute_sha256=sha(compute))
        endpoints=out/"vendor-interfaces.v";interfaces=[]
        for name,path in modules.items():
            stub,n=interface(path,name);interfaces.append(stub);info["interfaces"][name]=dict(source_sha256=sha(path),port_count=n)
        endpoints.write_text("\n".join(interfaces))
        command=["verilator","--lint-only","-Wno-fatal","-DSYNTHESIS","--top-module",info["top"],
                 "--Mdir",str(out/"obj"),str(endpoints),*map(str,files)]
        info["verilator"]=subprocess.check_output(["verilator","--version"],text=True).strip()
        with (out/"elaboration.log").open("w") as log:subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,check=True)
        log=(out/"elaboration.log").read_text()
        bad=[l for l in log.splitlines() if re.search(r"%Warning-(?:WIDTH\w*|PINMISSING|IMPLICIT|MULTIDRIVEN):",l) and
             any(n in l for n in ("/platform/m1/","/platform/v2/","/rtl/v2/rkv_v2_rv32","/rtl/v2/rkv_dag_",str(bound)+":"))]
        check(not bad,"Invalid production interface: "+"\n".join(bad));info["status"]="passed"
    except BaseException as exc:info.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",info)
    print("Elaborated",info["top"],info["interfaces"])


if __name__=="__main__":main()
