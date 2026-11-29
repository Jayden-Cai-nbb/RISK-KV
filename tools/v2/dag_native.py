"""Measure the cold W1/W2 graphs on one continuous PicoRV32 and native openTPU."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import struct
import subprocess
from zipfile import ZipFile

from common import ROOT,read,save,sha
from w1_rtl import check,extent_bytes

REFERENCE=ROOT/"evidence/v2/cold-dag"
GEOMETRY=dict(capacity=512,head_dim=128,layers=28,kv_heads=8)
SLOT_BYTES=28*1081344
ZERO=hashlib.sha256(bytes(SLOT_BYTES)).hexdigest()
SERVICE=("tag","cycle","reads","writes","npu_cycles","mxu_advances","chunk_wait","scale_wait","row_wait","native_stall")


def natural_float(word):
    value,=struct.unpack("<f",int(word,16).to_bytes(4,"little"))
    check(value.is_integer() and 0<=value<151936,"Invalid integer on the parameter or result bus")
    return int(value)


def reference(oracle):
    path=REFERENCE/"raw.zip"
    check(sha(path)==read(REFERENCE/"summary.json")["raw_sha256"],"Changed cold numerical reference")
    with ZipFile(path) as z:
        original=json.loads(z.read("deploy/oracle.json"))
        gold=json.loads(z.read("reference/cold.json"))
    check(oracle["complete"] and all(oracle[k]==original[k] for k in ("nodes","events","reviews")),
          "A different application or event payload needs its own independent reference")
    return gold


class GraphTrace:
    def __init__(self,oracle,gold,limit):
        self.oracle=oracle
        self.gold=gold
        self.limit=limit
        self.expected=defaultdict(list)
        for row in gold["observations"]:
            self.expected[row["slot"],row["generation"]].append(row)
        self.positions=[0]*4
        self.generations=[0]*4
        self.live=[False]*4
        self.picks=defaultdict(int)
        self.pending=None
        self.commands=[]
        self.messages=defaultdict(list)
        self.tools={}
        self.joins={}
        self.published={}
        self.start=None
        self.finish=None
        self.numerics=[]
        self.done=set()
        self.live_messages={}
        self.current_outputs={}

    def rendered(self,tid):
        node=self.oracle["nodes"][tid]
        check(all(i in self.done for i in range(len(self.oracle["nodes"])) if node["parents"]&(1<<i)),
              "Native task dispatched before its actual parents completed")
        guard=node["event"]
        if guard:
            equal=self.live_messages[guard&15]==self.live_messages[(guard>>4)&15]
            check(equal==bool(guard&(1<<30)),"Output-dependent branch selected incorrectly")
        return [token for part in node["parts"] for token in (self.live_messages[part] if isinstance(part,int) else part)]

    def bind(self,fields):
        tag,op,mask=map(int,fields[:3])
        code=int(fields[3],16);insns=int(fields[4]);step=natural_float(fields[5]);binding=int(fields[6])
        inputs=fields[7:11];gs=list(map(int,fields[11:]))
        slots=[s for s in range(4) if mask&(1<<s)]
        check(self.pending is None and self.start is not None and self.finish is None and tag==len(self.commands)+1
              and mask in range(1,16) and len(gs)==4,"Overlapping or nonsequential DAG dispatch")
        rec=dict(tag=tag,op=op,mask=mask,code=code,insns=insns,step=step,binding=binding,slots=slots,owners=[])
        self.pending=rec;self.current_outputs={}
        if op==24:
            check(len(slots)==1,"Multi-owner scrub")
        else:
            count=binding&7
            check(op==9 and (binding==0 or (8<binding<=12 and len(slots)==1)) and len(slots)<=self.limit and
                  any(k[0]==(count<<8)|mask and k[1:3]==[code,insns] and step<k[3] and
                      all(self.positions[s]==k[4+s]+step for s in slots) for k in self.oracle["catalog"]),
                  "Wrong program, position or native binding")
        for i,s in enumerate(slots):
            gen=gs[s]
            if not self.live[s]:
                check(op==9 and gen==self.generations[s]+1 and self.positions[s]==0,"Uncleared generation handoff")
                self.live[s]=True;self.generations[s]=gen
            check(gen==self.generations[s] and (s,gen) in self.expected,"Stale slot or unexpected model task")
            expected=self.expected[s,gen];tid=expected[0]["task"]
            pos=self.positions[s];index=self.picks[tid]
            record=dict(slot=s,generation=gen,task=tid,position=pos)
            rec["owners"].append(record)
            if op==24:
                check(index==len(expected),"Scrub before model completion")
                continue
            prompt=self.gold["model_inputs"][str(tid)]
            if pos==0:
                check(tid not in self.done and self.rendered(tid)==prompt,"Actual messages did not compose the independent prompt")
                self.live_messages[tid]=[]
            seq=prompt+[r["token"] for r in expected[:-1]]
            vals=[natural_float(w) for w in (inputs[:count] if count else inputs[i:i+1])]
            check(vals and vals==seq[pos:pos+len(vals)] and
                  (pos+len(vals)<len(prompt) if count else pos==len(prompt)-1+index),"Actual firmware input, feedback or FEED boundary differs")
            record["input_ids"]=vals

    def event(self,line,snapshot):
        kind,*w=line.split()
        if kind=="DAG_BIND":self.bind(w);return
        if kind=="DAG_GRAPH_CHECK":
            tag,op,mask=map(int,w[:3]);p=self.pending
            check(p and [tag,op,mask]==[p[k] for k in ("tag","op","mask")] and "service" in p and
                  (op==24 or not p["binding"]),"Unexpected numerical checkpoint")
            for i,row in enumerate(p["owners"]):
                s=row["slot"];g=row["generation"];index=self.picks[row["task"]]
                expected={"slot_sha256":ZERO} if op==24 else self.expected[s,g][index]
                actual=snapshot(tag,row,expected)
                check(actual["slot_sha256"]==expected["slot_sha256"],"Complete physical slot differs at "+str((tag,s)))
                if op!=24:
                    token=natural_float(w[3+i])
                    check(token==expected["token"] and actual["logits"]==expected["logits"] and actual["valid_kv"]==expected["valid_kv"] and
                          row["position"]+1==expected["position"],"Wrong native logits, valid KV, token or position")
                    actual["token"]=token
                    self.current_outputs[s]=token
                self.numerics.append(dict(tag=tag,slot=s,generation=g,task=row["task"],**actual))
            p["checked"]=True
            return
        v=list(map(int,w))
        if kind=="DAG_START":
            check(self.start is None,"Multiple firmware starts");self.start=v
        elif kind=="DAG_TOOL":
            eid,tick=v
            check(eid not in self.tools and tick-self.start[0]==self.oracle["events"][eid]["cycles"],"Changed tool release")
            self.tools[eid]=tick
            ids=[i for i,n in enumerate(self.oracle["nodes"]) if n["kind"]==0 and n["event"]==eid]
            check(len(ids)==1,"Unknown real tool task")
            self.live_messages[ids[0]]=self.oracle["events"][eid]["tokens"];self.done.add(ids[0])
        elif kind=="DAG_ACCEPT":
            p=self.pending
            check(p and v[:3]==[p["tag"],p["mask"],p["op"]],"Physical acceptance does not match descriptor")
            p.update(accepted=v[3],instr_at_accept=v[4])
        elif kind=="DAG_CQ":
            p=self.pending
            check(p and v[:3]==[p["tag"],p["mask"],0] and v[3]>0,"Failed or mismatched CQ")
            p["available"]=p["accepted"]+v[3]
        elif kind=="DAG_SERVICE":
            p=self.pending;m=dict(zip(SERVICE,v,strict=True))
            check(m["tag"]==p["tag"] and m["cycle"]==p["available"] and m["npu_cycles"]<=p["available"]-p["accepted"] and
                  sum(m[k] for k in ("mxu_advances","chunk_wait","scale_wait","row_wait"))<=m["npu_cycles"] and
                  ((m["npu_cycles"]>0)==(p["op"]==9)),"Inconsistent NPU or native retirement sample")
            p["service"]=m
        elif kind=="DAG_CONSUME":
            p=self.pending
            check(p and v[0]==p["tag"] and v[1]>=p["available"] and "service" in p and
                  p.get("checked",False)==(p["op"]==24 or p["binding"]==0),"Premature or missing numeric consumption")
            p.update(consumed=v[1],instr_at_consume=v[2])
            for row in p["owners"]:
                s=row["slot"]
                if p["op"]==24:self.live[s]=False;self.positions[s]=0
                else:
                    self.positions[s]+=len(row["input_ids"])
                    tid=row["task"]
                    if p["binding"]==0:
                        token=self.current_outputs[s];self.picks[tid]+=1
                        if token not in (151643,151645):self.live_messages[tid].append(token)
                        if token in (151643,151645) or self.picks[tid]==self.oracle["nodes"][tid]["limit"]:
                            self.done.add(tid)
            self.commands.append(p);self.pending=None
        elif kind=="DAG_MESSAGE":
            tid,i,tok=v;check(i==len(self.messages[tid]),"Unordered application sink");self.messages[tid].append(tok)
        elif kind=="DAG_JOIN":
            tid,n=v
            check(tid not in self.joins and n==len(self.messages[tid]) and self.messages[tid]==self.gold["sinks"][str(tid)],
                  "Wrong branch or downstream application output")
            check(self.rendered(tid)==self.messages[tid],"Published sink differs from actual generated messages")
            self.done.add(tid)
            self.joins[tid]=n
        elif kind=="DAG_PUBLISHED":
            tid,tick=v;check(tid in self.joins and tid not in self.published,"Missing matching sink")
            self.published[tid]=tick
        elif kind=="DAG_PASS":self.finish=v
        else:raise ValueError("Unexpected native event "+kind)

    def result(self):
        check(self.pending is None and self.finish and len(self.tools)==4 and set(self.published)=={10,11,15} and
              self.done==set(range(len(self.oracle["nodes"])))-set(self.gold["skipped"]) and
              all(self.picks[rows[0]["task"]]==len(rows) for rows in self.expected.values()) and
              sum(c["op"]==24 for c in self.commands)==3,"Incomplete two-flow cold execution")
        n,fw,device,instr,reads,writes,last=self.finish
        check(n==len(self.commands) and fw==last-self.start[0] and device==self.commands[-1]["available"]-self.commands[0]["accepted"] and
              sum(c["service"]["reads"] for c in self.commands)==reads and sum(c["service"]["writes"] for c in self.commands)==writes,
              "End-to-end PMU does not reconcile with individual native commands")
        flows={}
        for flow,name,sink in ((0,"W1",10),(1,"W2",15)):
            first=min(t for eid,t in self.tools.items() if any(n["kind"]==0 and n["flow"]==flow and n["event"]==eid for n in self.oracle["nodes"]))
            flows[name]=dict(first_tool=first,published=self.published[sink],cycles=self.published[sink]-first,answer=self.gold["answers"][str(sink)])
        return dict(commands=n,firmware_cycles=fw,first_accept_to_final_cq=device,instructions=instr,read_bytes=reads*64,
                    write_beat_bytes=writes*64,first_tool_to_last_sink=max(self.published.values())-min(self.tools.values()),
                    flows=flows,numerical_rows=len(self.numerics),sink_tokens={str(k):v for k,v in self.messages.items()})


def run_full(a,out,report,exe,oracle,*,extra_options=(),scope="cold four-slot W1/W2 through output-dependent review, continuous RV32 and actual NPU"):
    gold=reference(oracle);trace=GraphTrace(oracle,gold,a.rows)
    cmd=[str(exe),"+dir="+str(out),"+firmware="+str(out/"firmware.hex"),"+boot","+row_limit="+str(a.rows),"+dag_case=4",
         "+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16",*extra_options]
    report.update(scope=scope,
                  deploy_sha256=sha(a.input/"summary.json"),build_sha256=sha(a.build/"summary.json"),row_limit=a.rows,
                  simulation_command=cmd,initial_image_sha256=sha(out/"dram_0.bin"),deployed_hex_sha256=sha(out/"firmware.hex"))
    save(out/"summary.json",report)
    keep=getattr(a,"save_readback",False)
    if keep:(out/"readback").mkdir()
    def live(tag,row,expected):
        s=row["slot"];slot=out/f"slot-{s}.bin";logit=out/f"logits-{s}.bin"
        data=slot.read_bytes();check(len(data)==SLOT_BYTES and logit.stat().st_size==151936*4,"Short memory snapshot")
        actual=dict(slot_sha256=hashlib.sha256(data).hexdigest())
        if "logits" in expected:actual.update(logits=sha(logit),valid_kv=extent_bytes(data,row["position"]+1,GEOMETRY))
        if keep:
            import zlib
            for h,content in [(actual["slot_sha256"],data)]+([(actual["logits"],logit.read_bytes())] if "logits" in actual else []):
                target=out/"readback"/(h+".z")
                if not target.exists():target.write_bytes(zlib.compress(content,1))
        return actual
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
    try:
        with (out/"simulation.log").open("w",encoding="utf8") as log:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith("DAG_"):continue
                log.flush()
                trace.event(line,live)
                if line.startswith("DAG_GRAPH_CHECK "):
                    save(out/"numerical.json",trace.numerics)
                    for s in trace.pending["slots"]:
                        (out/f"slot-{s}.bin").unlink();(out/f"logits-{s}.bin").unlink()
                    proc.stdin.write("+");proc.stdin.flush()
                elif line.startswith("DAG_CONSUME "):
                    r=trace.commands[-1];print("retired",r["tag"],r["mask"],r["available"],flush=True)
        check(proc.wait()==0,"Native simulation terminated")
        report["result"]=trace.result()
        save(out/"commands.json",trace.commands)
        report["artifacts"]={n:sha(out/n) for n in ("simulation.log","commands.json","numerical.json")}
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
