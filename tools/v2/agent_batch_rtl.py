"""Run both native kernel schedules from one four-context checkpoint, checking every RTL output."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess

from common import ROOT, manifest, read, save, sha
from n0_rtl import compile_sim, rtl_sources, swap_words
from w1_rtl import check, extent_bytes
from native_sw_mask import files as mask_files,source_hashes

TOP="tb_agent_batch"


def sources():
    files=[p for p in rtl_sources() if p.name!="tb_n0_rtl.sv"]
    # Verilator resolves the bench's hierarchical probes even in the disabled
    # generate arm. WITH_PAGER still selects the actual memory path.
    files.extend(ROOT/"rtl/v2"/n for n in ("rkv_paged_reader.sv","rkv_native_kv_pager.sv"))
    return files+[ROOT/f"tb/v2/{TOP}.sv"]


def fbits(n):
    return struct.unpack("<I",struct.pack("<f",n))[0]


def pack(a,out,rep):
    isa=a.isa.resolve();trial=read(isa/"summary.json");layout=read(isa/"layout.json");area=layout["area"]
    req=read(isa/"requests.json");checkpoint=isa/"checkpoint.bin"
    check(trial["status"]=="passed" and sha(checkpoint)==trial["checkpoint_sha256"] and
          sha(isa/"requests.json")==trial["input_sha256"] and checkpoint.stat().st_size==area["end"],"Unqualified ISA state")
    target=out/"dram_0.bin";shutil.copyfile(checkpoint,target)
    programs={row["program"] for name in ("serial","batch") for row in trial["arms"][name]["launches"]}
    offsets={}
    with target.open("ab") as stream:
        for h in sorted(programs):
            stream.write(bytes(-stream.tell()%128));offsets[h]=stream.tell()
            prog=(isa/"programs"/(h+".bin")).read_bytes()
            check(hashlib.sha256(prog).hexdigest()==h and 0<len(prog)<=32768*4 and len(prog)%32==0,"Invalid kernel")
            stream.write(swap_words(prog))
        stream.write(bytes(-stream.tell()%128));limit=stream.tell()
    check(limit<=2**31,"Image exceeds native memory")
    reference=trial["arms"]["reference"]["observations"]
    for name in ("serial","batch"):
        arm=trial["arms"][name];launches=arm["launches"]
        rows=[f"{len(launches)} {min(offsets.values()):x} {limit:x} {layout['logits']:x} {area['tin']:x} {area['step']:x} {area['tout']:x}"]
        for i,r in enumerate(req):
            rows.append(f"{fbits(r['tokens'][-1]):x}")
            rows.extend(f"{at:x} {size:x}" for at,size in layout["slots"][i])
        for item in launches:
            step=item["step"];slots=item["slots"]
            rows.append(f"{step} {fbits(step):x} {offsets[item['program']]:x} {item['insns']} {len(slots)} "+" ".join(map(str,slots)))
        (out/(name+".txt")).write_text("\n".join(rows)+"\n",encoding="ascii",newline="\n")
        save(out/(name+".json"),dict(launches=launches,expected=reference,mxu_advances=arm["mxu_advances"],
            matrix_operand_bytes=arm["matrix_operand_bytes"],issued_int8_macs=arm["issued_int8_macs"]))
    rep.update(checkpoint_sha256=trial["checkpoint_sha256"],isa_summary_sha256=sha(isa/"summary.json"),
               inputs={p.name:sha(p) for p in out.iterdir() if p.name!="summary.json"})


def run(a,out,rep):
    build=a.build.resolve();bundle=a.input.resolve()
    built=read(build/"summary.json");prepared=read(bundle/"summary.json");exe=build/"obj"/("V"+TOP)
    use_pager=built.get("kv_pager",False)
    check(built["status"]==prepared["status"]=="passed" and sha(exe)==built["executable_sha256"] and
          bool(a.map_input)==use_pager and built["rtl_sources"]==source_hashes(mask_files(sources(),build,built.get("masked_sw",False)),build),"Stale batch build or map selection")
    for name,h in prepared["inputs"].items():check(sha(bundle/name)==h,"Changed batch input "+name)
    try:os.link(bundle/"dram_0.bin",out/"dram_0.bin")
    except OSError:shutil.copyfile(bundle/"dram_0.bin",out/"dram_0.bin")
    shutil.copyfile(bundle/(a.arm+".txt"),out/"descriptors.txt")
    job=read(bundle/(a.arm+".json"));expect={(v["step"],v["slot"]):v for v in job["expected"]}
    options=[str(exe),"+dir="+str(out),"+boot","+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
    counters=[];numeric=[];physical=[];fast_reads=[];passed=False;frames=None
    rep.update(arm=a.arm,simulation_command=options,build_sha256=sha(build/"summary.json"),pack_sha256=sha(bundle/"summary.json"))
    if use_pager:
        from paged_frame_check import FrameTrial
        check(a.frame_gold is not None,"Supply the independent physical write replay")
        qualified=FrameTrial(a.map_input,a.frame_gold,prepared["checkpoint_sha256"])
        check(qualified.cfg["page_tokens"]==built["page_tokens"],"Wrong page size")
        if a.page_mode=="mapped":frames=qualified
        options+=["+mapdir="+str(a.map_input.resolve()),"+page_mode="+str(("raw","linear","mapped").index(a.page_mode)),
                  "+page_cache="+str(int(a.page_cache))]
        rep.update(mode=a.page_mode,page_cache=a.page_cache,sharing=qualified.cfg["share"],map_sha256=sha(a.map_input/"map.json"),
                   active_frame_bytes=qualified.cfg["active_bytes"],frame_golden_sha256=sha(a.frame_gold/"summary.json"))
    if a.trace_kv_writes:options.append("+kv_writes="+str(out/"kv-writes.txt"))
    save(out/"summary.json",rep)
    proc=subprocess.Popen(options,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        with (out/"simulation.log").open("w") as log:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith("BATCH_"):continue
                log.flush();words=line.split()
                if words[0]=="BATCH_CQ":
                    tag,*v=map(int,words[1:]);check(tag==len(counters)+1,"Out-of-order batch CQ")
                    counters.append(dict(zip(("device_service_cycles","npu_cycles","mxu_advances","read_beats","write_beats"),v,strict=True)))
                elif words[0]=="BATCH_PHYSICAL":
                    tag,*v=map(int,words[1:]);check(tag==len(physical)+1 and use_pager,"Wrong physical receipt")
                    physical.append(dict(zip(("read_beats","write_beats","kv_gather_reads","kv_validation_reads","kv_scatter_writes","kv_strobed_bytes"),v,strict=True)))
                elif words[0]=="BATCH_FAST":
                    tag,forward,zero=map(int,words[1:]);check(tag==len(fast_reads)+1,"Missing fast-read sample")
                    fast_reads.append(dict(forwarded=forward,padding=zero))
                elif words[0]=="BATCH_ROW":
                    tag,s=map(int,words[1:3]);src,dest=[int(w,16) for w in words[3:]]
                    launch=job["launches"][tag-1];i=launch["slots"].index(s);gold=expect[launch["step"],s]
                    check(src==fbits(launch["tokens"][i]) and dest==fbits(gold["token"]),"Wrong live feedback")
                    numeric.append(dict(tag=tag,slot=s,input=launch["tokens"][i],token=gold["token"]))
                elif words[0]=="BATCH_CHECK":
                    tag=int(words[1]);launch=job["launches"][tag-1]
                    if frames:frames.accept(out/f"frames-{tag}.bin",launch["slots"])
                    for s in launch["slots"]:
                        gold=expect[launch["step"],s];logits=out/f"logits-{s}.bin";slot=out/f"slot-{s}.bin"
                        contents=frames.slot(s,gold["position"]) if frames else slot.read_bytes()
                        check(logits.stat().st_size==151936*4 and sha(logits)==gold["logits"] and hashlib.sha256(contents).hexdigest()==gold["slot_sha256"],
                              f"Native logits or full KV differ at tag {tag} slot {s}")
                        check(extent_bytes(contents,gold["position"],dict(capacity=512,layers=28,head_dim=128,kv_heads=8))==
                              gold["effective_kv"],"Valid KV differs")
                        logits.unlink()
                        if not frames:slot.unlink()
                    if frames:(out/f"frames-{tag}.bin").unlink()
                    print(a.arm,tag,len(job["launches"]),counters[-1],flush=True)
                    proc.stdin.write("+");proc.stdin.flush()
                elif words[0]=="BATCH_RTL_PASS":passed=int(words[1])==len(job["launches"])
        check(proc.wait()==0 and passed and len(numeric)==len(expect),"Incomplete four-context run")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    total={k:sum(c[k] for c in counters) for k in counters[0]}
    check(total["mxu_advances"]==job["mxu_advances"],"RTL/ISA matrix advance count differs")
    rep.update(counters=counters,total=total,numeric=numeric,matrix_operand_bytes=job["matrix_operand_bytes"],
               issued_int8_macs=job["issued_int8_macs"])
    if a.trace_kv_writes:rep["kv_writes_sha256"]=sha(out/"kv-writes.txt")
    if use_pager:
        check(len(physical)==len(counters),"Missing physical DDR samples")
        rep["physical"]=physical
        if built.get("fast_reads"):
            check(len(fast_reads)==len(counters),"Missing native probe");rep["fast_reads"]=fast_reads
        if frames:rep["physical_frame_hashes"]=frames.hashes


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build");b.add_argument("--jobs",type=int,default=4);b.add_argument("--threads",type=int,default=1)
    b.add_argument("--kv-pager",action="store_true");b.add_argument("--page-tokens",choices=(4,16,64,256),type=int,default=16)
    b.add_argument("--register-map",action="store_true",help="Register the translated address before sector alignment")
    b.add_argument("--fast-reads",action="store_true",help="Forward same-channel unfragmented sectors and complete ordered all-padding reads locally")
    b.add_argument("--masked-sw",action="store_true",help="Submit QST gather byte enables directly to a byte-masked native target")
    b.add_argument("--lease-check",action="store_true",help="Enforce physical page ownership at map installation")
    f=sub.add_parser("pack");f.add_argument("--isa",type=Path,required=True)
    r=sub.add_parser("run");r.add_argument("--build",type=Path,required=True);r.add_argument("--input",type=Path,required=True)
    r.add_argument("--arm",choices=("serial","batch"),required=True)
    r.add_argument("--trace-kv-writes",action="store_true",help="Record the real matched write address, data and byte enables in KV slots")
    r.add_argument("--map-input",type=Path);r.add_argument("--frame-gold",type=Path)
    r.add_argument("--page-mode",choices=("raw","linear","mapped"),default="mapped")
    r.add_argument("--page-cache",action=argparse.BooleanOptionalAction,default=True)
    for s in (b,f,r):s.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);rep=manifest([Path(__file__)])
    rep.update(action=a.action,status="running",scope="four-context Worker tail, single physical NPU on native RTL")
    save(out/"summary.json",rep)
    try:
        if a.action=="build":
            rep.update(kv_pager=a.kv_pager,page_tokens=a.page_tokens,register_map=a.register_map,fast_reads=a.fast_reads,masked_sw=a.masked_sw,lease_check=a.lease_check)
            compile_sim(a,out,rep,TOP,mask_files(sources(),out,a.masked_sw,create=True),["-CFLAGS","-O3 -march=native","-GWITH_PAGER="+str(int(a.kv_pager)),
                "-GPAGE_TOKENS="+str(a.page_tokens),"-GREGISTER_MAP="+str(int(a.register_map)),"-GFAST_READS="+str(int(a.fast_reads)),
                "-GLEASE_CHECK="+str(int(a.lease_check))])
        else:{"pack":pack,"run":run}[a.action](a,out,rep)
        rep["status"]="passed"
    except BaseException as exc:
        rep.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",rep)


if __name__=="__main__":main()
