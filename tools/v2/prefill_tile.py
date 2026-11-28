"""Compare two four-row prefills with one eight-row prefill on actual W1 tokens and VU440 TMEM."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil

from common import ROOT, manifest, read, save, sha
from n0_rtl import swap_words
from w1_rtl import check


def prepare(a,out,report):
    from agent_batch_trial import Config,MODEL,PROFILE,fresh,image_file,isa,model_image,np,observe_mm,qwen3,static_program
    fixture=a.fixture.resolve();source=fixture/"dram_0.bin";geometry=read(fixture/"layout.json")
    check(sha(source)==read(ROOT/"evidence/v2/w1-restore-ablation/summary.json")["packed_image_sha256"],"Wrong W1 memory")
    calls=read(fixture/"restore/calls.json")
    import json
    trace=[json.loads(l) for l in (fixture/"workload.jsonl").read_text(encoding="utf8").splitlines()]
    original=next(r for r in trace if r.get("id")==calls[0]["id"])
    ids=original["input_ids"][:9];cfg=Config(**read(PROFILE)["architecture"])
    im=model_image(cfg,qwen3.Spec.from_hf(MODEL),2);spans=geometry["slots"]
    def run_program(pos,n,emit):
        rows=[(0,i) for i in range(pos,pos+n)]
        if not emit:return static_program(im,rows,ids[pos:pos+n])
        return qwen3.qwen3_rows.trace(cfg,0,dict(m=im.descriptors(0),rows=rows,logit_rows=[0],
                                                   block=256,tokens=ids[pos:pos+n])).finish()
    def numeric(machine,emit):
        hashes=[hashlib.sha256(b"".join(machine.backend.read(0,at,n).tobytes() for at,n in ranges)).hexdigest() for ranges in spans]
        result=dict(kv_sha256=hashes,logits_sha256=None,output_id=None)
        if emit:
            data=machine.backend.read(0,geometry["logits"],im.spec.vocab*4)
            result.update(logits_sha256=hashlib.sha256(data).hexdigest(),output_id=int(np.argmax(data.view("<f4"))))
        return result
    gold={};arms={};programs={}
    for name,sizes in (("reference",[1]*9),("tile4",[4,4,1]),("tile8",[8,1])):
        machine=fresh(cfg,im);image_file(source,machine,source.stat().st_size,load=True)
        counts=observe_mm(machine);steps=[];pos=0
        for n in sizes:
            emit=pos+n==9
            prog=run_program(pos,n,emit);data=isa.assemble(prog).astype("<u4").tobytes();h=hashlib.sha256(data).hexdigest()
            check(len(data)//4<=cfg.IMEM_WORDS,"Kernel larger than IMEM")
            if name=="tile4" and pos==0:
                first=next(c for c in read(fixture/"restore/commands.json") if c["op"]=="compute")
                check(first["program"]==h,"Original four-row W1 program changed")
            counts.clear();machine.backend.run([prog])
            result=numeric(machine,emit)
            if name=="reference":gold[pos+n]=result
            else:check(result==gold[pos+n],f"Tile numerical mismatch at {pos+n} tokens")
            weights=sum(v[1] for k,v in counts.items() if not k[1].startswith("kv_"))
            steps.append(dict(tag=len(steps)+1,slot=0,phase="prefill",position=pos,input_ids=ids[pos:pos+n],
                program_sha256=h,insns=len(data)//32,args=[0]*8,logits_addr=geometry["logits"] if emit else 0,
                matrix_operand_bytes=weights,int8_macs=sum(v[2] for v in counts.values()),
                mxu_advances=sum(v[3] for v in counts.values()),**result))
            if name!="reference":programs[h]=data
            pos+=n
        arms[name]=steps;del machine
    a4,a8=arms["tile4"],arms["tile8"]
    check(sum(x["int8_macs"] for x in a4)==sum(x["int8_macs"] for x in a8) and
          a4[-1]["program_sha256"]==a8[-1]["program_sha256"],"Changed actual MAC work or common logit check")
    save(out/"golden.json",dict(source=sha(source),ids=ids,checkpoints=gold,arms=arms))
    target=out/"dram_0.bin";shutil.copyfile(source,target);addresses={}
    with target.open("ab") as f:
        f.write(bytes(-f.tell()%128));base=f.tell()
        for h,body in sorted(programs.items()):
            f.write(bytes(-f.tell()%128));addresses[h]=f.tell();f.write(swap_words(body))
        f.write(bytes(-f.tell()%128));limit=f.tell()
    hash0=hashlib.sha256(bytes(geometry["layers"]*geometry["layer_bytes"])).hexdigest();image_hash=sha(target)
    for name in ("tile4","tile8"):
        folder=out/name;folder.mkdir()
        try:os.link(target,folder/"dram_0.bin")
        except OSError:shutil.copyfile(target,folder/"dram_0.bin")
        steps=arms[name];header=f"{len(steps)} {base:x} {limit:x} {geometry['logits']:x} {geometry['gf']:x} {geometry['scratch_end']:x}"
        desc=[header]
        for step in steps:
            step["addr"]=addresses[step["program_sha256"]]
            desc.append(f"{step['tag']} 0 {step['addr']:x} {step['insns']} {int(bool(step['logits_addr']))} {step['logits_addr']:x} "+"0 "*8)
        (folder/"commands.txt").write_text("\n".join(desc)+"\n",encoding="ascii",newline="\n")
        (folder/"kv-spans.txt").write_text("\n".join([str(len(spans[0])),*(f"{at:x} {n:x}" for g in spans for at,n in g)])+"\n",
                                          encoding="ascii",newline="\n")
        save(folder/"plan.json",dict(steps=steps,program_base=base,program_limit=limit,vocab=im.spec.vocab,
            initial_kv_sha256=[hash0,hash0],slot_bytes=geometry["layers"]*geometry["layer_bytes"],spans=spans))
        save(folder/"summary.json",dict(status="passed",action="prepare",golden_sha256=sha(out/"golden.json"),
             inputs={k:sha(folder/k) for k in ("commands.txt","kv-spans.txt","plan.json")}|{"dram_0.bin":image_hash}))
    report.update(golden_sha256=sha(out/"golden.json"),native_sha256=image_hash,workload_id=original["id"],
                  comparisons={n:[(s["matrix_operand_bytes"],s["int8_macs"]) for s in arms[n]] for n in ("tile4","tile8")})
    print(report["comparisons"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("--fixture",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True);a=parser.parse_args()
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report=manifest([Path(__file__),ROOT/"vendor/openTPU/opentpu/llm/qwen3.py"])
    try:report["status"]="running";save(out/"summary.json",report);prepare(a,out,report);report["status"]="passed"
    except BaseException as exc:report.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",report)
