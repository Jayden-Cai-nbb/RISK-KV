"""Four resident native contexts: serial vs cross-workflow row batches, with runtime input and step.

The common checkpoint contains the complete independently-prefilled context of
each real Worker up to its last prompt token. Each arm computes its own greedy
tokens; a separate static one-row kernel supplies full-logit and KV references.
"""
import argparse
from bisect import bisect_right
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from zipfile import ZipFile

from common import MODEL, PROFILE, ROOT, manifest, read, save, sha
from n0_rtl import merged_planes
from w1_rtl import check, extent_bytes

sys.path.insert(0,str(ROOT/"vendor/openTPU"))
sys.path.append(str(ROOT/"tools"))
os.environ.setdefault("OPENBLAS_NUM_THREADS","1")
from opentpu import isa, quant
from opentpu.isasim import Config
from opentpu.llm import batch, qwen3
import numpy as np
from w1_program import w1_rows

ARCHIVE=ROOT/"evidence/v2/first-round/traces.zip"
INPUTS=("isa/W1/workload.jsonl","grounded/W2/workload.jsonl")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def corpus(members=INPUTS):
    result=[]
    with ZipFile(ARCHIVE) as z:
        for workflow,member in enumerate(members):
            data=z.read(member)
            ops=[json.loads(line) for line in data.splitlines()]
            workers=[x for x in ops[1:] if x["kind"]=="llm" and x["role"]=="Worker"]
            check(len(workers)==2,"Expected two genuine Worker inputs")
            for w in workers:
                result.append(dict(workflow=workflow,member=member,trace_sha256=digest(data),
                                   task=w["id"],tokens=w["input_ids"]))
    return result


def model_image(cfg,spec,n):
    return spec.image(cfg,512,n,4,lookup=True,embed_host=False,wformat="int8",head_format="int8")


def fresh(cfg,image):
    return SimpleNamespace(cfg=cfg,spec=image.spec,cap=image.cap,image=image,backend=qwen3.IsaBackend(cfg,[None]))


def relocate(fixture,cfg,spec):
    src=model_image(cfg,spec,2);dst=model_image(cfg,spec,4)
    lay=read(fixture/"layout.json")
    metadata=read(fixture/"summary.json")
    check(metadata["status"]=="passed" and sha(fixture/"dram_0.bin")==metadata["inputs"]["dram_0.bin"]
          and sha(MODEL/"config.json")==metadata["model"]["files"]["config.json"],"Changed native image or model")
    check(src.nbytes==lay["image_bytes"] and src.layer0==dst.layer0,"Incompatible I/O allocation")
    machine=fresh(cfg,dst)
    dram=machine.backend.machine.slices[0].dram.view("<u4")
    packed=np.memmap(fixture/"dram_0.bin",mode="r",dtype=">u4")
    def copy(a,b,n):
        check(not ((a|b|n)&3) and a+n<=src.nbytes and b+n<=dst.nbytes,"Invalid relocation range")
        for i in range(0,n,8<<20):
            words=min(8<<20,n-i)//4
            dram[(b+i)//4:(b+i)//4+words]=packed[(a+i)//4:(a+i)//4+words]
    copy(0,0,src.layer0)
    for l,kind in enumerate(src.lf):
        a,sa,ia,oa=src.loc[l];b,sb,ib,ob=dst.loc[l]
        s=a+sa*ia+oa;t=b+sb*ib+ob
        before=src.bofs[kind];after=dst.bofs[kind]
        check(all(before[k]==after[k] for k in before if k not in ("kv","kvs")) and
              s+before["kvs"][0][0]["k"]==lay["slots"][0][l][0],"Layer layout mismatch")
        copy(s,t,before["kvs"][0][0]["k"])
    delta=dst.head[0]-src.head[0]
    check(dst.nbytes-src.nbytes==delta and dst.head[1]-src.head[1]==delta and
          all(dst.lookup[k]-src.lookup[k]==delta for k in ("embed","amask","cos_t","sin_t","zmask")) and
          dst.lookup["gen"]["out"]-src.lookup["gen"]["out"]==delta,"Nonuniform immutable tail relocation")
    copy(src.head[0],dst.head[0],src.nbytes-src.head[0])
    # The old W1 reducer table is application data, separate from the model.
    dram[dst.lookup["gen"]["out"]//4:dst.lookup["gen"]["out"]//4+128]=0
    return machine


def image_file(path,machine,n,load=False):
    memory=machine.backend.machine.slices[0].dram.view("<u4")
    if load:
        check(path.stat().st_size==n,"Truncated batch checkpoint")
    with path.open("rb" if load else "xb") as f:
        for off in range(0,n,8<<20):
            words=min(n-off,8<<20)//4
            if load:
                memory[off//4:off//4+words]=np.frombuffer(f.read(words*4),dtype=">u4")
            else:
                f.write(memory[off//4:off//4+words].astype(">u4").tobytes())


def static_program(im,rows,tokens,emit=False):
    return w1_rows.trace(im.cfg,0,dict(model=im.descriptors(0),rows=rows,input_tokens=tokens,
                         emit=emit,slot=rows[0][0],message_index=None)).finish()


def ranges(im):
    table=[]
    for l,kind in enumerate(im.lf):
        a,s,i,o=im.loc[l];start=a+s*i+o
        fmt=im.mats_formats(kind);block=im.bofs[kind]
        for name,(n,k) in im.mats.items():
            lo=start+block[name][0]
            table.append((lo,lo+n*quant.row_bytes(k,fmt[name],im.cfg.D),l,name))
        for j,(data,_) in enumerate(block["wd"]):
            lo=start+data
            table.append((lo,lo+im.h_loc*quant.row_bytes(im.dchunks[fmt["wd"]],fmt["wd"],im.cfg.D),l,"wd"+str(j)))
        for slot in range(im.batch):
            for head in block["kvs"][slot]:
                for name in ("k","vt"):
                    lo=start+head[name]
                    table.append((lo,lo+im.cap*im.spec.head_dim,l,"kv_"+name))
    table.append((im.head[0],im.head[0]+im.v_loc*quant.row_bytes(im.spec.hidden,im.head_format,im.cfg.D),-1,"lm_head"))
    return sorted(table)


def observe_mm(machine):
    table=ranges(machine.image);starts=[t[0] for t in table]
    counters=defaultdict(lambda:[0,0,0,0])
    core=machine.backend.machine.slices[0];execute=core._mm
    def measured(ins):
        addr=(core.reg(ins.ra)+ins.w[0])&0xffffffff
        n,k=ins.w[3]&65535,(ins.w[3]>>16)&255
        m=(ins.w[5]>>16)&255
        j=bisect_right(starts,addr)-1
        check(j>=0 and addr+(n-1)*ins.w[4]+k*core.cfg.D<=table[j][1] and
              ((ins.flags>>isa.WF_SHIFT)&3)==isa.W8,"Unknown matrix/attention operand")
        _,_,l,kind=table[j]
        row=counters[(l,kind,n,k,m)]
        row[0]+=1;row[1]+=n*k*core.cfg.D;row[2]+=n*k*core.cfg.D*m;row[3]+=n*k*((m+core.cfg.MCOLS-1)//core.cfg.MCOLS)
        execute(ins)
    core._mm=measured
    return counters


def slot_hashes(machine,spans,positions):
    geo=dict(capacity=machine.cap,head_dim=machine.spec.head_dim,layers=machine.spec.layers,kv_heads=machine.spec.n_kv)
    out=[]
    for slot,parts in enumerate(spans):
        data=b"".join(machine.backend.read(0,a,n).tobytes() for a,n in parts)
        out.append((digest(data),extent_bytes(data,positions[slot],geo)))
    return out


def execute_arm(name,cfg,im,area,work,out,steps,spans):
    machine=fresh(cfg,im)
    image_file(out/"checkpoint.bin",machine,area["end"],load=True)
    counters=observe_mm(machine)
    ram=machine.backend.machine.slices[0].dram
    roots=[len(w["tokens"])-1 for w in work];positions=roots.copy()
    ready=list(range(4));tokens=[w["tokens"][-1] for w in work]
    launches=[];observations=[];cache={}
    for step in range(steps):
        if not ready:break
        dispatches=[ready.copy()] if name=="batch" else [[s] for s in ready]
        next_ready=[]
        for slots in dispatches:
            rows=[(s,positions[s]) for s in slots]
            if name=="reference":
                program=static_program(im,rows,[tokens[s] for s in slots],True)
            else:
                key=tuple(slots)
                if key not in cache:
                    span=min(steps,*(256-roots[s]%256 for s in slots))
                    check(step<span,"Trial would cross a bounded position span")
                    cache[key]=batch.compile_step(im,area,[(s,roots[s]) for s in slots],
                                                  [batch.GREEDY]*len(slots),256,span=span)[0]
                program=cache[key]
                machine.backend.write(0,area["tin"],np.asarray([tokens[s] for s in slots],dtype="<f4"))
                machine.backend.write(0,area["step"],np.asarray([step,step],dtype="<f4"))
            code=isa.assemble(program).astype("<u4").tobytes(); h=digest(code)
            check(len(code)//4<=cfg.IMEM_WORDS,"Batch kernel exceeds actual IMEM")
            asset=out/"programs"/(h+".bin")
            if not asset.exists():asset.write_bytes(code)
            before=slot_hashes(machine,spans,positions)
            machine.backend.run([program])
            launches.append(dict(step=step,slots=slots,positions=[p for _,p in rows],tokens=[tokens[s] for s in slots],
                                 program=h,insns=len(code)//32))
            for i,s in enumerate(slots):
                addr=(im.lookup["gen"]["out"]+4*s) if name=="reference" else area["tout"]+i*4
                token=struct.unpack_from("<f",ram,addr)[0]
                at=im.io["logits"]+(0 if name=="reference" else s)*im.spec.vocab*4
                logits=ram[at:at+4*im.spec.vocab].view("<f4")
                check(np.isfinite(logits).all() and token==int(np.argmax(logits)),"Incorrect device greedy result")
                tokens[s]=int(token);positions[s]+=1
                hlog=digest(logits)
                blob=out/"numeric"/(hlog+".f32le")
                if not blob.exists():blob.write_bytes(logits.tobytes())
                observations.append(dict(step=step,slot=s,token=int(token),position=positions[s],logits=hlog))
                if token not in im.spec.eos:next_ready.append(s)
            after=slot_hashes(machine,spans,positions)
            check(all(before[s]==after[s] for s in range(4) if s not in slots),"An inactive context was modified")
            for item in observations[-len(slots):]:
                item["slot_sha256"],item["effective_kv"]=after[item["slot"]]
        ready=next_ready
    op_rows=[dict(layer=l,operand=kind,n=n,k_blocks=k,m=m,issued=v[0],payload_bytes=v[1],issued_int8_macs=v[2],
                  mxu_advances=v[3]) for (l,kind,n,k,m),v in sorted(counters.items())]
    save(out/(name+"-ops.json"),op_rows)
    return dict(observations=observations,launches=launches,
                matrix_operand_bytes=sum(r["payload_bytes"] for r in op_rows if not r["operand"].startswith("kv_")),
                issued_int8_macs=sum(r["issued_int8_macs"] for r in op_rows),mxu_advances=sum(r["mxu_advances"] for r in op_rows))


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--fixture",type=Path,required=True)
    p.add_argument("--members",nargs=2,default=INPUTS,help="Two frozen AgentTrace JSONL members from the corpus archive")
    p.add_argument("--output",type=Path,required=True);p.add_argument("--steps",type=int,default=2)
    args=p.parse_args();out=args.output.resolve();out.mkdir(parents=True,exist_ok=False);(out/"programs").mkdir();(out/"numeric").mkdir()
    report=manifest([Path(__file__).resolve(),PROFILE,ARCHIVE,ROOT/"vendor/openTPU/opentpu/llm/batch.py"])
    report.update(status="running",scope="native ISA: two recorded Worker pairs, last prompt token and live greedy decode",
                  members=list(args.members),arms={})
    save(out/"summary.json",report)
    try:
        check(args.members[0]!=args.members[1],"Held workflows must have independent identities")
        work=corpus(args.members);cfg=Config(**read(PROFILE)["architecture"]);spec=qwen3.Spec.from_hf(MODEL)
        check(1<=args.steps<=min(256-(len(w["tokens"])-1)%256 for w in work),"Steps outside one attention/VT tile")
        machine=relocate(args.fixture,cfg,spec);im=machine.image
        spans=[merged_planes(machine,s) for s in range(4)]
        area=batch.alloc(im,cfg,4,(im.nbytes+4095)//4096*4096);area["keep_logits"]=True
        check(area["end"]<=cfg.DRAM_BYTES,"Four contexts exceed memory budget")
        batch.build([machine.backend.machine.slices[0].dram],area,spec,cfg)
        for s,w in enumerate(work):
            ids=w["tokens"][:-1]
            for pos in range(0,len(ids),4):
                part=ids[pos:pos+4]
                machine.backend.run([static_program(im,[(s,pos+j) for j in range(len(part))],part)])
            print("warm",s,len(ids),flush=True)
        image_file(out/"checkpoint.bin",machine,area["end"]);del machine
        save(out/"requests.json",work);save(out/"layout.json",dict(area=area,slots=spans,logits=im.io["logits"],
            vocab=spec.vocab,capacity=im.cap,image_bytes=im.nbytes,head=im.head))
        report.update(checkpoint_sha256=sha(out/"checkpoint.bin"),input_sha256=sha(out/"requests.json"),
                      model=read(args.fixture/"summary.json")["model"],fixture_sha256=sha(args.fixture/"summary.json"))
        for name in ("reference","serial","batch"):
            a=execute_arm(name,cfg,im,area,work,out,args.steps,spans);report["arms"][name]=a;save(out/"summary.json",report)
            original={c["id"]:c for c in read(ROOT/"evidence/v2/first-round/measurements.json")["prefix_trial"]["cold"]}
            for row in a["observations"]:
                call=original.get(work[row["slot"]]["task"])
                if call:
                    j=row["step"]
                    check(row["logits"]==call["logits_sha256"][j] and row["effective_kv"]==call["valid_kv_sha256"][j],
                          "W1 output differs from the original cold model")
            if name!="reference":
                check(a["observations"]==report["arms"]["reference"]["observations"],name+" disagrees with static reference")
            print(name,len(a["launches"]),a["matrix_operand_bytes"],flush=True)
        serial,group=[report["arms"][n] for n in ("serial","batch")]
        check(serial["issued_int8_macs"]==group["issued_int8_macs"],"Changed actual matrix work")
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",report)


if __name__=="__main__": main()
