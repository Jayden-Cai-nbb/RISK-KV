"""Exercise the physical page write and coherent readback path with actual NPU byte enables."""
import argparse
from collections import Counter
from pathlib import Path
import subprocess

from common import ROOT,manifest,read,save,sha
from n0_rtl import compile_sim
from w1_rtl import check

TOP="tb_paged_writeback"
FILES=[ROOT/"rtl/v2/rkv_paged_reader.sv",ROOT/f"tb/v2/{TOP}.sv"]


def validate_map(cfg):
    refs=Counter(f for s,p,f,w in cfg["mappings"])
    check(all(w==int(refs[f]==1) for s,p,f,w in cfg["mappings"]) and
          len({(s,p) for s,p,f,w in cfg["mappings"]})==len(cfg["mappings"]),"A shared frame was granted a private write lease")


def run(a,out,r):
    build=a.build.resolve();src=a.input.resolve();trace=a.trace.resolve();gold=a.gold.resolve()
    b,d,t,g=[read(p/"summary.json") for p in (build,src,trace,gold)]
    check(all(x["status"]=="passed" for x in (b,d,t,g)) and b["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in FILES}
          and all(sha(src/n)==h for n,h in d["files"].items()) and g["trace_sha256"]==t["kv_writes_sha256"]==sha(trace/"kv-writes.txt")
          and g["checkpoint_sha256"]==d["checkpoint_sha256"] and g["page_tokens"]==d["page_tokens"]==b["page_tokens"] and
          g["share"]==d["share"],"Different native workload, map or page implementation")
    validate_map(read(src/"map.json"));exe=build/"obj"/("V"+TOP);check(sha(exe)==b["executable_sha256"],"Changed writeback binary")
    cmd=[str(exe),"+mapdir="+str(src),"+outdir="+str(out),"+trace="+str(trace/"kv-writes.txt")]
    if a.faults:cmd.append("+faults")
    r.update(mode="faults" if a.faults else "trace",share=d["share"],page_tokens=b["page_tokens"],simulation_command=cmd,
             build_sha256=sha(build/"summary.json"),map_sha256=sha(src/"map.json"),trace_sha256=g["trace_sha256"],gold_sha256=sha(gold/"summary.json"))
    save(out/"summary.json",r)
    with (out/"simulation.log").open("w") as f:subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT,check=True)
    label="PAGED_WRITE_FAULT_PASS" if a.faults else "PAGED_WRITE_PASS"
    row,=[list(map(int,l.split()[1:])) for l in (out/"simulation.log").read_text().splitlines() if l.startswith(label+" ")]
    if a.faults:
        check(row[0]==127 and row[1]==1 and row[2]>1,"Missing late physical write")
        r["fault_window"]=row
    else:
        counts=dict(zip(("virtual_writes","cycles","validation_reads","verification_reads","physical_writes","strobed_bytes"),row,strict=True))
        check(counts["virtual_writes"]==g["counts"]["beats"] and counts["strobed_bytes"]==g["counts"]["append"] and
              counts["physical_writes"]>0 and counts["validation_reads"]>0,"Physical write or collateral accounting differs")
        hashes=[sha(out/f"frames-after-{i}.bin") for i in (1,2)]
        check(hashes==g["frame_hashes"],"Full physical pool differs, including shared and unpublished bytes")
        r.update(counts=counts,frame_hashes=hashes)
    r["log_sha256"]=sha(out/"simulation.log");print(label,*row,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    b=s.add_parser("build");b.add_argument("--page-tokens",type=int,choices=(4,16,64,256),default=16)
    b.add_argument("--jobs",type=int,default=3);b.add_argument("--threads",type=int,default=1)
    probe=s.add_parser("native-protocol");probe.add_argument("--jobs",type=int,default=2);probe.add_argument("--threads",type=int,default=1)
    probe.add_argument("--fast-reads",action="store_true")
    for sub in (b,probe):
        sub.add_argument("--register-map",action="store_true")
        sub.add_argument("--lease-check",action="store_true",help="Enforce read sharing and exclusive writes from live frame references")
    v=s.add_parser("run");v.add_argument("--faults",action="store_true")
    for k in ("input","build","trace","gold"):v.add_argument("--"+k,type=Path,required=True)
    for sub in (b,v,probe):sub.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);r=manifest([Path(__file__)])
    r.update(status="running",scope="real NPU writebacks to actual mapped physical KV frames",action=a.action)
    try:
        save(out/"summary.json",r)
        if a.action=="build":
            r.update(page_tokens=a.page_tokens,register_map=a.register_map,lease_check=a.lease_check)
            compile_sim(a,out,r,TOP,FILES,["-GP="+str(a.page_tokens),"-GREGISTER_MAP="+str(int(a.register_map)),"-GLEASE_CHECK="+str(int(a.lease_check))])
        elif a.action=="native-protocol":
            top="tb_native_kv_pager"
            r.update(register_map=a.register_map,fast_reads=a.fast_reads,lease_check=a.lease_check)
            exe=compile_sim(a,out,r,top,[FILES[0],ROOT/"rtl/v2/rkv_native_kv_pager.sv",ROOT/f"tb/v2/{top}.sv"],
                            ["-GREGISTER_MAP="+str(int(a.register_map)),"-GFAST_READS="+str(int(a.fast_reads)),"-GLEASE_CHECK="+str(int(a.lease_check))])
            with (out/"simulation.log").open("w") as log:subprocess.run([str(exe)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=60)
            lines=(out/"simulation.log").read_text().splitlines()
            if a.lease_check:
                check("NATIVE_PAGE_LEASE_PASS 3 4 127 0" in lines,"Missing hardware reference and lease checks")
                folder=out/"extent";folder.mkdir();extra={};name="tb_extent_frame_lease"
                extent=compile_sim(a,folder,extra,name,[FILES[0],ROOT/f"tb/v2/{name}.sv"])
                with (folder/"events.log").open("w") as log:
                    subprocess.run([str(extent)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=30)
                check("EXTENT_LEASE_PASS 7 3" in (folder/"events.log").read_text().splitlines(),"Missing physical extent overlap test")
                r["extent"]=dict(rtl_sources=extra["rtl_sources"],executable_sha256=extra["executable_sha256"],log_sha256=sha(folder/"events.log"))
            check(("NATIVE_KV_PAGER_PASS 1 1 1 4 127" if a.fast_reads else "NATIVE_KV_PAGER_PASS 1 1 1 2 127") in lines and
                  (not a.fast_reads or "NATIVE_FAST_READ_PASS 1 1 4" in lines),"Missing native page handshake or fast-read result")
            r["log_sha256"]=sha(out/"simulation.log")
        else:run(a,out,r)
        r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
