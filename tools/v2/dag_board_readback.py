"""Replay the four-slot station driver using actual RTL memory bytes, observed tokens and event times."""
import argparse
import hashlib
import json
from pathlib import Path
import time
import zlib
from zipfile import ZipFile

from common import ROOT,read,save,sha
from dag_board_accept import run,VOCAB
from dag_board_kit import ABI,reference,verify as verify_kit
from dag_native import GraphTrace
from rtl_report import add,receipt
from w1_rtl import check


def recorded_layout(payload):
    fields=iter(payload.split())
    geo=[int(next(fields),16) for _ in range(7)]
    tools=[];ranges={}
    for s in range(4):
        delay,count=int(next(fields)),int(next(fields))
        tools.append((delay,[int(next(fields)) for _ in range(count)]))
        offset=0
        for _ in range(28):
            addr,n=int(next(fields),16),int(next(fields),16)
            check(addr not in ranges and n>0,"Duplicate or empty captured physical span")
            ranges[addr]=(s,offset,n);offset+=n
    check(next(fields,None) is None,"Unexpected memory map trailer")
    return geo,tools,ranges


def parse(events,numerical,oracle,gold,width):
    rows={(r["tag"],r["slot"]):r for r in numerical}
    check(len(rows)==len(numerical),"Repeated native numerical observation")
    def snapshot(tag,owner,expected):
        row=rows.pop((tag,owner["slot"]))
        check(row["generation"]==owner["generation"] and row["task"]==owner["task"] and row.get("token")==expected.get("token"),
              "Changed snapshot owner or token")
        return {k:row[k] for k in ("slot_sha256","logits","valid_kv") if k in row}
    tr=GraphTrace(oracle,gold,width)
    tokens={};signed=[]
    for line in events.splitlines():
        if line.startswith("DAG_"):
            tr.event(line,snapshot)
            if line.startswith("DAG_GRAPH_CHECK "):
                w=line.split();tokens[int(w[1])]=[int(bits,16) for bits in w[4:]]
        elif line.startswith("BOARD4_GRAPH_PASS "):
            signed.append(list(map(int,line.split()[1:])))
    result=tr.result()
    check(not rows and len(signed)==1 and signed[0][0]==len(tr.commands) and signed[0][1]==result["first_accept_to_final_cq"]
          and signed[0][3]*64==result["write_beat_bytes"],"Board-level PMU or retirement witness differs")
    return tr,tokens,signed[0],result


class RecordedStation:
    """The mailbox is a replay interface. Memory spans and result words use captured device addresses and bytes."""
    def __init__(self,trace,tokens,buffer,events,numeric,retired):
        self.tr=trace;self.tokens=tokens;self.directory=buffer;self.numeric=numeric
        self.geo,self.tools,self.ranges=recorded_layout(events)
        self.points=[c for c in trace.commands if c["tag"] in tokens]
        self.observed={(r["tag"],r["slot"]):r for r in trace.numerics}
        self.index=0;self.words={};self.configured={};self.payloads={};self.blobs={};self.read_bytes=0;self.started=False
        first=trace.commands[0]["accepted"];last=trace.commands[-1];_,fw,device,_,reads,writes,_=trace.finish
        self.pmu=(reads,writes,retired,device,last["available"]-trace.start[0],last["consumed"]-first,fw,len(trace.commands))
        self.counts=(0,sum(len(row["input_ids"]) for c in trace.commands if c["op"]==9 and c["binding"] for row in c["owners"]),
                     sum("token" in r for r in trace.numerics),sum(c["op"]==24 for c in trace.commands),0)

    def release_cpu(self):
        check([self.words[i] for i in range(4,11)]==self.geo and
              [self.configured[i] for i in range(4)]==self.tools and self.words[1]==int(self.numeric) and
              self.words[2]==self.words[22]==1 and self.words[20]==0x1f0|self.tr.limit,"Station loaded a different run")
        self.started=True

    def mailbox_write(self,at,values):
        for i,value in enumerate(values,at):
            self.words[i]=value
            if i==18:self.payloads.setdefault(self.words[16],[]).append(value)
            elif i==19:
                s=self.words[16];check(len(self.payloads[s])==value,"Incomplete tool input")
                self.configured[s]=(self.words[17],self.payloads[s].copy())
            elif i==11:
                check(self.numeric and value==self.points[self.index]["tag"],"Premature station snapshot release")
                self.index+=1;self.blobs.clear()

    def mailbox_read(self,at,n):
        if at==0 and n==3:return [ABI,0,1]
        if at==20 and n==1:return [self.words[20]]
        live=self.numeric and self.index<len(self.points)
        if at==3 and n==1:
            check(self.started,"Poll before firmware release")
            return [2|(1<<5)|(1<<10) if live else 3|(1<<13)]
        if at==43 and n==1:return [self.counts[self.words.get(43,0)]]
        if live:
            point=self.points[self.index]
            if (at,n)==(12,2):
                return [point["tag"],point["mask"]|(point["binding"]<<4)|(1<<10)|(int(point["op"]==24)<<11)]
            if (at,n)==(38,4):
                gens=[0]*4
                for row in point["owners"]:gens[row["slot"]]=row["generation"]
                return gens
        view=self.words.get(24,0)
        if at==26 and n==1:return [sum(1<<s for s in self.tr.messages)]
        if at==27 and n==1:return [len(self.tr.messages[view])]
        if at==28 and n==1:return [self.tr.messages[view][self.words[25]]]
        if at==35 and n==1:return [0x600d0002]
        if at==63 and n==1:return [0]
        if at==29 and n==2:values=(self.tr.published[view],)
        elif at==31 and n==4:values=(self.tr.start[0],self.tr.finish[-1])
        elif at==36 and n==2:values=(self.tr.tools[view],)
        elif at==44 and n==16:values=self.pmu
        else:raise ValueError(f"Unexpected station register access {at}/{n}")
        return [word for v in values for word in (v&0xffffffff,v>>32)]

    def memory_read(self,at,n):
        check(self.numeric and self.index<len(self.points),"Memory request outside an inspection")
        c=self.points[self.index];tag=c["tag"];slots=c["slots"]
        if at in self.ranges:
            slot,offset,size=self.ranges[at]
            check(n==size and slot in slots,"Station requested a different layer/slot span")
            key=self.observed[tag,slot]["slot_sha256"]
        elif at in [self.geo[2]+s*VOCAB*4 for s in slots] and n==VOCAB*4:
            slot=(at-self.geo[2])//(VOCAB*4);key=self.observed[tag,slot]["logits"];offset=0
        else:
            lane=(at-self.geo[4])//4
            check(n==4 and 0<=lane<len(slots) and at==self.geo[4]+4*lane and c["op"]==9 and not c["binding"],
                  "Unknown native output word")
            self.read_bytes+=4
            return self.tokens[tag][lane].to_bytes(4,"little")
        if key not in self.blobs:
            data=zlib.decompress((self.directory/(key+".z")).read_bytes())
            check(hashlib.sha256(data).hexdigest()==key,"Damaged physical memory readback")
            self.blobs[key]=data
        data=self.blobs[key][offset:offset+n];check(len(data)==n,"Short physical memory readback")
        self.read_bytes+=len(data);return data


def collect(a):
    verify_kit(a.kit)
    measured=read(a.run/"summary.json");layout=read(a.kit/"manifest.json")
    check(measured["status"]=="passed" and measured["case"]=="graph" and
          measured["native_image_sha256"]==layout["native_image_sha256"] and
          measured["deployed_hex_sha256"]==layout["files"]["firmware.hex"] and
          all(sha(a.run/f)==h for f,h in measured["artifacts"].items()),"Unqualified board recording")
    dep,oracle,events,_,gold,_,_=reference()
    check((a.run/"events.txt").read_bytes()==events,"Different raw device memory map")
    lines=[l for l in (a.run/"simulation.log").read_text().splitlines() if l.startswith(("DAG_","BOARD4_GRAPH_PASS "))]
    raw="\n".join(lines)+"\n";numbers=read(a.run/"numerical.json")
    trace,tokens,end,result=parse(raw,numbers,oracle,gold,measured["row_limit"])
    check(result==measured["result"] and trace.commands==read(a.run/"commands.json"),"Recorded native ownership or timing changed")
    output={}
    for label in ("numeric","perf"):
        io=RecordedStation(trace,tokens,a.run/"readback",events,label=="numeric",end[3])
        observed=run(io,a.kit,measured["row_limit"],label,time.monotonic()+300,0)
        check(observed["first_tool_to_last_sink"]==result["first_tool_to_last_sink"] and
              observed["workflow_cycles"]=={k:v["cycles"] for k,v in result["flows"].items()} and
              observed["sink_tokens"]==result["sink_tokens"],"Driver reconstructed different job or flow timing")
        output[label]=dict(readback_bytes=io.read_bytes,**observed)
    check(output["numeric"]["work_sha256"]==output["perf"]["work_sha256"] and len(output["numeric"]["checkpoints"])==len(numbers),
          "Lost hardware numerical checkpoint")
    with ZipFile(a.output/"graph-raw.zip","x") as z:
        receipt(z,"trial",a.run);add(z,"events.log",raw.encode());add(z,"numerical.json",(a.run/"numerical.json").read_bytes())
    save(a.output/"graph.json",dict(status="passed",scope="physical host checker on captured native bytes and event times through a replayed mailbox",
         raw_sha256=sha(a.output/"graph-raw.zip"),checker_sha256=sha(Path(__file__).with_name("dag_board_accept.py")),
         kit_sha256=sha(a.kit/"manifest.json"),observed=result,driver=output))
    return verify(a.output)


def verify(out):
    r=read(out/"graph.json");check(r["raw_sha256"]==sha(out/"graph-raw.zip") and
        r["checker_sha256"]==sha(Path(__file__).with_name("dag_board_accept.py")),"Changed native graph or station driver")
    _,oracle,_,_,gold,_,_=reference()
    with ZipFile(out/"graph-raw.zip") as z:
        measured=json.loads(z.read("trial/summary.json"));rows=json.loads(z.read("numerical.json"))
        trace,_,_,result=parse(z.read("events.log").decode(),rows,oracle,gold,measured["row_limit"])
    check(result==r["observed"]==measured["result"],"Changed full board-service result")
    numeric=r["driver"]["numeric"];perf=r["driver"]["perf"];points=numeric["checkpoints"]
    check(len(points)==len(rows)==17 and sum("logits" in row for row in rows)==14 and
          numeric["readback_bytes"]==17*28*1081344+14*(VOCAB*4+4) and perf["readback_bytes"]==0 and
          all(numeric[k]==perf[k] for k in ("pmu","counts","sink_tokens","workflow_cycles","work_sha256","first_tool_to_last_sink")),
          "Different native memory volume or workload")
    for seen,row in zip(points,rows,strict=True):
        check(all(seen[k]==row[k] for k in ("tag","slot","generation","slot_sha256")) and
              seen.get("token")==row.get("token") and seen.get("logits_sha256")==row.get("logits"),"Changed observed physical content")
    return dict(makespan=numeric["first_tool_to_last_sink"],workflow_cycles=numeric["workflow_cycles"],
                numerical_rows=len(points),readback_bytes=numeric["readback_bytes"],commands=len(trace.commands))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    c=sub.add_parser("collect")
    for k in ("kit","run"):c.add_argument("--"+k,type=Path,required=True)
    for cmd in (c,sub.add_parser("verify")):cmd.add_argument("--output",type=Path,required=True)
    a=p.parse_args();print(collect(a) if a.action=="collect" else verify(a.output))
