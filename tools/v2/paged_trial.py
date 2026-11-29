"""Use real Qwen Worker checkpoints and the unmodified native programs to check paged attention."""
import argparse
import hashlib
from pathlib import Path
import struct

from w1_fixture import common_prefix
from agent_batch_trial import MODEL, PROFILE, Config, corpus, fresh, image_file, isa, model_image, np, observe_mm, qwen3
from common import ROOT, manifest, read, save, sha
from paged_kv import KVPages, MappedMemory
from w1_rtl import check, extent_bytes


def seed_pages(layout,requests,linear,page_tokens,share):
    pages=KVPages(layout["slots"],page_tokens);seq=0;shared=[];prompts=[w["tokens"][:-1] for w in requests]
    for s,prompt in enumerate(prompts):
        pages.open(s)
        n,peer=max(((common_prefix(prompt,t),i) for i,t in enumerate(prompts[:s])),default=(0,0))
        if not share:n=0
        if n:pages.share(s,peer,n)
        shared.append(dict(slot=s,source=peer if n else None,tokens=n))
        if n<len(prompt):
            seq+=1;key=pages.begin(s,len(prompt)-n,seq)
            pages.seed(linear,s,n,len(prompt));pages.retire(key)
        baseline=b"".join(linear[at:at+size].tobytes() for at,size in layout["slots"][s])
        check(pages.slot_image(s)==baseline,"Physical page packing differs from native seed for slot "+str(s))
    return pages,seq,shared,prompts


def trial(a,out,observer=None):
    capture=a.isa.resolve();r=read(capture/"summary.json");layout=read(capture/"layout.json");requests=corpus()
    check(r["status"]=="passed" and sha(capture/"checkpoint.bin")==r["checkpoint_sha256"] and
          requests==read(capture/"requests.json"),"Changed four-slot native inputs")
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),4)
    machine=fresh(cfg,im);area=layout["area"];image_file(capture/"checkpoint.bin",machine,area["end"],load=True)
    core=machine.backend.machine.slices[0];linear=core.dram
    pages,seq,shared,prompts=seed_pages(layout,requests,linear,a.page_tokens,a.share)
    # Wipe the original virtual KV storage before the actual two-step run. A bypassed
    # access can no longer obtain correct context data from the old contiguous slots.
    for parts in layout["slots"]:
        for at,n in parts:linear[at:at+n]=0
    core.dram=MappedMemory(linear,pages)
    counters=observe_mm(machine)
    if observer:observer.attach(pages)
    seeds=dict(pages.metrics);pages.metrics.clear()
    gold={(o["step"],o["slot"]):o for o in r["arms"]["reference"]["observations"]}
    observations=[];tokens=[w["tokens"][-1] for w in requests]
    geo=dict(capacity=512,head_dim=128,layers=28,kv_heads=8)
    arm=getattr(a,"arm","batch")
    for launch in r["arms"][arm]["launches"]:
        step=launch["step"];slots=launch["slots"];leases=[]
        for s in slots:
            seq+=1;leases.append(pages.begin(s,1,seq))
        check([tokens[s] for s in slots]==launch["tokens"],"Previous model output changed")
        machine.backend.write(0,area["tin"],np.asarray([tokens[s] for s in slots],dtype="<f4"))
        machine.backend.write(0,area["step"],np.asarray([step,step],dtype="<f4"))
        src=capture/"programs"/(launch["program"]+".bin");check(sha(src)==launch["program"],"Changed decode kernel")
        code=[isa.Instr.decode(words) for words in np.fromfile(src,dtype="<u4").reshape(-1,8)]
        if observer:observer.step=step
        machine.backend.run([code])
        for key in leases:pages.retire(key)
        for i,s in enumerate(slots):
            row=gold[step,s]
            data=machine.backend.read(0,layout["logits"]+s*layout["vocab"]*4,layout["vocab"]*4)
            token,=struct.unpack("<f",machine.backend.read(0,area["tout"]+i*4,4).tobytes())
            slot=pages.slot_image(s)
            check(token==row["token"] and hashlib.sha256(data).hexdigest()==row["logits"] and
                  hashlib.sha256(slot).hexdigest()==row["slot_sha256"] and
                  extent_bytes(slot,pages.length[s],geo)==row["effective_kv"],f"Paged kernel differs for {s=} {step=}")
            tokens[s]=int(token);observations.append(row)
    check(all(not linear[at:at+n].any() for parts in layout["slots"] for at,n in parts),"Model wrote to the old virtual slots")
    if observer:observer.finish(pages,spans=layout["slots"])
    occupied=int(np.count_nonzero(pages.refs));references=int(pages.refs.sum())
    metrics=dict(pages.metrics)
    matrix_bytes=sum(v[1] for k,v in counters.items() if not k[1].startswith("kv_"));macs=sum(v[2] for v in counters.values())
    check(matrix_bytes==r["arms"][arm]["matrix_operand_bytes"] and macs==r["arms"][arm]["issued_int8_macs"],
          "Page mapping or scheduling changed the executed numerical work")
    check((metrics.get("shared_read_bytes",0)>0)==bool(a.share and references>occupied),"Unexpected shared read accounting")
    # Race a real private-tail append with a stale response. Generation two cannot
    # acquire a slot or a frame while the first generation still has a pinned work item.
    seq+=1;key=pages.begin(0,1,seq)
    virtual=layout["slots"][0][0][0]+pages.length[0]*pages.dim
    region=pages.region(virtual,virtual+1)
    ticket=pages.issue(key,region,np.array([virtual]),np.array([0xa5],np.uint8))
    pages.cancel(key);before=pages.maps[0].copy()
    for action in (lambda:pages.close(0),lambda:pages.open(0),lambda:pages.retire((0,key[1]+1,seq)),
                   lambda:pages.share(1,0,1),lambda:pages.retire(key),lambda:pages.issue(key,region,np.array([virtual]))):
        try:action()
        except ValueError:pass
        else:raise ValueError("Premature reuse or stale completion accepted")
    check(np.array_equal(before,pages.maps[0]),"Stale event changed page table")
    pidx,at,_,_=pages._indices(region,np.array([virtual]))
    check(pages.data[pidx,at][0]==0 and pages.debt[key]==1,"Delayed store applied before retirement")
    pages.complete(ticket)
    check(pages.data[pidx,at][0]==0xa5 and pages.debt[key]==0,"Delayed physical store was lost")
    pages.retire(key)
    check(pages.open(0)==2 and pages.length[0]==0 and all(pages.maps[0]<0),"Incorrect recycled slot")
    check(hashlib.sha256(pages.slot_image(1)).hexdigest()==gold[1,1]["slot_sha256"],"Cancellation damaged shared peer")
    return dict(page_tokens=a.page_tokens,sharing=a.share,arm=arm,matrix_operand_bytes=matrix_bytes,issued_int8_macs=macs,
                shared_prefixes=shared,checkpoint_sha256=r["checkpoint_sha256"],
                occupied_pages=occupied,logical_page_references=references,physical_kv_bytes=occupied*pages.page_bytes,
                mapped_logical_bytes=references*pages.page_bytes,contiguous_slot_bytes=sum(n for ps in layout["slots"] for _,n in ps),
                seed=seeds,access=metrics,observations=observations,stale_or_premature_requests_rejected=6,
                delayed_writes_retired_after_cancel=1)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--page-tokens",type=int,required=True)
    p.add_argument("--share",action=argparse.BooleanOptionalAction,default=True)
    p.add_argument("--arm",choices=("serial","batch"),default="batch")
    p.add_argument("--isa",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__),ROOT/"tools/v2/paged_kv.py",ROOT/"vendor/openTPU/opentpu/isasim.py"])
    try:
        r.update(status="running",scope="ISA paged attention and COW; page spans and logical bytes, no DDR timing")
        save(out/"summary.json",r);result=trial(a,out);r.update(status="passed",**result)
        print(r["physical_kv_bytes"],r["access"],flush=True)
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
