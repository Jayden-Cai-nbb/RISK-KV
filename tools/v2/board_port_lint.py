"""Elaborate the full digital platform up to three independently generated Xilinx IP interfaces."""
import argparse
from pathlib import Path
import re
import subprocess

from common import ROOT, manifest, save, sha
from w1_rtl import check

MODULES=("rkv_m1_host_router","rkv_m1_axi_fabric","rkv_m1_axi_clock_converter")


def interface(path,name):
    # Port directions and ranges come from Vivado's generated synthesis sources.
    # The three underlying IP bodies remain outside this structural check.
    code=re.sub(r"/\*.*?\*/|\(\*.*?\*\)|//[^\n]*","",path.read_text(),flags=re.S)
    mod=re.search(r"\bmodule\s+"+name+r"\s*\(([^;]+)\)\s*;(?P<body>.*?)\bendmodule",code,re.S)
    check(mod is not None,"Missing generated IP "+name)
    ports=[p.strip() for p in mod[1].split(",")]
    decls={}
    for m in re.finditer(r"(?m)^\s*((?:input|output|inout)\s*(?:wire\s*)?(?:\[[^\]]+\]\s*)?(\w+)\s*);",mod["body"]):
        if m[2] in ports:decls[m[2]]=m[1].strip()+";"
    check(len(ports)==len(decls) and len(ports)>32,"Incomplete generated interface "+name)
    return mod[0].split(";",1)[0]+";\n"+"\n".join(decls[p] for p in ports)+"\nendmodule\n",len(ports)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for s in ("router","fabric","cdc","output"):p.add_argument("--"+s,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    files=[ROOT/n for f in ("platform/m1/platform.f","platform/v2/board.f") for n in (ROOT/f).read_text().splitlines() if n]
    info=manifest([Path(__file__),*files]);info.update(status="running",top="rkv_m1_platform",
        scope="production V2 digital RTL through real generated IP port declarations",interfaces={})
    save(out/"summary.json",info)
    try:
        endpoints=out/"vendor-interfaces.v";interfaces=[]
        for name,path in zip(MODULES,(a.router,a.fabric,a.cdc),strict=True):
            stub,n=interface(path,name);interfaces.append(stub);info["interfaces"][name]=dict(source_sha256=sha(path),port_count=n)
        endpoints.write_text("\n".join(interfaces))
        command=["verilator","--lint-only","-Wno-fatal","-DSYNTHESIS","-DRKV_V2_BOARD","--top-module",info["top"],
                 "--Mdir",str(out/"obj"),str(endpoints),*map(str,files)]
        info["verilator"]=subprocess.check_output(["verilator","--version"],text=True).strip()
        with (out/"elaboration.log").open("w") as log:subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,check=True)
        log=(out/"elaboration.log").read_text()
        bad=[l for l in log.splitlines() if re.search(r"%Warning-(?:WIDTH\w*|PINMISSING|IMPLICIT|MULTIDRIVEN):",l) and
             any(n in l for n in ("/platform/m1/","/platform/v2/","/rtl/v2/rkv_v2_rv32"))]
        check(not bad,"Invalid production interface: "+"\n".join(bad));info["status"]="passed"
    except BaseException as exc:info.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",info)
    print("Elaborated",info["top"],info["interfaces"])


if __name__=="__main__":main()
