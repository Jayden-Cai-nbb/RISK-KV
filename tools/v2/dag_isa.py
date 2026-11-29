"""Cold functional co-simulation: actual RV32 instructions, actual compiled openTPU ISA, independent numerical reference."""
import argparse
import hashlib
import struct
import subprocess
from pathlib import Path
from common import ROOT, manifest,read,save,sha
from n0_rtl import compile_sim
from w1_rtl import check,extent_bytes

TOP="tb_dag_isa"


def sources():
    return [ROOT/n for n in ("vendor/picorv32/picorv32.v","rtl/v2/rkv_v2_rv32.sv",
                             "tb/v2/tb_dag_isa.sv","tb/v2/dag_isa_reply.cpp")]


def reference(a,out,r):
    from w1_fixture import message_layout
    from dag_rtl import graph_inputs
    from dag_complete import complete_graph,reference as cold
    from transformers import AutoTokenizer
    capture=a.isa.resolve();old=read(capture/"summary.json")
    check(sha(a.model/"tokenizer.json")==old["model"]["files"]["tokenizer.json"] and
          sha(capture/"checkpoint.bin")==old["checkpoint_sha256"],"Changed model or tokenizer")
    tok=AutoTokenizer.from_pretrained(a.model,local_files_only=True)
    options={}
    if getattr(a,"input",None):
        dep=read(a.input/"summary.json");graph=read(a.input/"oracle.json")
        check(dep["status"]=="passed" and sha(a.input/"oracle.json")==dep["inputs"]["oracle.json"] and
              graph["complete"] and graph["expected_sink_ids"],"Unqualified external DAG descriptor")
        nodes,events,reviews=graph["nodes"],graph["events"],graph.get("reviews",[])
        options=dict(expected_sinks=graph["expected_sink_ids"],expected_skipped=graph["expected_skipped"])
    else:
        nodes,events,_=graph_inputs(capture,tok);reviews=complete_graph(nodes,tok)
    vectors=out/"numeric";vectors.mkdir()
    data=cold(capture,nodes,events,reviews,tok,vectors,**options);save(out/"cold.json",data)
    r.update(cold_sha256=sha(out/"cold.json"),checkpoint_sha256=old["checkpoint_sha256"],answers=data["answers"])


def run(a,out,r):
    from agent_batch_trial import Config,MODEL,PROFILE,fresh,image_file,model_image,np,qwen3,isa
    dep=a.input.resolve();capture=a.isa.resolve();build=a.build.resolve()
    job=read(dep/"summary.json");oracle=read(dep/"oracle.json");built=read(build/"summary.json")
    exe=build/"obj"/("V"+TOP);layout=read(capture/"layout.json");area=layout["area"]
    check(job["status"]==built["status"]=="passed" and oracle["complete"] and
          all(sha(dep/n)==h for n,h in job["inputs"].items()) and sha(exe)==built["executable_sha256"] and
          built["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in sources()},"Changed functional deployment")
    cfg=Config(**read(PROFILE)["architecture"]);im=model_image(cfg,qwen3.Spec.from_hf(MODEL),4);m=fresh(cfg,im)
    image_file(dep/"dram_0.bin",m,(dep/"dram_0.bin").stat().st_size,load=True)
    slots=layout["slots"];checked=[]
    for parts in slots:
        check(all(not m.backend.read(0,at,n).any() for at,n in parts),"Cold execution inherited KV")
    pos=[0]*4;gen=[0]*4;live=[False]*4;calls=0;program_cache={};scrubs=[];feed=0;accepts=[]
    sinks={};joins=[];events=[];inputs={};pick_count={};passed=False
    owner=[[i for i,n in enumerate(oracle["nodes"]) if n["kind"]==1 and n["slot"]==s] for s in range(4)]
    geo=dict(capacity=512,head_dim=128,layers=28,kv_heads=8)
    def launch_args():
        if not a.wsl:return [str(exe),"+dir="+str(dep),"+firmware="+str(dep/"firmware.hex"),"+row_limit=4"]
        prefix=["wsl.exe","-d",a.wsl,"--exec"]
        def convert(p):return subprocess.check_output([*prefix,"wslpath","-u",str(p)],text=True).strip()
        return [*prefix,convert(exe),"+dir="+convert(dep),"+firmware="+convert(dep/"firmware.hex"),"+row_limit=4"]
    r.update(deploy_sha256=sha(dep/"summary.json"),build_sha256=sha(build/"summary.json"),scope="functional RV32/ISA co-simulation; synthetic service latency")
    save(out/"summary.json",r)
    proc=subprocess.Popen(launch_args(),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
    try:
        with (out/"events.log").open("w",encoding="utf8") as log:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith("ISA_"):continue
                log.flush();w=line.split()
                if w[0]=="ISA_TOOL":events.append(list(map(int,w[1:])));continue
                if w[0]=="ISA_SINK_TOKEN":
                    task,index,tok=map(int,w[1:]);buf=sinks.setdefault(str(task),[])
                    check(index==len(buf),"Wrong sink token ordering");buf.append(tok);continue
                if w[0]=="ISA_SINK":
                    task,n=map(int,w[1:]);check(len(sinks.get(str(task),[]))==n,"Wrong sink length");joins.append(task);continue
                if w[0]=="ISA_GRAPH_PASS":
                    check(list(map(int,w[1:]))==[calls,calls],"Unconsumed commands");passed=True;continue
                if w[0]!="ISA_ISSUE":raise ValueError("Unknown firmware event "+w[0])
                tag,op,mask=map(int,w[1:4]);sids=[s for s in range(4) if mask&(1<<s)]
                code=int(w[4],16);count=int(w[5]);stepraw=int(w[6],16);binding=int(w[7])
                tin=[int(x,16) for x in w[8:12]];gs=list(map(int,w[12:16]));reply=[0]*4
                check(tag==calls+1 and sids,"Invalid RV32 sequence");calls=tag
                if op==24:
                    check(len(sids)==1,"Bad scrub mask");s=sids[0]
                    check(live[s] and gen[s]==gs[s],"Scrub belongs to another generation")
                    for at,n in slots[s]:m.backend.write(0,at,np.zeros(n,np.uint8))
                    check(all(not m.backend.read(0,at,n).any() for at,n in slots[s]),"Uncleared frame")
                    live[s]=False;pos[s]=0;scrubs.append(dict(tag=tag,slot=s,generation=gen[s]))
                else:
                    rows=binding&7 or len(sids);is_feed=bool(binding&8)
                    for s in sids:
                        if not live[s]:
                            check(gs[s]==gen[s]+1 and gen[s]<len(owner[s]),"Premature slot generation")
                            gen[s]=gs[s];live[s]=True
                        check(gen[s]==gs[s],"Stale active generation")
                    step,=struct.unpack("<f",struct.pack("<I",stepraw))
                    match=[k for k in oracle["catalog"] if k[0]&15==mask and k[1:3]==[code,count] and
                           (k[0]>>8)==(rows if is_feed else 0) and 0<=step<k[3] and all(k[4+s]+step==pos[s] for s in sids)]
                    check(op==9 and match,"Firmware executed an incompatible native kernel")
                    if code not in program_cache:
                        raw=m.backend.read(0,code,count*32).view("<u4").reshape(-1,8)
                        program_cache[code]=[isa.Instr.decode(x) for x in raw]
                    m.backend.write(0,area["tin"],np.asarray(tin[:rows],dtype="<u4"))
                    m.backend.write(0,area["step"],np.asarray([stepraw,stepraw],dtype="<u4"))
                    m.backend.run([program_cache[code]])
                    feed+=int(is_feed)
                    for idx,s in enumerate(sids):
                        task=owner[s][gen[s]-1];group=tin[:rows] if is_feed else [tin[idx]]
                        actual=np.asarray(group,dtype="<u4").view("<f4");check(all(float(v).is_integer() and 0<=v<im.spec.vocab for v in actual),"Non-token input")
                        inputs.setdefault(str(task),[]).extend(map(int,actual));pos[s]+=len(actual)
                        if is_feed:continue
                        off=im.io["logits"]+s*im.spec.vocab*4;logits=m.backend.read(0,off,im.spec.vocab*4)
                        bits=m.backend.read(0,area["tout"]+4*idx,4).tobytes();reply[idx]=int.from_bytes(bits,"little")
                        value,=struct.unpack("<f",bits);check(np.isfinite(logits.view("<f4")).all() and np.argmax(logits.view("<f4"))==value,"Bad native output")
                        kv=b"".join(m.backend.read(0,at,n).tobytes() for at,n in slots[s])
                        j=pick_count.get(task,0);pick_count[task]=j+1
                        checked.append(dict(task=task,slot=s,generation=gen[s],index=j,position=pos[s],token=int(value),
                            logits=hashlib.sha256(logits).hexdigest(),slot_sha256=hashlib.sha256(kv).hexdigest(),valid_kv=extent_bytes(kv,pos[s],geo)))
                accepts.append(dict(tag=tag,op=op,mask=mask,binding=binding))
                proc.stdin.write(" ".join(f"{v:08x}" for v in reply)+"\n");proc.stdin.flush()
                if calls%16==0:print("firmware dispatch",calls,"picks",len(checked),flush=True)
        expected=set(oracle.get("expected_sink_ids",(10,11,15)))
        check(proc.wait()==0 and passed and len(joins)==len(expected) and set(joins)==expected,"Incomplete cold application or unexpected branch")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
    save(out/"actual.json",dict(observations=checked,sinks=sinks,inputs=inputs,accepts=accepts,scrubs=scrubs,events=events))
    r.update(actual_sha256=sha(out/"actual.json"),calls=calls,feed_dispatches=feed,picks=len(checked),scrubs=scrubs,joins=joins)


def compare(a,out,r):
    ref=read(a.reference/"cold.json");actual=read(a.run/"actual.json")
    rr=read(a.reference/"summary.json");ar=read(a.run/"summary.json")
    check(rr["status"]==ar["status"]=="passed" and sha(a.run/"actual.json")==ar["actual_sha256"] and
          sha(a.reference/"cold.json")==rr["cold_sha256"],"Changed cold validation input")
    order=lambda x:(x["task"],x["index"])
    check(sorted(ref["observations"],key=order)==sorted(actual["observations"],key=order) and
          ref["sinks"]==actual["sinks"],"Actual firmware logits, KV, EOS or branch output differs from cold reference")
    for task,prompt in ref["model_inputs"].items():
        observed=[o for o in ref["observations"] if o["task"]==int(task)]
        check(actual["inputs"][task]==prompt+[o["token"] for o in observed[:-1]],"Actual native input or feedback differs")
    r.update(calls=ar["calls"],feed_dispatches=ar["feed_dispatches"],model_tasks=len(ref["model_inputs"]),
             model_outputs=len(ref["observations"]),skipped=ref["skipped"],answers=ref["answers"],scrubs=ar["scrubs"],
             actual_sha256=ar["actual_sha256"],cold_sha256=rr["cold_sha256"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("reference")
    c.add_argument("--input",type=Path,help="Use the task, tool and expected-branch descriptors from a registered application")
    for key in ("isa","model","output"):c.add_argument("--"+key,type=Path,required=True)
    b=s.add_parser("build");b.add_argument("--jobs",type=int,default=2);b.add_argument("--threads",type=int,default=1)
    u=s.add_parser("run");u.add_argument("--wsl",help="Optional Linux distribution hosting the Verilator executable on Windows")
    v=s.add_parser("compare")
    for sub,names in ((b,("output",)),(u,("input","isa","build","output")),(v,("run","reference","output"))):
        for key in names:sub.add_argument("--"+key,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__),ROOT/"tools/v2/dag_complete.py",ROOT/"tools/v2/dag_rtl.py"]);r.update(status="running",action=a.action)
    save(out/"summary.json",r)
    try:
        if a.action=="build":compile_sim(a,out,r,TOP,sources())
        else:{"reference":reference,"run":run,"compare":compare}[a.action](a,out,r)
        r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
