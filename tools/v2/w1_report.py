"""Independently collect complete W1 device timelines, numeric snapshots, and cancel-to-safe receipts."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZIP_DEFLATED, ZipFile

from common import ROOT, read, revision, save, sha
from rtl_report import add, receipt, write_csv
from w1_rtl import VERBS, check, check_snapshot, device_commands, physical_plan


def log_events(path):
    return [(w[0],list(map(int,w[1:]))) for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("W1_") and (w:=line.split())]


def collect_run(a,z,run,fixture,fw,built,id_to_gold,token_text):
    info=read(run/"summary.json")
    name="cancel" if info["inject_cancel"] else info["mode"]
    info=receipt(z,"runs/"+name,run)
    check(info["build_sha256"]==sha(a.build/"summary.json") and info["executable_sha256"]==built["executable_sha256"] and
          info["fixture_sha256"]==sha(a.fixture/"summary.json") and info["firmware_sha256"]==fw["firmware_sha256"] and
          info["trace_sha256"]==fixture["trace_sha256"] and info["initial_ddr_sha256"]==fixture["initial_ddr_sha256"],
          "Unpaired device or numerical identity")
    check(sha(run/"simulation.log")==info["log_sha256"] and sha(run/"runtime/firmware.hex")==info["deployed_hex_sha256"],
          "Changed firmware or simulator log")
    add(z,f"runs/{name}/firmware.hex",(run/"runtime/firmware.hex").read_bytes())
    raw=log_events(run/"simulation.log")
    add(z,f"runs/{name}/events.log",("\n".join(label+" "+" ".join(map(str,v)) for label,v in raw)+"\n").encode())
    check(raw[-1][0]=="W1_FINISH","Missing final firmware result")
    geometry=read(a.fixture/"layout.json")
    calls=read(a.fixture/info["mode"]/"calls.json")
    expected=physical_plan(device_commands(read(a.fixture/info["mode"]/"commands.json")),info["inject_cancel"])
    arena=read(a.fixture/"arena.json")
    zero=hashlib.sha256(bytes(geometry["layers"]*geometry["layer_bytes"])).hexdigest()
    known=[zero,zero]
    checkpoints={v[0] for label,v in raw if label=="W1_CHECK"}
    accepts=[v for label,v in raw if label=="W1_ACCEPT"]
    results=[v for label,v in raw if label=="W1_CQ"]
    acks=[v for label,v in raw if label=="W1_ACK"]
    totals={k:0 for k in ("open","prefill","decode","restore","scrub","rejected")}
    issued=[]
    for c,m,accepted,cq,ack in zip(expected,info["commands"],accepts,results,acks,strict=True):
        tag,op,slot,gen=c["tag"],c["op"],c["slot"],c["gen"]
        prog=c.get("program")
        code=arena["addresses"].get(prog,0)
        count=(a.fixture/"programs"/(prog+".bin")).stat().st_size//32 if prog else 0
        check(accepted[:-1]==[tag,VERBS.index(op),slot,gen,c.get("peer_gen",0),c["position"],c["count"],code,
                              count,c.get("logits_addr",0),int(c.get("emit",False))],"Raw accepted command differs")
        check(cq[:4]==[tag,slot,gen,c["status"]] and ack[0]==tag and accepted[-1]<cq[6]<=ack[1] and
              (accepted[-1],cq[6],ack[1],cq[7],cq[8])==(m["accepted"],m["available"],m["consumed"],
                m["native_read_beats"],m["native_write_beats"]),"CQ, consume or native counters differ from raw records")
        stage=("decode" if c.get("decode") else "prefill") if op=="compute" else op
        if c["status"]==1: stage="rejected"
        totals[stage]+=cq[6]-accepted[-1]
        if op=="restore" or (op=="scrub" and c["status"]==0) or c.get("emit"):
            check(tag in checkpoints,"Missing numeric checkpoint")
            observations=check_snapshot(run/"runtime",c,m,geometry,known)
            check(all(m[k]==v for k,v in observations.items()),"Numeric receipt differs from raw DDR")
        if c.get("emit"):
            local=1 if c.get("decode") else 0
            reference=id_to_gold[calls[c["call"]]["id"]]
            check(struct.unpack("<f",struct.pack("<I",cq[5]))[0]==m["token"] and m["logits_sha256"]==
                  reference["logits_sha256"][local] and m["valid_kv_sha256"]==reference["valid_kv_sha256"][local],
                  "Device greedy, full logits or effective KV differs from the independent cold reference")
        issued.append(dict(run=name,tag=tag,call=c["call"],op=stage,slot=slot,generation=gen,status=c["status"],
                           position=c["position"],count=c["count"],accepted=accepted[-1],available=cq[6],consumed=ack[1],
                           native_read_beats=cq[7],native_write_beats=cq[8],token=m.get("token"),program=prog,
                           logits_sha256=m.get("logits_sha256"),valid_kv_sha256=m.get("valid_kv_sha256")))
    start=next(v[0] for k,v in raw if k=="W1_START")
    finish=raw[-1][1][0]
    pmu=[v for k,v in raw if k=="W1_PMU"]
    independently=[results[-1][6]-accepts[0][-1],results[-1][6]-start,acks[-1][1]-accepts[0][-1],finish-start]
    keys=("device_cycles","with_tool_release_cycles","first_to_consume_cycles","start_to_firmware_finish_cycles")
    check(pmu==[independently] and [info["device_pmu"][k] for k in keys]==independently,"Device PMU mismatch")
    generated=[v[1] for k,v in raw if k=="W1_TOKEN"]
    check(generated==[v for c in calls for v in c["outputs"]],"Frozen workload changed")
    answer="".join(token_text[i] for i in generated[-len(calls[-1]["outputs"]):] if i not in (151643,151645))
    check(answer==read(ROOT/"configs/v2/workloads.json")["W1"]["expected"],"Incorrect W1 business result")
    messages=[(k,v[0],v[1],struct.unpack("<f",struct.pack("<I",v[2]))[0],v[3]) for k,v in raw if k.startswith("W1_MESSAGE_")]
    check(len(messages)==4,"Incomplete Worker messages")
    for worker in (0,1):
        writes=[v for v in messages if v[0]=="W1_MESSAGE_WRITE" and v[1]==worker]
        reads=[v for v in messages if v[0]=="W1_MESSAGE_READ" and v[1]==worker]
        pos=geometry["message_positions"][worker]
        check(len(writes)==len(reads)==1 and writes[0][3]==reads[0][3]==calls[worker]["outputs"][0] and
              expected[writes[0][2]-1]["call"]==worker,"Incorrect Worker transfer")
        consumer=expected[reads[0][2]-1]
        check(consumer["call"]==2 and consumer["position"]<=pos<consumer["position"]+consumer["count"],
              "Reducer did not read the message in its consuming chunk")
    cancel=info["cancellation"]
    if name=="cancel":
        can=next(v for k,v in raw if k=="W1_CANCEL");released=next(v for k,v in raw if k=="W1_RELEASE_NOTICE")
        cancelled=issued[can[0]-1]
        reject,scrub,opened,retry=issued[can[0]:can[0]+4]
        check(can[2]>can[3] and can[1]<released[1]<cancelled["available"] and released[1]-can[1]>=released[2] and
              cancelled["status"]==3 and reject["status"]==1 and reject["native_write_beats"]==0 and
              scrub["op"]=="scrub" and scrub["status"]==0 and scrub["native_write_beats"]*64==geometry["layer_bytes"]*geometry["layers"] and
              opened["op"]=="open" and opened["generation"]==cancelled["generation"]+1 and retry["op"]=="restore" and
              scrub["consumed"]==cancel["safe_cycle"] and opened["consumed"]==cancel["reopened_cycle"],
              "Incomplete cancellation/retirement/scrub/new-owner chain")
        cancel=dict(cancel,cancel_to_cq_cycles=cancelled["available"]-can[1],
                    cancel_to_new_owner_cycles=opened["consumed"]-can[1])
    data=dict(name=name,mode=info["mode"],cancel=cancel,token_ids=generated,answer=answer,commands=len(issued),
              checkpoints=len(checkpoints),jct=info["device_pmu"],stage_cycles=totals,
              firmware_and_handoff_cycles=independently[0]-sum(totals.values()),
              seconds_at_50MHz=independently[0]/info["core_hz"],
              prefill_tokens=sum(r["count"] for r in issued if r["op"]=="prefill" and r["status"]==0),
              restored_tokens=sum(r["count"] for r in issued if r["op"]=="restore" and r["status"]==0),
              native_read_bytes=sum(r["native_read_beats"] for r in issued)*64,
              native_write_beat_bytes=sum(r["native_write_beats"] for r in issued)*64,
              seed=info["seed"],stall_percent=info["stall_percent"],tool_events=info["tool_events"],messages=info["messages"])
    return data,issued


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for option in ("build","fixture","firmware","formal","protocol","mutations","tokenizer","output"):
        p.add_argument("--"+option,type=Path,required=True)
    p.add_argument("--runs",type=Path,nargs="+",required=True)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    rows=[];profiles={}
    with ZipFile(a.output/"raw.zip","x",compression=ZIP_DEFLATED) as z:
        built=receipt(z,"rtl",a.build);fixture=receipt(z,"fixture",a.fixture);fw=receipt(z,"firmware",a.firmware)
        check(sha(a.build/"obj/Vtb_w1_runtime")==built["executable_sha256"] and
              sha(a.firmware/"firmware.bin")==fw["firmware_sha256"],"Changed executable or RV32I program")
        add(z,"firmware/firmware.bin",(a.firmware/"firmware.bin").read_bytes())
        for name,digest in fixture["inputs"].items():
            name=name.replace("\\","/")
            src=a.fixture/name
            check(sha(src)==digest,"Changed W1 fixture asset: "+name)
            if name!="dram_0.bin":add(z,"fixture/"+name,src.read_bytes())
        for key in read(a.fixture/"arena.json")["addresses"]:
            code=(a.fixture/"programs"/(key+".bin")).read_bytes()
            check(hashlib.sha256(code).hexdigest()==key,"Program digest mismatch")
            add(z,"fixture/programs/"+key+".bin",code)
        with ZipFile(ROOT/"evidence/v2/first-round/traces.zip") as original:
            check(hashlib.sha256(original.read("isa/W1/workload.jsonl")).hexdigest()==fixture["trace_sha256"],"Unrelated W1 recording")
        check(sha(a.tokenizer)==fixture["model"]["files"]["tokenizer.json"],"Incorrect tokenizer")
        vocab=read(a.tokenizer)["model"]["vocab"]
        token_text={value:key for key,value in vocab.items() if key.isascii()}
        gold={v["id"]:v for v in read(ROOT/"evidence/v2/first-round/measurements.json")["prefix_trial"]["cold"]}
        for path in a.runs:
            data,cmds=collect_run(a,z,path,fixture,fw,built,gold,token_text)
            check(data["name"] not in profiles,"Duplicate W1 condition")
            profiles[data["name"]]=data;rows.extend(cmds)
        check(set(profiles)=={"cold","restore","cancel"} and len({(r["seed"],r["stall_percent"]) for r in profiles.values()})==1,
              "Missing paired execution")
        proofs=receipt(z,"formal",a.formal)
        for f in proofs["checks"]:
            key=f["property"]
            for suffix,h in ((".ys","script_sha256"),(".log","log_sha256")):
                src=a.formal/(key+suffix);check(sha(src)==f[h],"Changed formal result")
                add(z,"formal/"+src.name,src.read_bytes())
        check(sha(a.formal/"recovery.vcd")==proofs["recovery_witness_sha256"],"Missing reachable generation-2 witness")
        for name in ("recovery.vcd","recovery.ys","recovery.log","model.v"):
            add(z,"formal/"+name,(a.formal/name).read_bytes())
        receipt(z,"protocol",a.protocol)
        text=(a.protocol/"simulation.log").read_text()
        marker=next(l for l in text.splitlines() if "W1_CONTEXT_PROTOCOL_PASS" in l)
        add(z,"protocol/events.txt",(marker+"\n").encode())
        mutants=receipt(z,"mutations",a.mutations)
        by_name={m["name"]:m for m in mutants["cases"]}
        for name in ("premature_retirement","free_on_cancel"):
            m=by_name[name];log=a.mutations/name/"simulation.log"
            check(m["status"]=="detected" and m["returncode"]!=0 and m["witness"] in log.read_text() and
                  sha(log)==m["log_sha256"],"Safety mutation escaped its intended assertion")
            add(z,"mutations/"+name+".txt",(m["before"]+"\n"+m["after"]+"\n"+m["witness"]+"\n").encode())
    write_csv(a.output/"commands.csv",rows)
    cold,restored,interrupted=[profiles[k]["jct"]["device_cycles"] for k in ("cold","restore","cancel")]
    result=dict(status="passed",source_commit=revision(),collector_sha256=sha(Path(__file__)),
                scope="continuous Verilator L2, one recorded W1, real native Qwen3 and RV32I, external tool release replay",
                clock_hz=50000000,measurements=profiles,paired=dict(saved_cycles=cold-restored,
                relative_reduction=1-restored/cold,cancellation_overhead_cycles=interrupted-restored),
                fixture_sha256=sha(a.fixture/"summary.json"),rtl_executable_sha256=built["executable_sha256"],
                firmware_sha256=fw["firmware_sha256"],model=fixture["model"],formal=proofs["checks"],
                artifacts={n:sha(a.output/n) for n in ("raw.zip","commands.csv")})
    save(a.output/"summary.json",result)
    print("Verified complete W1",result["paired"])


if __name__=="__main__":
    main()
