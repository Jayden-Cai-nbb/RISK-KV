"""Run or compare the complete W1/W2 graphs on one qualified four-slot VU440 personality."""
import argparse
from collections import Counter,defaultdict
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
from zipfile import ZipFile

from board_accept import bridge_traffic,measure_clock,open_station
from common import ROOT,read,save,sha
from dag_board_kit import ABI,EVIDENCE,reference,verify
from w1_rtl import check,extent_bytes

VOCAB=151936


def load_mailbox(io,geo,oracle,width,case):
    wr=lambda w,*v:io.mailbox_write(w,v)
    check(io.mailbox_read(0,3)[::2]==[ABI,1],"Independent cold DAG incarnation required")
    wr(4,*geo)
    for e in oracle["events"]:
        wr(16,e["event"]);wr(17,e["cycles"])
        for token in e["tokens"]:wr(18,token)
        wr(19,len(e["tokens"]))
    mode=0x1f0|width;wr(20,mode);check(io.mailbox_read(20,1)==[mode],"Wrong actual DAG width or tool mode")
    wr(22,1);wr(1,int(case!="perf"))
    if case=="retry":
        # First ready Worker is task 3, slot 1, physical tag and generation 1.
        wr(14,1,1<<(16+3));wr(60,1,1,1)
    wr(43,0);wr(2,1);io.release_cpu()


def u64(words):
    check(len(words)%2==0,"Partial 64-bit mailbox sample")
    return [lo+(hi<<32) for lo,hi in zip(words[::2],words[1::2],strict=True)]


def run(io,kit,width,case,deadline,poll):
    _,oracle,_,_,gold,_,geo=reference();layout=read(kit/"layout.json")
    checkpoints=[];outputs=Counter();scrubs=[];failed=[];seen=set()
    reference_rows=defaultdict(list)
    for row in gold["observations"]:
        g=row["generation"]+int(case=="retry" and row["slot"]==1)
        reference_rows[row["slot"],g].append(row)
    if case=="retry":
        with ZipFile(EVIDENCE/"raw.zip") as z:
            cancelled_prefix=next(r["slot_sha256"] for r in json.loads(z.read("prefix/summary.json"))["observed"]
                                  if r["slot"]==1 and r["position"]==0)
    rd=io.mailbox_read
    wr=lambda w,*v:io.mailbox_write(w,v)
    load_mailbox(io,geo,oracle,width,case)
    while time.monotonic()<deadline:
        flags,=rd(3,1)
        check(not flags&(1<<7),f"Isolated DAG board; firmware error {rd(43,1)[0]:#x}")
        if flags&(1<<10) and not flags&(1<<11):
            tag,meta=rd(12,2);mask=meta&15;binding=(meta>>4)&15;status=(meta>>8)&3;scrub=bool(meta&(1<<11))
            check(tag not in seen and flags&(1<<5) and meta&(1<<10) and mask,"Missing stable numerical read grant")
            seen.add(tag);gens=rd(38,4);slots=[s for s in range(4) if mask&(1<<s)]
            if status:
                check(case=="retry" and (tag,slots,gens[1],status)==(1,[1],1,3),"Unmatched cancellation")
                failed.append(tag)
            for i,s in enumerate(slots):
                data=b"".join(io.memory_read(at,n) for at,n in layout["slots"][s])
                h=hashlib.sha256(data).hexdigest();entry=dict(tag=tag,slot=s,generation=gens[s],status=status,scrub=scrub,slot_sha256=h)
                if status==3:check(h==cancelled_prefix,"Cancelled first FEED differs from the independent four-token KV")
                elif scrub:
                    check(not any(data) and len(slots)==1,"Dirty or multi-slot scrub")
                    scrubs.append((s,gens[s]))
                elif status==0:
                    key=(s,gens[s]);check(binding==0 and key in reference_rows and outputs[key]<len(reference_rows[key]),"Unexpected output owner")
                    ref=reference_rows[key][outputs[key]]
                    logits=io.memory_read(geo[2]+s*VOCAB*4,VOCAB*4)
                    token,=struct.unpack("<f",io.memory_read(geo[4]+4*i,4))
                    check(h==ref["slot_sha256"] and hashlib.sha256(logits).hexdigest()==ref["logits"] and token==ref["token"] and
                          extent_bytes(data,ref["position"],dict(capacity=512,head_dim=128,layers=28,kv_heads=8))==ref["valid_kv"],
                          "Physical logits, greedy output or valid KV differs")
                    if case=="retry" and s==1:check((1,1) in scrubs,"Retry reused slot before its first generation scrubbed")
                    outputs[key]+=1;entry.update(task=ref["task"],token=int(token),logits_sha256=ref["logits"])
                checkpoints.append(entry)
            wr(11,tag)
        if flags&7==3 and flags&(1<<13):break
        time.sleep(poll)
    else:raise TimeoutError("Timed out waiting for complete cold DAGs")
    check(rd(35,1)==[0x600d0002] and rd(26,1)==[sum(1<<int(k) for k in gold["sinks"])],"Wrong application output branches")
    sink_tokens={};sink_ticks={};tool_ticks={}
    for k,expected in gold["sinks"].items():
        wr(24,int(k));length,=rd(27,1);check(length==len(expected),"Wrong variable output length")
        sink_tokens[k]=[]
        for i in range(length):wr(25,i);sink_tokens[k]+=rd(28,1)
        check(sink_tokens[k]==expected,"Actual DAG sink contents differ")
        sink_ticks[k],=u64(rd(29,2))
    start,finish=u64(rd(31,4))
    for e in oracle["events"]:
        i=e["event"];wr(24,i);tool_ticks[i],=u64(rd(36,2))
        check(tool_ticks[i]-start==e["cycles"],"Changed tool service delay")
    counts={}
    for i,k in enumerate(("feed_tokens","generated_tokens","scrubs","cancelled_commands"),1):
        wr(43,i);counts[k],=rd(43,1)
    wr(43,0)
    check(counts==dict(feed_tokens=sum(len(p)-1 for p in gold["model_inputs"].values()),generated_tokens=len(gold["observations"]),
          scrubs=3+int(case=="retry"),cancelled_commands=int(case=="retry")),"Changed logical work or recovery count")
    keys=("read_beats","write_beats","retired_writes","device_cycles","with_tools_cycles","through_consume_cycles","firmware_cycles","dispatches")
    pmu=dict(zip(keys,u64(rd(44,16)),strict=True))
    check(pmu["firmware_cycles"]==finish-start and pmu["firmware_cycles"]>=pmu["through_consume_cycles"]>=pmu["device_cycles"]>0 and
          pmu["firmware_cycles"]>=pmu["with_tools_cycles"]>=pmu["device_cycles"] and pmu["read_beats"]>0 and
          pmu["write_beats"]==pmu["retired_writes"]>0 and all(start<=t<=finish for t in sink_ticks.values()) and
          sink_ticks["11"]<=sink_ticks["15"] and bool(flags&(1<<12))==(case=="retry"),"Incoherent board PMU")
    debt,=rd(63,1)
    if case!="perf":
        expected_scrubs=[(s,g) for s in range(4) for g in range(1,max(k[1] for k in reference_rows if k[0]==s))]
        check(all(outputs[k]==len(v) for k,v in reference_rows.items()) and Counter(scrubs)==Counter(expected_scrubs) and
              len(failed)==int(case=="retry") and (case!="retry" or debt>0),"Missing numerical check or in-flight retry")
    signature=hashlib.sha256(json.dumps([gold["model_inputs"],gold["observations"],sink_tokens,counts["feed_tokens"],counts["generated_tokens"]],
                                       sort_keys=True,separators=(",",":")).encode()).hexdigest()
    durations=dict(W1=sink_ticks["10"]-min(tool_ticks[i] for i in (0,1)),W2=sink_ticks["15"]-min(tool_ticks[i] for i in (2,3)))
    check(min(durations.values())>0,"Application published before its tool release")
    return dict(work_sha256=signature,checkpoints=checkpoints,counts=counts,pmu=pmu,sink_tokens=sink_tokens,sink_ticks=sink_ticks,
        tool_ticks=tool_ticks,workflow_cycles=durations,first_tool_to_last_sink=max(sink_ticks.values())-min(tool_ticks.values()),
        cancel_outstanding_writes=debt,read_bytes=64*pmu["read_beats"],write_beat_bytes=64*pmu["write_beats"])


def compare(left,right):
    a,b=[read(p/"summary.json") for p in (left,right)]
    check(all(r["status"]=="passed" and r["case"]=="perf" for r in (a,b)) and [a["rows"],b["rows"]]==[1,4] and
          a["incarnation"]!=b["incarnation"] and all(a[k]==b[k] for k in ("experiment_id","target_serial","bit_sha256","ltx_sha256",
          "firmware_sha256","kit_sha256","core_hz","work_sha256","counts","sink_tokens")),"Unmatched physical cold graphs")
    x,y=[r["first_tool_to_last_sink"] for r in (a,b)]
    return dict(baseline_cycles=x,candidate_cycles=y,saved_cycles=x-y,saved_percent=100*(x-y)/x,
                workflow_saved_cycles={k:a["workflow_cycles"][k]-b["workflow_cycles"][k] for k in ("W1","W2")},
                native_read_byte_delta=b["read_bytes"]-a["read_bytes"],baseline_seconds=a["seconds"],candidate_seconds=b["seconds"],
                saved_seconds_bounds=[a["seconds_bounds"][0]-b["seconds_bounds"][1],a["seconds_bounds"][1]-b["seconds_bounds"][0]])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    r=s.add_parser("run")
    for k in ("platform","kit","output"):r.add_argument("--"+k,type=Path,required=True)
    r.add_argument("--rows",type=int,choices=(1,4),required=True);r.add_argument("--case",choices=("numeric","retry","perf"),required=True)
    r.add_argument("--timeout",type=float,default=14400);r.add_argument("--clock-window",type=float,default=2)
    c=s.add_parser("compare")
    for k in ("baseline","candidate"):c.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args()
    if a.action=="compare":print(compare(a.baseline,a.candidate));sys.exit(0)
    check(a.timeout>0 and a.clock_window>0,"Invalid measurement window");verify(a.kit)
    sys.path.insert(0,str(ROOT/"tools/m1"));from board_binding import load_profile
    cfg=load_profile(a.platform);check(cfg.get("personality")=="dag4","Wrong bitstream personality")
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report={k:cfg[k] for k in ("bit_sha256","ltx_sha256","firmware_sha256","experiment_id","target_serial","core_hz")}
    report.update(status="running",rows=a.rows,case=a.case,kit_sha256=sha(a.kit/"manifest.json"));save(out/"summary.json",report);io=None
    try:
        io=open_station(cfg,a.kit);report["incarnation"]=io.receipt["incarnation"]
        clock=measure_clock(io,a.clock_window);report["clock_measurement"]=clock
        report.update(run(io,a.kit,a.rows,a.case,time.monotonic()+a.timeout,.05))
        report["bridge"]=bridge_traffic(clock["last"],io.observe(),report["pmu"])
        cycles=report["first_tool_to_last_sink"];report["seconds"]=cycles/clock["estimate_hz"]
        report["seconds_bounds"]=[cycles/clock["upper_hz"],cycles/clock["lower_hz"]];report["status"]="passed"
    except BaseException as exc:report.update(status="failed",error=str(exc));raise
    finally:
        if io:io.close()
        save(out/"summary.json",report)
