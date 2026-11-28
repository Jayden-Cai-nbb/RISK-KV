"""Export an executable full W1 working set. Run programs in ISA and check the independent cold goldens."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from zipfile import ZipFile

from common import MODEL, PROFILE, ROOT, manifest, model_identity, read, save, sha
from isa_backend import clear_slot, kv_hash, kv_planes, load_engine_inputs, make_engine
from n0_rtl import merged_planes, swap_words
from replay import load_trace, schedule

ARCHIVE = ROOT/"evidence/v2/first-round/traces.zip"
RECORD = ROOT/"evidence/v2/first-round/measurements.json"
CAP = 512
REDUCER_TABLE = 8


def read_w1(out):
    with ZipFile(ARCHIVE) as bundle:
        path = out/"workload.jsonl"
        path.write_bytes(bundle.read("isa/W1/workload.jsonl"))
        item = json.loads(bundle.read("isa/manifest.json"))["workloads"][0]
    if sha(path) != item["trace_sha256"]:
        raise ValueError("W1 native trace identity differs")
    header, ops = load_trace(path)
    table = {op["id"]: op for op in ops}
    calls = [table[key] for key in schedule(ops) if table[key]["kind"] == "llm"]
    tools = [op for op in ops if op["kind"] == "tool"]
    if len(calls)!=3 or len(tools)!=2 or set(calls[2]["parents"])!={r["id"] for r in calls[:2]}:
        raise ValueError("Expected the two real tool/Worker branches and their Reducer")
    # Re-execute the local lookup and compare the actual source line delivered to each Worker.
    case=read(ROOT/"configs/v2/workloads.json")["W1"]
    hits=[]
    for source in case["sources"]:
        for n,line in enumerate((ROOT/source["path"]).read_text(encoding="utf-8").splitlines(),1):
            if source["match"] in line:
                hits.append(dict(title=source["path"],line=n,content=line.strip()))
    if any(op["parents"] or op["snapshot"]!=hits for op in tools):
        raise ValueError("Tool evidence no longer matches the recorded input")
    if any(len(call["parents"])!=1 or table[call["parents"][0]]["kind"]!="tool" for call in calls[:2]):
        raise ValueError("Worker/tool dependency mismatch")
    return header,calls,table,case


def message_layout(tokenizer,calls,table):
    """Recover exact template positions, re-render local tool input, and locate live reducer fields."""
    from copy import deepcopy
    messages=[]
    indices=[]
    for i,call in enumerate(calls):
        text=tokenizer.decode(call["input_ids"],skip_special_tokens=False,clean_up_tokenization_spaces=False)
        system,rest=text.removeprefix("<|im_start|>system\n").split("<|im_end|>\n<|im_start|>user\n",1)
        content=rest.split("<|im_end|>\n<|im_start|>assistant\n",1)[0]
        payload=json.loads(content)
        if i<2:
            payload["tool_evidence"]=table[call["parents"][0]]["snapshot"]
            indices.append(payload["role_index"])
        def encode(body):
            msgs=[dict(role="system",content=system),dict(role="user",content=json.dumps(body,ensure_ascii=False))]
            return tokenizer.apply_chat_template(msgs,tokenize=True,add_generation_prompt=True,enable_thinking=False)
        if encode(payload)!=call["input_ids"]:
            raise ValueError("Tool or prompt reconstruction changed tokenizer identity")
        if i==2:
            for worker,role_index in enumerate(indices):
                isolated=deepcopy(payload)
                isolated["inputs"][role_index]["content"]="7" if payload["inputs"][role_index]["content"]!="7" else "8"
                alternate=encode(isolated)
                positions=[j for j,(a,b) in enumerate(zip(call["input_ids"],alternate,strict=True)) if a!=b]
                if len(positions)!=1 or call["input_ids"][positions[0]]!=calls[worker]["output_ids"][0]:
                    raise ValueError("This deployment needs one tokenizer-stable content token per Worker")
                messages.append(positions[0])
    if len(set(messages))!=2 or sorted(indices)!=[0,1]:
        raise ValueError("Invalid mapping of the Worker results to Reducer message order")
    return messages


def layout(engine):
    slots=[merged_planes(engine,s) for s in range(2)]
    layer_bytes=engine.image.kv_bytes//engine.spec.layers
    stride=slots[0][1][0]-slots[0][0][0]
    first=slots[0][0][0]
    for slot in (0,1):
        expected=[[first+i*stride+slot*layer_bytes,layer_bytes] for i in range(engine.spec.layers)]
        if slots[slot]!=expected:
            raise ValueError("RTL layer walker cannot express the actual allocation")
    return dict(first=first,layer_bytes=layer_bytes,stride=stride,layers=engine.spec.layers,slots=slots,
                head_dim=engine.spec.head_dim,kv_heads=engine.spec.n_kv,capacity=engine.cap,
                logits=engine.image.io["logits"],feedback=engine.image.lookup["gen"]["out"],
                gf=engine.image.io["gf"],scratch_end=engine.image.layer0,image_bytes=engine.image.nbytes)


def common_prefix(a,b):
    return next((i for i,(x,y) in enumerate(zip(a,b)) if x!=y),min(len(a),len(b)))


def copy_valid_reference(engine,src,dst,k):
    from opentpu.compiler import vt_tile
    tile=vt_tile(engine.cap)
    for (field,from_addr,width),(_,to_addr,_) in zip(kv_planes(engine,src),kv_planes(engine,dst),strict=True):
        if field=="vt":
            for page in range((k+tile-1)//tile):
                valid=min(tile,k-page*tile)
                for row in range(width):
                    off=(page*width+row)*tile
                    engine.backend.write(0,to_addr+off,engine.backend.read(0,from_addr+off,valid))
        else:
            engine.backend.write(0,to_addr,engine.backend.read(0,from_addr,k*width))


def capture(engine, calls, table, golden, reuse, programs, out, message_positions):
    import numpy as np
    from opentpu import isa
    from opentpu.llm.qwen3 import OutTokens
    from w1_program import w1_rows
    mode="restore" if reuse else "cold"
    case=out/mode
    case.mkdir()
    commands=[]
    call_records=[]
    gens=[0,0]
    resident=[[],[]]

    def append(op,slot,**args):
        tag=len(commands)+1
        record=dict(tag=tag,op=op,slot=slot,gen=gens[slot],call=len(call_records),**args)
        commands.append(record)
        return record

    for index,call in enumerate(calls):
        slot=index%2
        peer=1-slot
        if resident[slot]:
            clear_slot(engine,slot)
            resident[slot]=[]
            append("scrub",slot,position=0,count=0)
        # The capture records generation before each operation, including OPEN.
        append("open",slot,position=0,count=0)
        gens[slot]+=1
        ids=call["input_ids"]
        k=common_prefix(ids[:-1],resident[peer]) if reuse else 0
        if k:
            copy_valid_reference(engine,peer,slot,k)
            engine.adopt(k,seq=slot)
            rec=append("restore",slot,position=0,count=k,peer_gen=gens[peer])
            rec["restored_kv_sha256"]=kv_hash(engine,slot,k)
        pos=k
        outputs=[]
        source_kv=kv_hash(engine,peer)
        while len(outputs)<len(call["output_ids"]):
            decoding=pos>=len(ids)
            part=[outputs[-1]] if decoding else ids[pos:pos+4]
            emit=pos+len(part)>=len(ids)
            rows=[(slot,pos+j) for j in range(len(part))]
            # A decode loads the preceding device-produced FP32 token from gen.out[slot].
            tokens=OutTokens(slot-pos) if decoding else (OutTokens(REDUCER_TABLE) if index==2 else part)
            mailbox=REDUCER_TABLE+message_positions[index] if index<2 and emit and not decoding else None
            builder=w1_rows.trace(engine.cfg,0,dict(model=engine.image.descriptors(0),rows=rows,
                                                       input_tokens=tokens,emit=emit,slot=slot,message_index=mailbox))
            program=builder.finish()
            words=isa.assemble(program).astype("<u4")
            if len(words)>engine.cfg.IMEM_WORDS or builder.run_args:
                raise ValueError("Unexpected W1 IMEM or argument requirement")
            code=words.tobytes()
            key=hashlib.sha256(code).hexdigest()
            if key not in programs:
                (out/"programs"/(key+".bin")).write_bytes(code)
                programs[key]=len(code)
            decoded=[isa.Instr.decode(row) for row in words.reshape(-1,8)]
            engine.backend.run([decoded])
            rec=append("compute",slot,position=pos,count=len(part),program=key,emit=emit,decode=decoding)
            pos+=len(part)
            engine.adopt(pos,seq=slot)
            if emit:
                address=engine.image.io["logits"]+(len(part)-1)*engine.spec.vocab*4
                raw=engine.backend.read(0,address,engine.spec.vocab*4)
                digest=hashlib.sha256(raw).hexdigest()
                token_word=engine.backend.read(0,engine.image.lookup["gen"]["out"]+slot*4,4)
                token=struct.unpack("<f",token_word)[0]
                n=len(outputs)
                ref=golden[call["id"]]
                valid_kv=kv_hash(engine,slot,pos)
                if (token!=call["output_ids"][n] or not np.isfinite(raw.view("<f4")).all() or
                        raw.view("<f4").argmax()!=token or digest!=ref["logits_sha256"][n] or valid_kv!=ref["valid_kv_sha256"][n]):
                    (case/"first-logits.bin").write_bytes(raw.tobytes())
                    raise ValueError(f"{mode} call {index} output {n}: token={token} logits={digest} KV={valid_kv}")
                outputs.append(int(token))
                rec.update(logits_addr=address,logits_sha256=digest,output_id=int(token),
                           full_kv_sha256=kv_hash(engine,slot),peer_sha256=source_kv,valid_kv_sha256=valid_kv)
                if int(token) in engine.spec.eos and len(outputs)!=len(call["output_ids"]):
                    raise ValueError("Premature EOS")
        if kv_hash(engine,peer)!=source_kv:
            raise ValueError("Request changed peer slot")
        resident[slot]=ids+outputs[:-1]
        call_records.append(dict(id=call["id"],parents=call["parents"],role=call["role"],slot=slot,gen=gens[slot],
                                 prompt=ids,matched=k,outputs=outputs,
                                 tool_ns=table[call["parents"][0]]["service_ns"] if index<2 else 0))
        save(case/"calls.json",call_records)
        save(case/"commands.json",commands)
        print(mode,index,"matched",k,"committed",pos,"outputs",outputs,flush=True)
    return commands


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model",type=Path,default=MODEL)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    out=a.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    (out/"programs").mkdir()
    report=manifest([Path(__file__).resolve(),ROOT/"tools/v2/w1_program.py",PROFILE,ARCHIVE,RECORD,
                     ROOT/"tools/npu_generating_pool.py",ROOT/"tools/v2/isa_backend.py"])
    report.update(status="running")
    save(out/"summary.json",report)
    try:
        header,calls,table,case=read_w1(out)
        identity=model_identity(a.model)
        if header["model"]!=identity or header["dtype"]!="native_int8":
            raise ValueError("W1 model identity differs")
        sys.path.insert(0,str(ROOT/"tools"))
        os.environ.setdefault("OTPU_BUILD_JOBS","1")
        os.environ["OTPU_IMAGE_CACHE"]="0"
        from transformers import AutoTokenizer
        tokenizer=AutoTokenizer.from_pretrained(str(a.model),local_files_only=True)
        messages=message_layout(tokenizer,calls,table)
        spec,weights=load_engine_inputs(a.model)
        golden={r["id"]:r for r in read(RECORD)["prefix_trial"]["cold"]}
        programs={}
        all_commands={}
        for reuse in (True,False):
            engine=make_engine(spec,weights,CAP,2)
            import numpy as np
            prompt=np.asarray(calls[2]["input_ids"],dtype="<f4")
            prompt.view("<u4")[messages]=0x7fc0c0de
            engine.backend.write(0,engine.image.lookup["gen"]["out"]+4*REDUCER_TABLE,prompt)
            if reuse:
                geo=layout(engine)
                geo["reducer_table"]=geo["feedback"]+4*REDUCER_TABLE
                geo["message_positions"]=messages
                geo["message_words"]=[geo["reducer_table"]+4*p for p in messages]
                save(out/"layout.json",geo)
                # Keep only the allocated image. The checked remainder of the ISA's 2 GiB is zero.
                dram=engine.backend.machine.slices[0].dram
                if dram[geo["image_bytes"]:].any():
                    raise ValueError("Nonzero bytes past allocator high watermark")
                report["initial_ddr_sha256"]=hashlib.sha256(dram).hexdigest()
                with (out/"dram_0.bin").open("xb") as stream:
                    for off in range(0,geo["image_bytes"],8<<20):
                        stream.write(swap_words(dram[off:min(off+(8<<20),geo["image_bytes"])].tobytes()))
                del dram
            all_commands["restore" if reuse else "cold"]=capture(engine,calls,table,golden,reuse,programs,out,messages)
            del engine
        cursor=(geo["image_bytes"]+127)//128*128
        arena=cursor
        addr={}
        with (out/"dram_0.bin").open("r+b") as stream:
            for key,size in sorted(programs.items()):
                addr[key]=cursor
                stream.seek(cursor)
                stream.write(swap_words((out/"programs"/(key+".bin")).read_bytes()))
                cursor+=(size+127)//128*128
            stream.truncate(cursor)
        if cursor>2**31:
            raise ValueError("Program window exceeds DDR")
        save(out/"arena.json",dict(base=arena,limit=cursor,addresses=addr))
        report.update(status="passed",model=identity,trace_sha256=sha(out/"workload.jsonl"),programs=len(programs),
                      model_answer=case["expected"],inputs={str(p.relative_to(out)):sha(p) for p in out.rglob("*")
                            if p.is_file() and p.name!="summary.json" and p.parent.name!="programs"})
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__=="__main__":
    main()
