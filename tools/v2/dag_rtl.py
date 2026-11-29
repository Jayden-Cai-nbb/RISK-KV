"""Deploy two independent Worker graphs to the PicoRV32 DAG runtime and an actual native NPU."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
from zipfile import ZipFile

from common import MODEL, PROFILE, ROOT, manifest, read, save, sha
from kv_copy_rtl import firmware
from n0_rtl import compile_sim, rtl_sources, swap_words
from w1_fixture import message_layout
from w1_rtl import check

TOP="tb_dag_batch"


def sources():
    files=[p for p in rtl_sources() if p.name!="tb_n0_rtl.sv"]
    return list(dict.fromkeys(files+[ROOT/f for f in ("vendor/picorv32/picorv32.v","rtl/v2/rkv_v2_rv32.sv",
        "rtl/m1/rkv_m1_memory_arbiter.sv","rtl/v2/rkv_batch_port.sv","tb/v2/tb_dag_batch.sv")]))


def graph_inputs(capture,tokenizer):
    golden=read(capture/"summary.json")["arms"]["reference"]["observations"]
    with ZipFile(ROOT/"evidence/v2/first-round/traces.zip") as z:
        traces=[[json.loads(b) for b in z.read(name).splitlines()][1:]
                for name in ("isa/W1/workload.jsonl","grounded/W2/workload.jsonl")]
    return fork_join_tasks(traces,tokenizer,golden)


def fork_join_tasks(traces,tokenizer,golden=None):
    nodes=[];events=[];reducers={}
    check(1<=len(traces)<=2,"The device has four resident Worker slots")
    for flow,trace in enumerate(traces):
        table={r["id"]:r for r in trace};workers=[r for r in trace if r["kind"]=="llm" and r["role"]=="Worker"]
        check(len(workers)==2,"A fork/join workflow requires two real Workers")
        reducer,=[r for r in trace if r["kind"]=="llm" and r["role"]=="Reducer"]
        fields=message_layout(tokenizer,[*workers,reducer],table)
        ids=[];outputs={}
        for index,worker in enumerate(workers):
            slot=flow*2+index;tool=table[worker["parents"][0]];event=len(events);tool_id=len(nodes)
            src=worker["input_ids"]
            text=tokenizer.decode(src,clean_up_tokenization_spaces=False,skip_special_tokens=False)
            tokens=tokenizer(text,add_special_tokens=False,return_offsets_mapping=True)
            check(tokens["input_ids"]==src,"Tokenizer round trip changed Worker input")
            literal=json.dumps(tool["snapshot"],ensure_ascii=False)
            check(text.count(literal)==1,"Tool snapshot is not a unique Worker field")
            start=text.index(literal);stop=start+len(literal)
            inside=[i for i,(lo,hi) in enumerate(tokens["offset_mapping"]) if start<=lo<hi<=stop]
            check(inside and inside==list(range(inside[0],inside[-1]+1)) and len(inside)<=128,"Invalid bounded tool result")
            a,b=inside[0],inside[-1]+1
            events.append(dict(event=event,tokens=src[a:b],cycles=(tool["service_ns"]+19)//20))
            nodes.append(dict(kind=0,flow=flow,parents=0,parts=[],slot=slot,warm=0,limit=0,event=event))
            task_id=len(nodes);ids.append(task_id)
            nodes.append(dict(kind=1,flow=flow,parents=1<<tool_id,parts=[src[:a],tool_id,src[b:]],
                              slot=slot,warm=len(src)-1,limit=2,event=0))
            values=worker["output_ids"] if golden is None else [r["token"] for r in golden if r["slot"]==slot]
            outputs[task_id]=[v for v in values if v not in (151643,151645)]
        pieces=[];cursor=0
        for pos,tid in sorted(zip(fields,ids)):
            pieces.extend([reducer["input_ids"][cursor:pos],tid]);cursor=pos+1
        pieces.append(reducer["input_ids"][cursor:])
        expected=[t for item in pieces for t in (outputs[item] if isinstance(item,int) else item)]
        # Independently re-render the incoming JSON using both actual native messages.
        text=tokenizer.decode(reducer["input_ids"],skip_special_tokens=False,clean_up_tokenization_spaces=False)
        system,rest=text.removeprefix("<|im_start|>system\n").split("<|im_end|>\n<|im_start|>user\n",1)
        body=json.loads(rest.split("<|im_end|>\n<|im_start|>assistant\n",1)[0])
        for pos,tid in sorted(zip(fields,ids)):
            # Role indices are embedded in the two Worker prompts and may differ from trace order.
            wx=workers[ids.index(tid)]
            wt=tokenizer.decode(wx["input_ids"],skip_special_tokens=False,clean_up_tokenization_spaces=False)
            payload=json.loads(wt.split("<|im_start|>user\n",1)[1].split("<|im_end|>",1)[0])
            body["inputs"][payload["role_index"]]["content"]=tokenizer.decode(outputs[tid])
        reencoded=tokenizer.apply_chat_template([dict(role="system",content=system),
            dict(role="user",content=json.dumps(body,ensure_ascii=False))],tokenize=True,add_generation_prompt=True,enable_thinking=False)
        check(expected==reencoded,"Live reducer recipe changed token boundaries")
        reducers[str(len(nodes))]=expected
        nodes.append(dict(kind=2,flow=flow,parents=sum(1<<i for i in ids),parts=pieces,slot=0,warm=0,limit=0,event=0))
    return nodes,events,reducers


def deployment_words(nodes,catalog):
    desc=8;kt=desc+9*len(nodes)
    words=[0x44414732,0,len(nodes),len(catalog),desc,kt,151643,151645]+[0]*(9*len(nodes))
    words.extend(x for k in catalog for x in k)
    for i,n in enumerate(nodes):
        parts=[]
        for part in n["parts"]:
            if isinstance(part,int):parts.extend([1,part,0])
            else:parts.extend([0,len(words),len(part)]);words.extend(part)
        at=len(words);words.extend(parts)
        words[desc+9*i:desc+9*(i+1)]=[n["kind"],n["flow"],n["parents"],at,len(parts)//3,n["slot"],n["warm"],n["limit"],n["event"]]
    words[1]=len(words);check(len(words)<=5120,"DAG deployment crosses stack reservation")
    return words


def deployment_hex(program,nodes,catalog):
    words=deployment_words(nodes,catalog)
    check(len(program)<=0x8000,"Firmware overlaps graph")
    data=bytearray(program.ljust(65536,b"\0"))
    struct.pack_into("<"+"I"*len(words),data,0x8000,*words)
    return "".join(f"{w:08x}\n" for (w,) in struct.iter_unpack("<I",data)).encode("ascii")


def bind_rom(a,out,report,nodes,catalog):
    switches=getattr(a,"scheduling",False)
    firmware(a,out,report,ROOT/"firmware/v2/dag_runtime.c",defines=("RKV_DAG_POLICIES",) if switches else ())
    report["scheduler_modes"]=[0,1,2,3] if switches else [0]
    nm=a.toolchain.resolve()/"bin"/("riscv-none-elf-nm.exe" if os.name=="nt" else "riscv-none-elf-nm")
    symbols=subprocess.check_output([str(nm),"--defined-only",str(out/"firmware.elf")],text=True)
    bss,=[int(l.split()[0],16) for l in symbols.splitlines() if l.split()[-1]=="_bss_end"]
    check(bss<=0x8000,"Firmware BSS overlaps the DAG deployment");report["bss_end"]=bss
    (out/"firmware.hex").write_bytes(deployment_hex((out/"firmware.bin").read_bytes(),nodes,catalog))


def deploy(a,out,report):
    from agent_batch_trial import Config,batch,isa,model_image,np,qwen3
    from transformers import AutoTokenizer
    capture=a.isa.resolve();evidence=read(capture/"summary.json");layout=read(capture/"layout.json")
    tokenfile=a.model/"tokenizer.json"
    check(evidence["status"]=="passed" and sha(tokenfile)==evidence["model"]["files"]["tokenizer.json"] and
          sha(capture/"checkpoint.bin")==evidence["checkpoint_sha256"],"Changed numerical input")
    tokenizer=AutoTokenizer.from_pretrained(a.model,local_files_only=True)
    nodes,events,reducers=graph_inputs(capture,tokenizer)
    roots=[n["warm"] for n in nodes if n["kind"]==1]
    if a.complete:
        from dag_complete import complete_graph
        reviews=complete_graph(nodes,tokenizer)
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),4);area=layout["area"]
    blocks=[];catalog=[]
    for mask,bases,span in [(m,roots,2) for m in range(1,16)]+[(1<<s,[0]*4,256) for s in range(4)]:
        slots=[s for s in range(4) if mask&(1<<s)]
        program=batch.compile_step(im,area,[(s,bases[s]) for s in slots],[batch.GREEDY]*len(slots),256,span=span)[0]
        body=isa.assemble(program).astype("<u4").tobytes()
        check(len(body)<=32768*4 and len(body)%32==0,"Kernel outside IMEM")
        blocks.append(body);catalog.append([mask,0,len(body)//32,span,*bases])
    if a.complete:
        for s in range(4):
            for count in range(1,5):
                prog=batch.compile_step(im,area,[(s,j) for j in range(count)],[batch.FEED]*count,256,span=257-count)[0]
                body=isa.assemble(prog).astype("<u4").tobytes()
                check(len(body)//4<=cfg.IMEM_WORDS,"Parametric prefill kernel exceeds IMEM")
                blocks.append(body);catalog.append([(count<<8)|(1<<s),0,len(body)//32,257-count,0,0,0,0])
    image=out/"dram_0.bin";shutil.copyfile(capture/"checkpoint.bin",image)
    if a.complete:
        with image.open("r+b") as target:
            for ranges in layout["slots"]:
                for at,n in ranges:target.seek(at);target.write(bytes(n))
    with image.open("ab") as f:
        f.write(bytes(-f.tell()%128));lo=f.tell()
        addresses={}
        for body,k in zip(blocks,catalog,strict=True):
            h=hashlib.sha256(body).hexdigest()
            if h not in addresses:
                f.write(bytes(-f.tell()%128));addresses[h]=f.tell();f.write(swap_words(body))
            k[1]=addresses[h]
        f.write(bytes(-f.tell()%128));hi=f.tell()
    check(hi<=2**31,"Insufficient device memory")
    bind_rom(a,out,report,nodes,catalog)
    spans=layout["slots"];stride=spans[0][1][0]-spans[0][0][0]
    for s,parts in enumerate(spans):
        check(all(n==1081344 and at==spans[0][0][0]+s*n+l*stride for l,(at,n) in enumerate(parts)),"Unexpected four-slot layout")
    lines=[" ".join(f"{v:x}" for v in (lo,hi,layout["logits"],area["tin"],area["tout"],spans[0][0][0],stride))]
    for ev,parts in zip(events,spans,strict=True):
        lines+=[" ".join(map(str,[ev["cycles"],len(ev["tokens"]),*ev["tokens"]]))]
        lines.extend(f"{at:x} {n:x}" for at,n in parts)
    (out/"events.txt").write_text("\n".join(lines)+"\n",encoding="ascii",newline="\n")
    oracle=dict(outputs=evidence["arms"]["reference"]["observations"],reducers=reducers,events=events,catalog=catalog,nodes=nodes)
    if a.complete:oracle.update(reviews=reviews,complete=True)
    save(out/"oracle.json",oracle)
    report.update(deployed_hex_sha256=sha(out/"firmware.hex"),checkpoint_sha256=evidence["checkpoint_sha256"],
                  inputs={n:sha(out/n) for n in ("dram_0.bin","firmware.hex","events.txt","oracle.json")})


def refresh(a,out,report):
    source=a.input.resolve();old=read(source/"summary.json");oracle=read(source/"oracle.json")
    check(old["status"]=="passed" and all(sha(source/n)==h for n,h in old["inputs"].items()),
          "Cannot reuse an unqualified immutable image")
    bind_rom(a,out,report,oracle["nodes"],oracle["catalog"])
    check((out/"firmware.hex").read_bytes().splitlines()[0x8000//4:]==
          (source/"firmware.hex").read_bytes().splitlines()[0x8000//4:],"Changed DAG data")
    for n in ("dram_0.bin","events.txt","oracle.json"):
        try:os.link(source/n,out/n)
        except OSError:shutil.copyfile(source/n,out/n)
    report.update(deployed_hex_sha256=sha(out/"firmware.hex"),checkpoint_sha256=old["checkpoint_sha256"],
                  prior_deployment_sha256=sha(source/"summary.json"),inputs=dict(old["inputs"])|{"firmware.hex":sha(out/"firmware.hex")})


def run(a,out,report):
    built=read(a.build/"summary.json");deploy=read(a.input/"summary.json");exe=(a.build/"obj"/("V"+TOP)).resolve()
    check(built["status"]==deploy["status"]=="passed" and sha(exe)==built["executable_sha256"] and
          built["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()},"Stale firmware testbench")
    for name,h in deploy["inputs"].items():check(sha(a.input/name)==h,"Changed workload "+name)
    check(a.schedule in deploy.get("scheduler_modes",[0]),"Selected policy requires a scheduling-enabled firmware")
    for name in ("dram_0.bin","firmware.hex","events.txt"):
        try:os.link(a.input/name,out/name)
        except OSError:shutil.copyfile(a.input/name,out/name)
    oracle=read(a.input/"oracle.json")
    if oracle.get("complete") and not a.cancel:
        from dag_native import run_full
        report["schedule"]=a.schedule
        return run_full(a,out,report,exe,oracle,extra_options=("+schedule="+str(a.schedule),))
    gold={(r["slot"],r["step"]):r for r in oracle["outputs"]}
    positions=[0]*4;messages={};joins=[];checks=0;receipt=None;accepts=[];cqs=[]
    args=[str(exe),"+dir="+str(out),"+firmware="+str(out/"firmware.hex"),"+boot","+row_limit="+str(a.rows),
          "+dag_case="+str(int(a.cancel)),"+schedule="+str(a.schedule),"+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
    report.update(deploy_sha256=sha(a.input/"summary.json"),build_sha256=sha(a.build/"summary.json"),
                  row_limit=a.rows,cancel=a.cancel,simulation_command=args);save(out/"summary.json",report)
    proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        with (out/"simulation.log").open("w") as f:
            for line in proc.stdout:
                f.write(line)
                if not line.startswith("DAG_"):continue
                f.flush();kind,*v=line.split();v=list(map(int,v))
                if kind=="DAG_ACCEPT":accepts.append(v);print(kind,v,flush=True)
                elif kind=="DAG_CQ":cqs.append(v)
                elif kind=="DAG_CHECK":
                    tag,mask=v;check(tag==len(cqs),"Unexpected live checkpoint")
                    for s in range(4):
                        if not mask&(1<<s):continue
                        row=gold[s,positions[s]];lg=out/f"logits-{s}.bin";slot=out/f"slot-{s}.bin"
                        check(sha(lg)==row["logits"] and sha(slot)==row["slot_sha256"],f"Firmware numerical mismatch tag {tag} slot {s}")
                        lg.unlink();slot.unlink();positions[s]+=1
                    proc.stdin.write("+");proc.stdin.flush();checks+=1
                elif kind=="DAG_MESSAGE":
                    tid,idx,tok=v;buf=messages.setdefault(str(tid),[]);check(idx==len(buf),"Out-of-order message");buf.append(tok)
                elif kind=="DAG_JOIN":
                    tid,n=v;check(messages.get(str(tid),[])==oracle["reducers"][str(tid)] and n==len(oracle["reducers"][str(tid)]),
                                  "Joined model input differs from independent tokenizer");joins.append(tid)
                elif kind=="DAG_PASS":receipt=v
        check(proc.wait()==0 and receipt and receipt[0]==len(accepts)==len(cqs),"Incomplete PicoRV32 DAG")
        if a.cancel:
            check(a.rows==1 and joins==[9] and any(c[2]==3 for c in cqs) and any(x[2]==24 for x in accepts),
                  "Cancellation failed to isolate one workflow and scrub the old slot")
        else:check(positions==[2]*4 and set(joins)=={4,9} and checks==len(accepts),"Incomplete two-flow inference")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    report.update(accepts=accepts,completions=cqs,messages=messages,joins=joins,
                  pmu=dict(zip(("dispatches","firmware_window_cycles","device_cycles","instructions","reads","writes","finish"),receipt,strict=True)))
    print(report["pmu"],flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    b=s.add_parser("build");b.add_argument("--jobs",type=int,default=4);b.add_argument("--threads",type=int,default=1)
    d=s.add_parser("deploy")
    d.add_argument("--complete",action="store_true",help="Cold DAGs including both Reducers and a source-review branch")
    for n in ("isa","model","toolchain"):d.add_argument("--"+n,type=Path,required=True)
    fresh=s.add_parser("refresh")
    for sub in (d,fresh):sub.add_argument("--scheduling",action="store_true",help="Compile runtime-selectable scheduling and reclamation policies")
    for n in ("input","toolchain"):fresh.add_argument("--"+n,type=Path,required=True)
    r=s.add_parser("run");r.add_argument("--rows",type=int,choices=(1,4),required=True);r.add_argument("--cancel",action="store_true")
    r.add_argument("--schedule",type=int,choices=(0,1,2,3),default=0,help="Bit 0 releases ready successors, bit 1 prioritizes the shorter remaining workflow")
    for n in ("input","build"):r.add_argument("--"+n,type=Path,required=True)
    for f in (b,d,r,fresh):f.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report=manifest([Path(__file__)]);report.update(action=a.action,status="running",
        scope="two concurrent W1/W2 Worker tails and actual tokenizer-checked Reducer inputs on RV32 and native RTL")
    save(out/"summary.json",report)
    try:
        if a.action=="build":compile_sim(a,out,report,TOP,sources(),["-CFLAGS","-O3 -march=native"])
        else:{"run":run,"deploy":deploy,"refresh":refresh}[a.action](a,out,report)
        report["status"]="passed"
    except BaseException as exc:report.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",report)


if __name__=="__main__":main()
