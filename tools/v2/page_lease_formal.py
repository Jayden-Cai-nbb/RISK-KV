"""Prove exclusive-write alias freedom for the four-slot physical page table and find reachability witnesses."""
import argparse
from pathlib import Path
import re
import subprocess
from common import ROOT,manifest,save,sha
from w1_rtl import check

READER=ROOT/"rtl/v2/rkv_paged_reader.sv"
HARNESS=ROOT/"tb/v2/formal_page_lease.sv"
TOP="formal_page_lease"


def observation(source):
    # Add read-only observation ports; the state transitions and configuration predicates are untouched.
    start="    output logic [1:0] probe_zero,probe_one,output logic [1:0][31:0] probe_address\n);"
    before="    logic [LINES-1:0] cache_valid;"
    check(source.count(start)==source.count(before)==1,"Unexpected production table ports")
    ports=""",input logic [1:0] watch_slot_a,watch_slot_b,
    input logic [$clog2(512/P)-1:0] watch_page_a,watch_page_b,output logic watch_safe
);"""
    tap="""    assign watch_safe=(watch_slot_a==watch_slot_b && watch_page_a==watch_page_b) ||
        !present[watch_slot_a][watch_page_a] || !present[watch_slot_b][watch_page_b] ||
        frames[watch_slot_a][watch_page_a]!=frames[watch_slot_b][watch_page_b] ||
        !(private_page[watch_slot_a][watch_page_a] || private_page[watch_slot_b][watch_page_b]);
"""
    return source.replace(start,start[:-3]+ports).replace(before,tap+before)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("sv2v","yosys","output"):p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("--page-tokens",type=int,choices=(4,16,64,256),default=16)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__).resolve(),READER,HARNESS]);r.update(status="running",page_tokens=a.page_tokens,cases={})
    sv,yosys=map(str,(a.sv2v.resolve(),a.yosys.resolve()))
    try:
        save(out/"summary.json",r)
        r["versions"]={n:subprocess.check_output([tool,flag],text=True).strip() for n,tool,flag in (("sv2v",sv,"--version"),("yosys",yosys,"-V"))}
        monitor=out/READER.name;monitor.write_text(observation(READER.read_text()),encoding="utf8",newline="\n")
        raw=subprocess.check_output([sv,str(monitor),str(HARNESS)],text=True)
        (out/"sv2v-raw.v").write_text(raw,encoding="utf8",newline="\n")
        # sv2v expands always_comb into explicit sensitivity lists containing whole
        # unpacked arrays. Yosys accepts their combinational form as always @*.
        def sensitivity(m):
            signals=m[2]
            if "_sv2v_0" not in signals or "posedge" in signals or "negedge" in signals:return m[0]
            r["combinational_lists"]+=1
            return m[1]+"always @*"
        r["combinational_lists"]=0
        model=re.sub(r"(?m)^(\s*)always @\(([^()\n]+)\)",sensitivity,raw)
        check(r["combinational_lists"]>0,"Expected converted combinational processes")
        (out/"model.v").write_text(model,encoding="utf8",newline="\n")
        r["model_sha256"]=sha(out/"model.v")
        tests=(("exclusive",1,"-seq 1 -tempinduct -maxsteps 4 -prove safe 1 -verify","Induction step proven: SUCCESS!"),
               ("sharing",1,"-seq 7 -set-at 1 cold_reset 1 -set-at 7 three_readers 1","SAT solving finished - model found"),
               ("external_lease_only",0,"-seq 7 -set-at 1 cold_reset 1 -set-at 7 safe 0","SAT solving finished - model found"))
        for name,enabled,opts,witness in tests:
            script=out/(name+".ys");log=out/(name+".log")
            dump="" if name=="exclusive" else " -show-inputs -show-outputs -dump_vcd "+name+".vcd"
            script.write_text(f"read_verilog model.v\nchparam -set CHECKED {enabled} -set P {a.page_tokens} {TOP}\n"
                              f"prep -top {TOP} -flatten\nmemory_map\nopt -full\nsat -set-init-zero {opts}{dump}\n",encoding="ascii")
            with log.open("w") as f:subprocess.run([yosys,"-s",script.name],cwd=out,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=600)
            check(witness in log.read_text(),"Missing formal verdict for "+name)
            r["cases"][name]=dict(script=sha(script),log=sha(log))
            if dump:r["cases"][name]["vcd"]=sha(out/(name+".vcd"))
            save(out/"summary.json",r)
        r["status"]="passed";print(r["cases"],flush=True)
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)


if __name__=="__main__":main()
