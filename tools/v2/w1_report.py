"""Independently collect complete W1 device timelines, numeric snapshots, and cancel-to-safe receipts."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZIP_DEFLATED, ZipFile

from common import ROOT, read, revision, save, sha
from rtl_report import add, receipt, write_csv
from w1_rtl import VERBS, check, check_snapshot, device_commands, physical_plan, qualify_free_slots


def log_events(path):
    return [(w[0],list(map(int,w[1:]))) for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("W1_") and (w:=line.split())]


def workflow_timeline(raw, calls, issued, info):
    """Tie every firmware token to its native CQ and each role's first command to its predecessors."""
    starts = [v[0] for label, v in raw if label == "W1_START"]
    check(starts == [info["workflow_start"]], "Ambiguous workflow start")
    tool_events = [{"role": v[0], "cycle": v[1]} for label, v in raw if label == "W1_TOOL"]
    check(tool_events == info["tool_events"], "Tool release differs from the device log")
    released = {event["role"]: event["cycle"] for event in tool_events}
    expected = {i: starts[0] + (call["tool_ns"] + 19) // 20 for i, call in enumerate(calls[:2])}
    check(len(tool_events) == 2 and released == expected, "W1 tool release differs from the frozen trace")

    emitted = [row for row in issued if row["token"] is not None]
    tokens = [v for label, v in raw if label == "W1_TOKEN"]
    events = []
    for i, (row, (ordinal, token, cycle)) in enumerate(zip(emitted, tokens, strict=True), 1):
        check(ordinal == i and token == row["token"] and cycle > row["consumed"], "Uncommitted firmware token")
        events.append(dict(call=row["call"], id=token, cycle=cycle))
    check(events == info["tokens"], "Firmware token receipt differs from the device log")

    roles = []
    for i, call in enumerate(calls):
        commands = [row for row in issued if row["call"] == i]
        outputs = [event for event in events if event["call"] == i]
        gate = released[i] if i < 2 else max(role["eos_published"] for role in roles)
        final = commands[-1]
        check([event["id"] for event in outputs] == call["outputs"] and final["token"] in (151643, 151645)
              and commands[0]["accepted"] >= gate, "Role did not complete the W1 dependency chain")
        roles.append(dict(role=call["role"], id=call["id"], ready_cycle=gate, first_accept=commands[0]["accepted"],
                          eos_available=final["available"], eos_consumed=final["consumed"],
                          eos_published=outputs[-1]["cycle"]))
    return roles


def collect_run(a,z,run,fixture,fw,built,id_to_gold,token_text,*,run_id=None,reference_logits=()):
    info=read(run/"summary.json")
    name=run_id or ("cancel" if info["inject_cancel"] else info["mode"])
    info=receipt(z,"runs/"+name,run)
    check(info["build_sha256"]==sha(a.build/"summary.json") and info["executable_sha256"]==built["executable_sha256"] and
          info["fixture_sha256"]==sha(a.fixture/"summary.json") and info["firmware_sha256"]==fw["firmware_sha256"] and
          info["trace_sha256"]==fixture["trace_sha256"] and info["initial_ddr_sha256"]==fixture["initial_ddr_sha256"] and
          info["native_image_sha256"]==fixture["inputs"]["dram_0.bin"] and
          (info["read_latency"],info["write_notice_lag"],info["core_hz"])==(8,12,50_000_000),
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
    states=[0,0];gens=[0,0];history=[[],[]];last_token=[None,None]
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
        check((not issued or issued[-1]["consumed"]<accepted[-1]) and
              cq[4]==int(c.get("emit",False) and c["status"]==0),"Overlapping ownership or invalid CQ token")
        check(cq[9:]==[states[slot],gens[slot],len(history[slot])],"State before CQ consumption differs from independent history")
        if op=="open":
            check(gen==gens[slot]+1 and (states[slot]==0)==(c["status"]==0),"Invalid generation transition")
        else:
            check(gen==gens[slot] and (states[slot]==1 or (op=="scrub" and states[slot]==2)),
                  "Unknown owner issued work")
        if op=="restore":
            n=c["count"]
            check(states[1-slot]==1 and gens[1-slot]==c["peer_gen"] and not history[slot] and
                  n<=len(history[1-slot]) and calls[c["call"]]["prompt"][:n]==history[1-slot][:n],
                  "Shared KV does not have the exact committed source token prefix")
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
            entry=f"numeric/logits/{m['logits_sha256']}.f32le"
            if m["logits_sha256"] not in reference_logits and entry not in z.namelist():
                add(z,entry,(run/"runtime"/f"logits-{tag}.bin").read_bytes())
        if c["status"]==0:
            if op=="open":
                states[slot]=1;gens[slot]=gen;history[slot]=[];last_token[slot]=None
            elif op=="scrub":
                states[slot]=0;history[slot]=[];last_token[slot]=None
            elif op=="restore":
                history[slot]=history[1-slot][:c["count"]]
            elif op=="compute":
                check(c["position"]==len(history[slot]),"Device ran a stale position")
                if c.get("decode"):
                    check(c["count"]==1 and last_token[slot]==calls[c["call"]]["outputs"][0],
                          "Decode did not follow the current generation's native output")
                    history[slot].append(last_token[slot])
                else:
                    ids=calls[c["call"]]["prompt"][c["position"]:c["position"]+c["count"]]
                    check(len(ids)==c["count"],"Truncated W1 prefill")
                    history[slot].extend(ids)
                if c.get("emit"):
                    last_token[slot]=m["token"]
        elif c["status"]==3:
            states[slot]=2;last_token[slot]=None
        check(m["state_after"]==states[slot] and m["committed_after"]==len(history[slot]),
              "Consumption differs from independent token state")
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
    roles=workflow_timeline(raw,calls,issued,info)
    generated=[v[1] for k,v in raw if k=="W1_TOKEN"]
    check(generated==[v for c in calls for v in c["outputs"]],"Frozen workload changed")
    answer="".join(token_text[i] for i in generated[-len(calls[-1]["outputs"]):] if i not in (151643,151645))
    check(answer==read(ROOT/"configs/v2/workloads.json")["W1"]["expected"],"Incorrect W1 business result")
    messages=[(k,v[0],v[1],struct.unpack("<f",struct.pack("<I",v[2]))[0],v[3]) for k,v in raw if k.startswith("W1_MESSAGE_")]
    check(len(messages)==4 and info["messages"]==[
          dict(kind=k.removeprefix("W1_MESSAGE_").lower(),worker=i,tag=t,token=int(value),cycle=ts)
          for k,i,t,value,ts in messages],"Incomplete Worker messages")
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
    if info["inject_cancel"]:
        can=next(v for k,v in raw if k=="W1_CANCEL");released=next(v for k,v in raw if k=="W1_RELEASE_NOTICE")
        cancelled=issued[can[0]-1]
        reject,scrub,opened,retry=issued[can[0]:can[0]+4]
        check([cancel[k] for k in ("tag","cancel_cycle","accepted_writes","retired_writes")]==can and
              [cancel[k] for k in ("tag","release_cycle","hold_cycles")]==released and
              can[2]>can[3] and can[1]<released[1]<cancelled["available"] and released[1]-can[1]>=released[2] and
              cancelled["available"]==cancel["cancelled_cq"] and cancelled["status"]==3 and
              reject["status"]==1 and reject["available"]==cancel["early_open_rejected"] and
              reject["native_read_beats"]==reject["native_write_beats"]==0 and
              scrub["op"]=="scrub" and scrub["status"]==0 and scrub["native_write_beats"]*64==geometry["layer_bytes"]*geometry["layers"] and
              opened["op"]=="open" and opened["generation"]==cancelled["generation"]+1 and retry["op"]=="restore" and
              scrub["consumed"]==cancel["safe_cycle"] and opened["consumed"]==cancel["reopened_cycle"] and
              cancel["cancel_to_safe_cycles"]==scrub["consumed"]-can[1],
              "Incomplete cancellation/retirement/scrub/new-owner chain")
        # Keep the actual dirty descriptor in the portable bundle. Both complete
        # slot images have already been verified against the expected scatter.
        length=cancelled["native_write_beats"]*64
        contents=[]
        for slot in (cancelled["slot"],1-cancelled["slot"]):
            with (run/"runtime"/f"kv-{cancelled['tag']}-{slot}.bin").open("rb") as src:
                contents.append(src.read(length))
        check(len(contents[0])==length and any(contents[0]) and contents[0]==contents[1],
              "Cancelled destination bytes differ from the pinned source")
        add(z,"numeric/cancel-retired-k.bin",contents[0])
        cancel=dict(cancel,cancel_to_cq_cycles=cancelled["available"]-can[1],
                    cancel_to_new_owner_cycles=opened["consumed"]-can[1],
                    cancelled_native_write_bytes=length,dirty_descriptor_sha256=hashlib.sha256(contents[0]).hexdigest(),
                    scrub_native_write_bytes=scrub["native_write_beats"]*64)
    data=dict(name=name,mode=info["mode"],cancel=cancel,token_ids=generated,answer=answer,commands=len(issued),
              checkpoints=len(checkpoints),jct=info["device_pmu"],stage_cycles=totals,
              firmware_and_handoff_cycles=independently[0]-sum(totals.values()),
              seconds_at_50MHz=independently[0]/info["core_hz"],
              prefill_tokens=sum(r["count"] for r in issued if r["op"]=="prefill" and r["status"]==0),
              restored_tokens=sum(r["count"] for r in issued if r["op"]=="restore" and r["status"]==0),
              native_read_bytes=sum(r["native_read_beats"] for r in issued)*64,
              native_write_beat_bytes=sum(r["native_write_beats"] for r in issued)*64,
              seed=info["seed"],stall_percent=info["stall_percent"],tool_events=info["tool_events"],
              calls=roles,messages=info["messages"],deployed_hex_sha256=info["deployed_hex_sha256"])
    return data,issued


def plot_jct(result,path):
    from matplotlib.figure import Figure
    fig=Figure(figsize=(8.0,3.5),layout="constrained")
    ax=fig.subplots()
    names=("cold","restore","cancel")
    labels=("Cold","Resident prefix","Cancel + recover")
    left=[0.0]*3
    rate=result["clock_hz"]
    for key,label,color in (("prefill","Prefill","#285f79"),("decode","Decode","#639da0"),
                            ("restore","Restore","#e5a65a"),("scrub","Scrub","#be7767"),
                            ("other","Other device cycles","#b7bbc0")):
        values=[]
        for name in names:
            row=result["measurements"][name]
            if key=="other":
                cycles=row["firmware_and_handoff_cycles"]+row["stage_cycles"]["open"]+row["stage_cycles"]["rejected"]
            else: cycles=row["stage_cycles"][key]
            values.append(cycles/rate)
        ax.barh(labels,values,left=left,label=label,color=color,height=.55)
        left=[x+y for x,y in zip(left,values)]
    for i,(name,end) in enumerate(zip(names,left)):
        check(abs(end-result["measurements"][name]["seconds_at_50MHz"])<1e-8,"Plot decomposition differs from JCT")
        ax.text(end,i,f"  {end:.3f} s",va="center",fontsize=9)
    ax.set_xlim(0,max(left)*1.13);ax.invert_yaxis()
    ax.set_xlabel("Device JCT at a 50 MHz core (seconds)")
    ax.set_title("Complete W1 on the shared compute and KV runtime")
    ax.spines[["right","top"]].set_visible(False)
    ax.legend(loc="upper center",bbox_to_anchor=(.5,-.23),ncol=5,frameon=False,fontsize=8)
    fig.savefig(path,dpi=160)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for option in ("build","fixture","firmware","formal","protocol","mutations","compat","tokenizer","output"):
        p.add_argument("--"+option,type=Path,required=True)
    p.add_argument("--runs",type=Path,nargs="+",required=True)
    p.add_argument("--plot",action="store_true")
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
        qualify_free_slots(a.fixture/"dram_0.bin",read(a.fixture/"layout.json"))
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
        check(profiles["restore"]["deployed_hex_sha256"]==profiles["cancel"]["deployed_hex_sha256"],
              "Cancellation requires the same firmware and deployment table as normal restoration")
        proofs=receipt(z,"formal",a.formal)
        for name in ("rtl/v2/rkv_context_control.sv","rtl/m1/rkv_m1_native_retirement.sv","rtl/m1/rkv_m1_memory_arbiter.sv"):
            check(proofs["sources"][name]==built["rtl_sources"][name],"Formal controller differs from measured RTL")
        for f in proofs["checks"]:
            key=f["property"]
            for suffix,h in ((".ys","script_sha256"),(".log","log_sha256")):
                src=a.formal/(key+suffix);check(sha(src)==f[h],"Changed formal result")
                add(z,"formal/"+src.name,src.read_bytes())
        for name,field in (("recovery.vcd","recovery_witness_sha256"),("recovery.ys","recovery_script_sha256"),
                           ("recovery.log","recovery_log_sha256"),("model.v","model_sha256")):
            src=a.formal/name
            check(sha(src)==proofs[field],"Changed reachable generation-2 witness or proof model")
            add(z,"formal/"+name,src.read_bytes())
        protocol=receipt(z,"protocol",a.protocol)
        check(protocol["rtl_sources"]["rtl/v2/rkv_context_control.sv"]==built["rtl_sources"]["rtl/v2/rkv_context_control.sv"],
              "Protocol test differs from the measured RTL")
        text=(a.protocol/"simulation.log").read_text()
        marker=next(l for l in text.splitlines() if "W1_CONTEXT_PROTOCOL_PASS" in l)
        check(marker==protocol["result"],"Protocol receipt differs from its observed events")
        add(z,"protocol/events.txt",(marker+"\n").encode())
        mutants=receipt(z,"mutations",a.mutations)
        by_name={m["name"]:m for m in mutants["cases"]}
        for name in ("premature_retirement","free_on_cancel"):
            m=by_name[name];log=a.mutations/name/"simulation.log"
            check(m["status"]=="detected" and m["returncode"]!=0 and m["witness"] in log.read_text() and
                  sha(log)==m["log_sha256"],"Safety mutation escaped its intended assertion")
            add(z,"mutations/"+name+".txt",(m["before"]+"\n"+m["after"]+"\n"+m["witness"]+"\n").encode())
        compat=receipt(z,"compatibility",a.compat)
        baseline=ROOT/"evidence/v2/native-rtl/n0-cycles.csv"
        with baseline.open(encoding="utf-8",newline="") as f:
            original=[r for r in csv.DictReader(f) if int(r["stall_percent"])==compat["stall_percent"]]
        for old,new in zip(original,compat["events"],strict=True):
            counters=("instructions","dispatch_to_launch_cycles","launch_to_completion_cycles","retired_read_beats",
                      "retired_write_beats","strobed_write_bytes","native_command_stall_channel_cycles")
            check(old["kv_sha256"].split()==new["kv_sha256"] and (old["logits_sha256"] or None)==new.get("logits_sha256")
                  and old["program_sha256"]==new["program_sha256"] and all(int(old[k])==new[k] for k in counters),
                  "Legacy direct path no longer reproduces the frozen experiment")
    write_csv(a.output/"commands.csv",rows)
    cold,restored,interrupted=[profiles[k]["jct"]["device_cycles"] for k in ("cold","restore","cancel")]
    result=dict(status="passed",source_commit=revision(),collector_sha256=sha(Path(__file__)),
                scope="continuous Verilator L2, one recorded W1, real native Qwen3 and RV32I, external tool release replay",
                clock_hz=50000000,measurements=profiles,paired=dict(saved_cycles=cold-restored,
                relative_reduction=1-restored/cold,cancellation_overhead_cycles=interrupted-restored),
                fixture_sha256=sha(a.fixture/"summary.json"),rtl_executable_sha256=built["executable_sha256"],
                firmware_sha256=fw["firmware_sha256"],native_image_sha256=fixture["inputs"]["dram_0.bin"],
                trace_sha256=fixture["trace_sha256"],model=fixture["model"],formal=proofs["checks"],
                compatible_n0_commands=len(original),
                artifacts={n:sha(a.output/n) for n in ("raw.zip","commands.csv")})
    if a.plot:
        plot_jct(result,a.output/"jct.png")
        result["artifacts"]["jct.png"]=sha(a.output/"jct.png")
    save(a.output/"summary.json",result)
    print("Verified complete W1",result["paired"])


if __name__=="__main__":
    main()
