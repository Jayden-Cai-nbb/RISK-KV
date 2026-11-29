"""Complete the two recorded graphs and conditionally send a disputed answer for source review."""
import hashlib
import json
import struct

from common import ROOT,read
from w1_rtl import check,extent_bytes


def complete_graph(nodes,tokenizer):
    # The true upstream native predictions are unknown to the runtime. Each
    # verifier is guarded by a comparison of the two complete Worker messages.
    questions=read(ROOT/"configs/v2/workloads.json")
    for flow,base in enumerate((0,5)):
        nodes[base+4].update(kind=1,slot=flow*2,warm=0,limit=8)
        for worker in (base+1,base+3):nodes[worker]["warm"]=0
    for flow,source in enumerate((4,9)):
        nodes.append(dict(kind=2,flow=flow,parents=1<<source,parts=[source],slot=0,warm=0,limit=0,event=0))
    cases=[]
    for flow,base in enumerate((0,5)):
        case=questions["W"+str(flow+1)]
        evidence=[]
        for src in case["sources"]:
            lines=(ROOT/src["path"]).read_text(encoding="utf8").splitlines()
            evidence.extend(line.strip() for line in lines if src["match"] in line)
        check(evidence,"Missing evidence for source review")
        head="Answer the question from these source lines.\n"+case["query"]+"\n"+"\n".join(evidence)+"\nPrevious answer:\n"
        tail="\nCheck the previous answer and return only the integer."
        def render(candidate):
            return tokenizer.apply_chat_template([dict(role="system",content="You check engineering answers against their sources."),
                dict(role="user",content=head+candidate+tail)],tokenize=True,add_generation_prompt=True,enable_thinking=False)
        a,b=render("7"),render("8");diff=[i for i,(u,v) in enumerate(zip(a,b,strict=True)) if u!=v]
        check(len(diff)==1,"Unstable review message boundary");p=diff[0]
        left,right=base+1,base+3;source=base+4
        nodes.append(dict(kind=1,flow=flow,parents=(1<<left)|(1<<right)|(1<<source),parts=[a[:p],source,a[p+1:]],
                          slot=flow*2+1,warm=0,limit=8,event=0x80000000|(right<<4)|left))
        cases.append(dict(task=12+flow,source=source,question=case["query"],source_lines=evidence,head=head,tail=tail))
    for flow,source in enumerate((12,13)):
        nodes.append(dict(kind=2,flow=flow,parents=1<<source,parts=[source],slot=0,warm=0,limit=0,event=0))
    return cases


def reference(capture,nodes,events,reviews,tokenizer,vectors=None,*,expected_sinks=(10,11,15),expected_skipped=(12,14)):
    from agent_batch_trial import Config,MODEL,PROFILE,fresh,image_file,model_image,np,qwen3,static_program
    layout=read(capture/"layout.json");cfg=Config(**read(PROFILE)["architecture"])
    im=model_image(cfg,qwen3.Spec.from_hf(MODEL),4);m=fresh(cfg,im)
    image_file(capture/"checkpoint.bin",m,layout["area"]["end"],load=True)
    geo=dict(capacity=512,head_dim=128,layers=28,kv_heads=8)
    obs=[];messages={};skipped=[];sinks={};inputs={};generation=[0]*4
    review_by_task={r["task"]:r for r in reviews}
    for i,n in enumerate(nodes):
        deps=[j for j in range(i) if n["parents"]&(1<<j)]
        guard=n["event"] if n["kind"]!=0 else 0
        if any(j in skipped for j in deps) or (guard and
                (messages[guard&15]==messages[(guard>>4)&15])!=bool((guard>>30)&1)):
            skipped.append(i);continue
        if n["kind"]==0:messages[i]=events[n["event"]]["tokens"];continue
        ids=[v for p in n["parts"] for v in (messages[p] if isinstance(p,int) else p)]
        if n["kind"]==2:sinks[str(i)]=ids;continue
        if i in review_by_task:
            info=review_by_task[i]
            actual=tokenizer.decode(messages[info["source"]],skip_special_tokens=True)
            rendered=tokenizer.apply_chat_template([dict(role="system",content="You check engineering answers against their sources."),
                dict(role="user",content=info["head"]+actual+info["tail"])],tokenize=True,add_generation_prompt=True,enable_thinking=False)
            check(ids==rendered,"Data-dependent audit prompt differs from independent tokenizer")
        s=n["slot"];generation[s]+=1;messages[i]=[];inputs[str(i)]=ids
        for at,size in layout["slots"][s]:m.backend.write(0,at,np.zeros(size,np.uint8))
        for pos in range(0,len(ids)-1,4):
            portion=ids[pos:min(pos+4,len(ids)-1)]
            m.backend.run([static_program(im,[(s,pos+j) for j in range(len(portion))],portion)])
        pos=len(ids)-1;tok=ids[-1]
        for j in range(n["limit"]):
            m.backend.run([static_program(im,[(s,pos)],[tok],True)])
            output,=struct.unpack("<f",m.backend.read(0,im.lookup["gen"]["out"]+4*s,4).tobytes())
            logits=m.backend.read(0,im.io["logits"],im.spec.vocab*4)
            check(int(np.argmax(logits.view("<f4")))==output,"Native greedy differs from full logits")
            kv=b"".join(m.backend.read(0,at,size).tobytes() for at,size in layout["slots"][s])
            pos+=1;tok=int(output)
            digest=hashlib.sha256(logits).hexdigest()
            if vectors is not None:
                file=vectors/(digest+".f32le")
                if not file.exists():file.write_bytes(logits.tobytes())
            obs.append(dict(task=i,slot=s,generation=generation[s],index=j,position=pos,token=tok,
                logits=digest,slot_sha256=hashlib.sha256(kv).hexdigest(),valid_kv=extent_bytes(kv,pos,geo)))
            if tok in im.spec.eos:break
            messages[i].append(tok)
        print("cold reference",i,len(ids),messages[i],flush=True)
    check(skipped==list(expected_skipped) and set(sinks)==set(map(str,expected_sinks)),"Unexpected completed sinks or conditional branch")
    return dict(observations=obs,model_inputs=inputs,sinks=sinks,skipped=skipped,
                answers={k:tokenizer.decode(v,skip_special_tokens=True) for k,v in sinks.items()})
