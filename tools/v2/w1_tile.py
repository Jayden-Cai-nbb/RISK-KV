"""Deploy W1 four-row and eight-row plans on one identical immutable native image and prove all checkpoints."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from zipfile import ZipFile

from common import ROOT,manifest,read,save,sha
from n0_rtl import swap_words
from w1_rtl import check,extent_bytes


def link(src,dst):
    try:os.link(src,dst)
    except OSError:shutil.copyfile(src,dst)


def eight_program(im,calls,call,slot,pos):
    from opentpu import isa
    from opentpu.llm.qwen3 import OutTokens
    from w1_fixture import REDUCER_TABLE
    from w1_program import w1_rows
    tokens=OutTokens(REDUCER_TABLE) if call==2 else calls[call]["prompt"][pos:pos+8]
    builder=w1_rows.trace(im.cfg,0,dict(model=im.descriptors(0),rows=[(slot,pos+j) for j in range(8)],
                          input_tokens=tokens,emit=False,slot=slot,message_index=None))
    data=isa.assemble(builder.finish()).astype("<u4").tobytes()
    check(len(data)//4<=im.cfg.IMEM_WORDS and not builder.run_args,"Eight-row native program exceeds deployment bounds")
    return data


def compiler_check(a,out,r):
    from agent_batch_trial import MODEL,PROFILE,Config,model_image,qwen3
    from opentpu.compiler import CompileError
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),2)
    calls=read(a.fixture/"restore/calls.json");plan=read(a.check_existing/"paired-plan.json")
    try:
        qwen3.qwen3_rows.trace(cfg,0,dict(m=im.descriptors(0),rows=[(0,p) for p in range(8)],
                              tokens=calls[0]["prompt"][:8],logit_rows=[],block=256)).finish()
    except CompileError as exc:
        check("TMEM exhausted" in str(exc),"Unexpected baseline rejection");r["unmodified_diagnostic"]=str(exc)
    else:raise ValueError("Unmodified baseline no longer exhibits the documented allocator limit")
    for item in plan["merged"]:
        data=eight_program(im,calls,item["call"],item["slot"],item["position"])
        check(hashlib.sha256(data).hexdigest()==item["program"],"Opt-in wide kernel differs from measured binary")
    r["verified_eight_row_binaries"]=len(plan["merged"]);r["plan_sha256"]=sha(a.check_existing/"paired-plan.json")


def prepare(a,out,r):
    from agent_batch_trial import MODEL,PROFILE,Config,fresh,image_file,isa,model_image,np,qwen3
    fixture=a.fixture.resolve();old=read(fixture/"summary.json");geo=read(fixture/"layout.json");arena=read(fixture/"arena.json")
    artifact=ROOT/"evidence/v2/w1-restore-ablation";prior=read(artifact/"summary.json")
    check(sha(fixture/"dram_0.bin")==old["inputs"]["dram_0.bin"]==prior["packed_image_sha256"] and
          sha(artifact/"raw.zip")==prior["artifacts"]["raw.zip"],"Wrong W1 baseline")
    with ZipFile(artifact/"raw.zip") as z:base_job=json.loads(z.read("runs/7440-auto/summary.json"))
    expected={cmd["tag"]:cmd for cmd in base_job["commands"] if "slot_sha256" in cmd}
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),2)
    original=read(fixture/"restore/commands.json");calls=read(fixture/"restore/calls.json")
    check(len(original)==72 and [c["matched"] for c in calls]==[0,49,14],"Different prefix policy or workflow")
    programs=out/"programs";programs.mkdir()
    for src in sorted((fixture/"programs").glob("*.bin")):link(src,programs/src.name)
    def can_merge(row):
        return row["op"]=="compute" and not row["emit"] and not row["decode"] and row["count"]==4
    tile8=[];i=0;new={};trace=[];old_tags=[]
    while i<len(original):
        row=dict(original[i]);last=row["tag"]
        if i+1<len(original) and can_merge(row) and can_merge(original[i+1]):
            nxt=original[i+1];s=row["slot"];pos=row["position"];call=row["call"]
            if (nxt["call"],nxt["slot"],nxt["gen"],nxt["position"])==(call,s,row["gen"],pos+4):
                data=eight_program(im,calls,call,s,pos);h=hashlib.sha256(data).hexdigest()
                new[h]=data;row.update(program=h,count=8);i+=1;last=nxt["tag"]
                trace.append(dict(call=call,slot=s,position=pos,original=[last-1,last],program=h))
        row["tag"]=len(tile8)+1;tile8.append(row);old_tags.append(last);i+=1
    check(len(trace)>0 and sum(c["count"] for c in tile8 if c["op"]=="compute" and not c["decode"])==250,"Changed prefill work")
    image=out/"dram_0.bin";shutil.copyfile(fixture/"dram_0.bin",image);arena["addresses"]=dict(arena["addresses"])
    with image.open("ab") as stream:
        for h,data in sorted(new.items()):
            check(h not in arena["addresses"],"Unexpected aliased four/eight-row binary")
            stream.write(bytes(-stream.tell()%128));arena["addresses"][h]=stream.tell();stream.write(swap_words(data))
            (programs/(h+".bin")).write_bytes(data)
        stream.write(bytes(-stream.tell()%128));arena["limit"]=stream.tell()
    check(arena["limit"]<=cfg.DRAM_BYTES,"Image exceeds native memory");save(out/"arena.json",arena)
    m=fresh(cfg,im);image_file(image,m,image.stat().st_size,load=True)
    spans=geo["slots"];size=geo["layers"]*geo["layer_bytes"]
    def bytes_at(slot):return b"".join(m.backend.read(0,at,n).tobytes() for at,n in spans[slot])
    def write_at(slot,data):
        p=0
        for at,n in spans[slot]:m.backend.write(0,at,np.frombuffer(data,dtype=np.uint8,count=n,offset=p));p+=n
    verified=[]
    for row,source_tag in zip(tile8,old_tags,strict=True):
        s=row["slot"];op=row["op"]
        if op=="scrub":write_at(s,bytes(size))
        elif op=="restore":
            check(not any(bytes_at(s)),"Dirty restore destination")
            dest=bytearray(size);valid=extent_bytes(bytes_at(1-s),row["count"],geo,dest)
            check(valid==row["restored_kv_sha256"],"Changed restore prefix");write_at(s,dest)
        elif op=="compute":
            prog=[isa.Instr.decode(w) for w in np.fromfile(programs/(row["program"]+".bin"),dtype="<u4").reshape(-1,8)]
            m.backend.run([prog])
        if source_tag in expected:
            ref=expected[source_tag];slot_hashes=[hashlib.sha256(bytes_at(x)).hexdigest() for x in range(2)]
            check(slot_hashes==ref["slot_sha256"],f"Both-slot image differs at original tag {source_tag}")
            v=dict(tag=row["tag"],source_tag=source_tag,slot_sha256=slot_hashes)
            if row.get("emit"):
                logits=m.backend.read(0,row["logits_addr"],im.spec.vocab*4)
                token,=m.backend.read(0,geo["feedback"]+s*4,4).view("<f4")
                check(np.argmax(logits.view("<f4"))==token==row["output_id"] and hashlib.sha256(logits).hexdigest()==ref["logits_sha256"],
                      "Changed W1 logits or greedy output")
                v["logits_sha256"]=ref["logits_sha256"]
            verified.append(v)
    check(len(verified)==9,"Lost W1 checkpoint")
    save(out/"paired-plan.json",dict(merged=trace,verified=verified,source_tags=old_tags))
    digest=sha(image)
    for name,plan in (("tile4",original),("tile8",tile8)):
        folder=out/name;folder.mkdir();(folder/"restore").mkdir();(folder/"programs").mkdir()
        link(image,folder/"dram_0.bin");link(out/"arena.json",folder/"arena.json")
        for n in ("layout.json","workload.jsonl","restore/calls.json"):link(fixture/n,folder/n)
        for f in programs.iterdir():link(f,folder/"programs"/f.name)
        save(folder/"restore/commands.json",plan)
        names=("layout.json","workload.jsonl","arena.json","restore/calls.json","restore/commands.json")
        rec={k:old[k] for k in ("model","trace_sha256","initial_ddr_sha256","model_answer")}
        rec.update(status="passed",shared_image_sha256=digest,original_fixture_sha256=sha(fixture/"summary.json"),
                   inputs={n:sha(folder/n) for n in names}|{"dram_0.bin":digest})
        save(folder/"summary.json",rec)
    r.update(shared_image_sha256=digest,checkpoint_pairs=len(verified),merged_pairs=len(trace),original_commands=len(original),
             candidate_commands=len(tile8),paired_plan_sha256=sha(out/"paired-plan.json"));print(r["merged_pairs"],len(tile8),digest)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--fixture",type=Path,required=True)
    p.add_argument("--check-existing",type=Path,help="Recompile all measured eight-row kernels and verify default compatibility")
    p.add_argument("--output",type=Path,required=True);a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__),ROOT/"tools/v2/w1_program.py",ROOT/"vendor/openTPU/opentpu/llm/qwen3.py"])
    try:r["status"]="running";save(out/"summary.json",r);(compiler_check if a.check_existing else prepare)(a,out,r);r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
