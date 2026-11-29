"""Compare native admission/scale scheduling on the real, four-token W1 layer-zero projections."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from common import PROFILE, ROOT, manifest, read, save, sha
from n0_rtl import compile_sim, rtl_sources, swap_words
from native_study import adapter,backing,scale_queue
from rtl_report import write_csv
from w1_rtl import check

TOP="tb_qkv_path"
FIELDS=("cycles","run","advances","chunk_wait","scale_wait","b_denied","one_full","peer_b_empty","peer_no_command",
        "peer_served_other","max_a0","max_a1","max_b0","max_b1","read_beats","write_beats")
CASES={"nominal":(8,10,10,0),"zero_stall":(8,0,0,0),"long_read":(32,10,10,0),"asymmetric":(8,5,55,24)}
# Logical A credit, B credit, A prefetch length, targeted A credit, independent B fork, read reordering.
VARIANTS={**{f"d{d}":(d,d,32,0,0,0) for d in (4,8,16,32,64)},
          "a8_b32":(8,32,32,0,0,0),"a32_b16":(32,16,32,0,0,0),"target_a":(16,16,32,1,0,0),
          "fork_budget16":(16,12,32,0,1,0),"fork16":(16,16,32,0,1,0),
          "prefetch8":(16,16,8,0,0,0),"prefetch16":(16,16,16,0,0,0),"reorder":(16,16,32,0,0,1)}


def prepare(a,out,r):
    sys.path.insert(0,str(ROOT/"vendor/openTPU"))
    import numpy as np
    from opentpu import isa
    from opentpu.isasim import Config,Machine
    base=a.fixture.resolve()
    old=read(ROOT/"evidence/v2/w1-restore-ablation/summary.json")
    check(sha(base/"dram_0.bin")==old["packed_image_sha256"],"Changed full W1 image")
    c=next(v for v in read(base/"restore/commands.json") if v["op"]=="compute")
    src=base/"programs"/(c["program"]+".bin")
    check(sha(src)==c["program"] and c["count"]==4 and c["position"]==0,"Wrong W1 program")
    prog=[isa.Instr.decode(row) for row in np.fromfile(src,dtype="<u4").reshape(-1,8)]
    first=[i for i,x in enumerate(prog) if x.op==isa.MM][:3]
    check(first==[14,15,16] and prog[7].op==isa.LOOP and prog[7].w[1]==28,"Unexpected QKV program")
    code=[x for i,x in enumerate(prog[:first[-1]+1]) if i!=7]
    full=Machine(Config(**read(PROFILE)["architecture"]),[[]],[None])
    packed=np.zeros(16<<20,np.uint8);orig=full.slices[0].dram
    src_mem=np.memmap(base/"dram_0.bin",mode="r",dtype=">u4")
    packed[:8<<20]=src_mem[:(8<<20)//4].astype("<u4").view(np.uint8);orig[:8<<20]=packed[:8<<20]
    compact=deepcopy(code);relocations=[]
    for index,ins in enumerate(compact):
        if ins.op!=isa.LD or ins.w[0]<8<<20:continue
        addr=ins.w[0];n=ins.w[2]*4;page=(8<<20)+len(relocations)*0x20000
        if (addr>>16).bit_count()%2!=(page>>16).bit_count()%2:page+=0x10000
        at=page+(addr&0xffff)
        check((addr&0xffff)+n<=65536 and at+n<=10<<20,"Relocated load overlaps another region")
        data=src_mem[addr//4:(addr+n)//4].astype("<u4").view(np.uint8)
        packed[at:at+n]=data;orig[addr:addr+n]=data;ins.w[0]=at
        relocations.append(dict(instruction=index,original=addr,reduced=at,bytes=n))
    check(len(relocations)==6,"Unexpected input tensors")
    out_addr=12<<20;pos=out_addr;stores=[isa.bar()];mac=advances=0
    for ix in first:
        ins=prog[ix];n=ins.w[3]&65535;k=(ins.w[3]>>16)&255;m=(ins.w[5]>>16)&255
        check(m==4 and k==8 and ins.w[0]+n*ins.w[4]<8<<20 and ins.w[1]+n*ins.w[6]<8<<20,"Changed projection shape")
        advances+=n*k;mac+=n*k*128*m
        for i in range(m):
            stores.append(isa.st(pos,ins.w[2]+i*(ins.w[5]&65535),n));pos+=n*4
    stores.extend([isa.bar(),isa.halt()]);code+=stores;compact+=stores
    full.load([code]).run();gold=orig[out_addr:pos].tobytes();del full,orig
    local=Machine(Config(**(read(PROFILE)["architecture"]|{"DRAM_BYTES":len(packed)})),[compact],[None])
    local.slices[0].dram[:]=packed;local.run();vals=local.slices[0].dram[out_addr:pos].view("<f4")
    check(vals.tobytes()==gold and np.isfinite(vals).all() and np.any(vals!=0),"Compaction changed real Q/K/V outputs")
    at=10<<20;binary=isa.assemble(compact).astype("<u4").tobytes();packed[at:at+len(binary)]=np.frombuffer(binary,np.uint8)
    (out/"dram_0.bin").write_bytes(swap_words(packed.tobytes()))
    (out/"program.txt").write_text(f"{at:x} {at+(len(binary)+127)//128*128:x} {len(compact)} {out_addr:x} {len(gold)//4}\n",
                                   encoding="ascii",newline="\n")
    (out/"gold.f32le").write_bytes(gold)
    r.update(original_program=sha(src),native_image_sha256=old["packed_image_sha256"],effective_program_sha256=hashlib.sha256(binary).hexdigest(),
             moves=relocations,int8_macs=mac,mxu_advances=advances,input_hashes={n:sha(out/n) for n in ("dram_0.bin","gold.f32le","program.txt")})


def build(a,out,r):
    files=[p for p in rtl_sources() if p.name not in ("tb_n0_rtl.sv","n0_verdict.cpp")]
    flags=["-CFLAGS","-O3 -march=native"];r["frozen"]=a.frozen
    if a.frozen:flags.append("+define+RKV_STUDY_ORIGINAL")
    else:
        stage=out/"generated";stage.mkdir()
        for name,transform in (("otpu_native_dram.sv",adapter),("otpu_native_mem.sv",backing)):
            src,=[p for p in files if p.name==name]
            dst=stage/name;dst.write_text(transform(src),encoding="utf-8",newline="\n")
            files[files.index(src)]=dst
        files.append(ROOT/"rtl/v2/rkv_b_fork.sv")
        if a.scale_queue:
            src,=[p for p in files if p.name=="otpu_slice.sv"]
            dst=stage/src.name;dst.write_text(scale_queue(src),encoding="utf8",newline="\n")
            files[files.index(src)]=dst;files.append(ROOT/"rtl/v2/rkv_scale_queue.sv")
            flags.append("+define+RKV_SCALE_QUEUE")
    check(not (a.scale_queue and a.frozen),"Scale queue requires the diagnostic slice")
    r["scale_queue"]=a.scale_queue
    compile_sim(a,out,r,TOP,[*files,ROOT/f"tb/v2/{TOP}.sv"],flags)


def sweep(a,out,r):
    package=a.input.resolve();build_dir=a.build.resolve();p=read(package/"summary.json");b=read(build_dir/"summary.json")
    exe=build_dir/"obj"/("V"+TOP)
    check(p["status"]==b["status"]=="passed" and sha(exe)==b["executable_sha256"] and
          all(sha(package/n)==h for n,h in p["input_hashes"].items()),"Unqualified QKV fixture or executable")
    r.update(build_sha256=sha(build_dir/"summary.json"),input_sha256=sha(package/"summary.json"),jobs=a.jobs,seed=7440)
    check(bool(b.get("scale_queue"))==(a.scale_slots is not None),"Choose a matching scale queue build")
    if a.scale_slots is not None:r["scale_slots"]=a.scale_slots
    def one(pair):
        mem,variant=pair;lat,s0,s1,late=CASES[mem];qa,qb,apf,credit,fork,reorder=VARIANTS[variant]
        run=out/(mem+"-"+variant);run.mkdir()
        for n in ("dram_0.bin","program.txt"):
            try:os.link(package/n,run/n)
            except OSError:shutil.copyfile(package/n,run/n)
        flags=[f"+qa={qa}",f"+qb={qb}",f"+apf={apf}",f"+credit={credit}",f"+fork={fork}",f"+reorder={reorder}",
               f"+axi_lat={lat}",f"+stall0={s0}",f"+stall1={s1}",f"+late1={late}","+axi_seed=7440","+axi_stall=10",
               "+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
        if a.scale_slots is not None:flags.append(f"+scale_slots={a.scale_slots}")
        with (run/"simulation.log").open("w") as log:
            subprocess.run([str(exe),"+dir="+str(run),"+boot",*flags],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=150)
        lines=(run/"simulation.log").read_text().splitlines()
        rec,=[l for l in lines if l.startswith("QKV_RESULT ")];row=dict(zip(FIELDS,map(int,rec.split()[1:]),strict=True))
        if a.scale_slots is not None:
            marker,=[l for l in lines if l.startswith("QKV_SCALE ")]
            extra=dict(zip(("scale_capacity","max_scale_queued","scale_enqueues","scale_dequeues","issuer_a_only_blocked",
                            "issuer_a_b_blocked","scale_bus_backpressure"),map(int,marker.split()[1:]),strict=True))
            check(extra["scale_capacity"]==a.scale_slots and 0<extra["max_scale_queued"]<=a.scale_slots and
                  extra["scale_enqueues"]==extra["scale_dequeues"]>0,"Scale read pending at command retirement")
            row.update(extra)
        hist=[list(map(int,l.split()[2:])) for l in lines if l.startswith("QKV_OCC ")]
        check(sha(run/"result.f32le")==p["input_hashes"]["gold.f32le"] and row["advances"]==p["mxu_advances"] and
              len(hist)==2 and all(len(x)==65 and sum(x)==row["run"] for x in hist),"Changed projections or queue occupancy")
        return dict(memory=mem,variant=variant,qa=qa,qb=qb,apf=apf,credit=credit,fork=fork,reorder=reorder,
                    latency=lat,stall0=s0,stall1=s1,extra_latency1=late,**row,numeric_sha256=sha(run/"result.f32le"))
    memory=a.memory or list(CASES);variants=a.variant or list(VARIANTS)
    if b.get("frozen"):check(memory==["nominal"] and variants==["d16"],"Unmodified control supports nominal QD16 in this sweep")
    with ThreadPoolExecutor(max_workers=a.jobs) as pool:
        rows=list(pool.map(one,[(m,v) for m in memory for v in variants]))
    write_csv(out/"cases.csv",rows)
    r.update(cases=len(rows),results=rows)
    for m in memory:
        group=[x for x in rows if x["memory"]==m];best=min(group,key=lambda x:x["cycles"])
        print(m,next((x["cycles"] for x in group if x["variant"]=="d16"),None),best["variant"],best["cycles"])


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__);s=cli.add_subparsers(dest="action",required=True)
    p=s.add_parser("prepare");p.add_argument("--fixture",type=Path,required=True)
    b=s.add_parser("build");b.add_argument("--threads",type=int,default=1);b.add_argument("--frozen",action="store_true")
    b.add_argument("--scale-queue",action="store_true")
    v=s.add_parser("sweep")
    v.add_argument("--memory",choices=CASES,action="append");v.add_argument("--variant",choices=VARIANTS,action="append")
    v.add_argument("--scale-slots",type=int,choices=(1,4))
    for n in ("build","input"):v.add_argument("--"+n,type=Path,required=True)
    for c in (b,v):c.add_argument("--jobs",type=int,default=4)
    for c in (b,v,p):c.add_argument("--output",type=Path,required=True)
    a=cli.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__),ROOT/"tools/v2/native_study.py",ROOT/"vendor/openTPU/rtl/mem/otpu_native_dram.sv",
                ROOT/"vendor/openTPU/sim/verilator/otpu_native_mem.sv"]);r.update(action=a.action,status="running")
    save(out/"summary.json",r)
    try:{"prepare":prepare,"build":build,"sweep":sweep}[a.action](a,out,r);r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
