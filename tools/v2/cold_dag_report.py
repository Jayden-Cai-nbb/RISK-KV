"""Recheck multi-round inputs, native logits, zero-to-live ownership and an actual late-write retry."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZipFile
from common import ROOT,read,save,sha
from rtl_report import add,receipt
from w1_rtl import check

PRIOR=(ROOT/"evidence/v2/w1-restore-ablation/raw.zip",ROOT/"evidence/v2/four-worker-batch/raw.zip")


def digest(data):return hashlib.sha256(data).hexdigest()


def audit(z):
    spec=json.loads(z.read("deploy/oracle.json"));gold=json.loads(z.read("reference/cold.json"));actual=json.loads(z.read("execution/actual.json"))
    dep=json.loads(z.read("deploy/summary.json"));run=json.loads(z.read("execution/summary.json"))
    check(digest(z.read("deploy/firmware.hex"))==dep["deployed_hex_sha256"] and
          digest(z.read("deploy/oracle.json"))==dep["inputs"]["oracle.json"] and
          run["deploy_sha256"]==dep["original_summary_sha256"] and
          digest(z.read("execution/actual.json"))==run["actual_sha256"],"Wrong cold ROM or execution")
    order=lambda row:(row["task"],row["index"])
    check(sorted(gold["observations"],key=order)==sorted(actual["observations"],key=order),"Native output/slot differs from cold reference")
    messages={};skipped=[];picks=0
    with ZipFile(PRIOR[0]) as old1,ZipFile(PRIOR[1]) as old2:
        for i,node in enumerate(spec["nodes"]):
            parents=[j for j in range(i) if node["parents"]&(1<<j)];guard=node["event"] if node["kind"]!=0 else 0
            if any(j in skipped for j in parents) or (guard and (messages[guard&15]==messages[(guard>>4)&15])!=bool(guard&(1<<30))):
                skipped.append(i);continue
            if node["kind"]==0:
                messages[i]=spec["events"][node["event"]]["tokens"];continue
            prompt=[t for part in node["parts"] for t in (messages[part] if isinstance(part,int) else part)]
            if node["kind"]==2:
                check(actual["sinks"][str(i)]==gold["sinks"][str(i)]==prompt,"Wrong application message");continue
            outs=sorted((o for o in actual["observations"] if o["task"]==i),key=order)
            check(outs and [o["index"] for o in outs]==list(range(len(outs))) and
                  gold["model_inputs"][str(i)]==prompt and actual["inputs"][str(i)]==prompt+[o["token"] for o in outs[:-1]],"Bad dynamic model input")
            for o in outs:
                h=o["logits"];name="numeric/logits/"+h+".f32le"
                archive=next((source for source in (z,old1,old2) if name in source.namelist()),None)
                check(archive is not None,"Missing full native logits")
                raw=archive.read(name);check(len(raw)==151936*4 and digest(raw)==h and
                    max(enumerate(struct.iter_unpack("<f",raw)),key=lambda p:p[1])[0]==o["token"],"Wrong cold greedy token")
                picks+=1
            messages[i]=[o["token"] for o in outs if o["token"] not in (151643,151645)]
    check(skipped==gold["skipped"]==[12,14] and set(actual["sinks"])=={"10","11","15"} and picks==14,
          "Unqualified source-review branch")
    trace=[w.split() for w in z.read("execution/events.log").decode().splitlines()]
    issues=[w for w in trace if w[0]=="ISA_ISSUE"]
    programs=json.loads(z.read("deploy/programs.json"));gens=[0]*4;live=[False]*4;fed={};scrubs=[]
    owner=[[i for i,n in enumerate(spec["nodes"]) if n["kind"]==1 and n["slot"]==s] for s in range(4)]
    for i,(w,record) in enumerate(zip(issues,actual["accepts"],strict=True),1):
        tag,op,mask=map(int,w[1:4]);binding=int(w[7]);slots=[s for s in range(4) if mask&(1<<s)];g=list(map(int,w[12:16]))
        check(record==dict(tag=tag,op=op,mask=mask,binding=binding) and tag==i,"Non-monotone native descriptor")
        if op==24:
            check(len(slots)==1 and live[slots[0]],"Scrub of unowned slot");s=slots[0]
            check(g[s]==gens[s],"Stale scrub");live[s]=False;scrubs.append(dict(tag=tag,slot=s,generation=g[s]));continue
        address=str(int(w[4],16));h=programs[address]
        code=z.read("programs/"+h+".bin")
        check(digest(code)==h and len(code)==32*int(w[5]),"Wrong CPU-selected native program")
        tokens=[int(struct.unpack("<f",int(q,16).to_bytes(4,"little"))[0]) for q in w[8:12]]
        for j,s in enumerate(slots):
            if not live[s]:
                check(g[s]==gens[s]+1,"Reused live generation");live[s]=True;gens[s]=g[s]
            check(g[s]==gens[s],"Stale compute");tid=owner[s][g[s]-1]
            fed.setdefault(str(tid),[]).extend(tokens[:binding&7] if binding&8 else [tokens[j]])
    check(fed==actual["inputs"] and scrubs==actual["scrubs"] and len(scrubs)==3 and
          trace[-1]==["ISA_GRAPH_PASS",str(len(issues)),str(len(issues))],"Incomplete native ownership history")
    prefix=json.loads(z.read("prefix/summary.json"));retry=json.loads(z.read("retry/summary.json"))
    check(len(prefix["observed"])==2 and all(len(o["tokens"])==4 for o in prefix["observed"]) and
          retry["checks"]==[[2,1],[3,2],[4,2]] and retry["release"][0][1]==127 and
          [c[2] for c in retry["receipts"]]==[3,0,0,0],"Lost genuine RTL acceptance of input binding or retry")
    return dict(functional_dispatches=len(issues),feed_dispatches=sum(x["binding"]&8!=0 and x["op"]==9 for x in actual["accepts"]),
                model_tasks=len(gold["model_inputs"]),verified_outputs=picks,matched_scrubs=len(scrubs),answers=gold["answers"],
                skipped=skipped,cold_prefix_rtl_commands=len(prefix["observed"]),retry_rtl_commands=4,
                final_write_notice_held_cycles=retry["release"][0][1])


def verify(out):
    r=read(out/"summary.json");check(sha(out/"raw.zip")==r["raw_sha256"] and [sha(p) for p in PRIOR]==r["prior_sha256"],"Changed cold evidence")
    with ZipFile(out/"raw.zip") as z:check(audit(z)==r["result"],"Changed multi-round result")
    return r["result"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for k in ("deploy","reference","run","compare","prefix","retry","output"):c.add_argument("--"+k,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
        with ZipFile(out/"raw.zip","x") as z,ZipFile(PRIOR[0]) as old1,ZipFile(PRIOR[1]) as old2:
            dep=receipt(z,"deploy",a.deploy);ref=receipt(z,"reference",a.reference);run=receipt(z,"execution",a.run)
            cmp=receipt(z,"compare",a.compare);receipt(z,"prefix",a.prefix);receipt(z,"retry",a.retry)
            check(sha(a.deploy/"dram_0.bin")==dep["inputs"]["dram_0.bin"] and cmp["cold_sha256"]==ref["cold_sha256"] and
                  cmp["actual_sha256"]==run["actual_sha256"],"Independent reference and actual run are not matched")
            for prefix,path,files in (("deploy",a.deploy,("firmware.hex","oracle.json","events.txt")),("reference",a.reference,("cold.json",)),
                                      ("execution",a.run,("actual.json",))):
                for name in files:add(z,prefix+"/"+name,(path/name).read_bytes())
            for label,folder,marker in (("execution",a.run,"ISA_"),("prefix",a.prefix,"DAG_"),("retry",a.retry,"DAG_")):
                f=folder/("events.log" if label=="execution" else "simulation.log")
                add(z,label+"/events.log",("\n".join(l for l in f.read_text().splitlines() if l.startswith(marker))+"\n").encode())
            addresses={}
            with (a.deploy/"dram_0.bin").open("rb") as image:
                for k in read(a.deploy/"oracle.json")["catalog"]:
                    if str(k[1]) in addresses:continue
                    image.seek(k[1]);buf=image.read(k[2]*32)
                    # Board image stores big-endian words; archive ordinary native instruction words.
                    code=b"".join(struct.pack("<I",w) for (w,) in struct.iter_unpack(">I",buf));h=digest(code)
                    if h not in addresses.values():add(z,"programs/"+h+".bin",code)
                    addresses[str(k[1])]=h
            add(z,"deploy/programs.json",json.dumps(addresses,sort_keys=True).encode())
            for f in sorted((a.reference/"numeric").glob("*.f32le")):
                name="numeric/logits/"+f.name
                if name not in old1.namelist() and name not in old2.namelist():add(z,name,f.read_bytes())
        with ZipFile(out/"raw.zip") as z:result=audit(z)
        save(out/"summary.json",dict(status="passed",scope="full cold RV32/ISA functional graph plus targeted actual native RTL input and late-write retry",
             raw_sha256=sha(out/"raw.zip"),prior_sha256=[sha(p) for p in PRIOR],result=result));print(result)
    else:print(verify(a.evidence))
