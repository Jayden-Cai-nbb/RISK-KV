"""Measure complete W1 on one RV32I/runtime/NPU/copy/native-memory RTL instance."""
import argparse
import hashlib
import math
from array import array
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time

from common import ROOT, manifest, read, save, sha
from kv_copy_rtl import firmware as compile_firmware
from n0_rtl import compile_sim, rtl_sources, swap_words
from mxu_columns import select as select_columns,identities

TOP="tb_w1_runtime"
VERBS=("open","compute","restore","scrub")
RESTORE_PATHS=("auto","flat","strided")
PROFILE_FIELDS=("instructions","status_wait_cycles","segment_wait_cycles","other_mmio_wait_cycles",
                "mmio_transfers","shape_writes","segment_submissions","copy_descriptors","vertical_descriptors",
                "source_reads","destination_rmw_reads","copy_writes","strobed_write_bytes","fences",
                "native_read_beats","native_write_beats","descriptor_idle_cycles")
NPU_FIELDS=("run_cycles","mxu_demand","mxu_advances","mxu_chunk_wait","mxu_scale_wait","mxu_drain_wait",
            "issue_b_wait","issue_a_wait","bq_full_wait","bq_asymmetric_wait","tmem_mxu_deny",
            "native_stall_cycles","native_stall_channel_cycles","matrix_read_beats","scale_read_beats",
            "static_read_beats","other_read_beats","mxu_matrix_chunks","mxu_other_chunks")


def sources():
    files=[p for p in rtl_sources() if p.name!="tb_n0_rtl.sv"]
    files.extend(ROOT/p for p in ("vendor/picorv32/picorv32.v","rtl/m1/rkv_m1_memory_arbiter.sv",
                 "rtl/v2/rkv_kv_copy.sv","rtl/v2/rkv_context_control.sv","rtl/v2/rkv_context_mmio.sv",
                 "rtl/v2/rkv_context_maintenance.sv","rtl/v2/rkv_workflow_pmu.sv","rtl/v2/rkv_workflow_backend.sv",
                 "rtl/v2/rkv_v2_rv32.sv","tb/v2/w1_rv32.sv","tb/v2/w1_restore_monitor.sv","tb/v2/w1_prefill_monitor.sv","tb/v2/tb_w1_runtime.sv"))
    return list(dict.fromkeys(files))


def build(args,out,report):
    flags=["-CFLAGS","-O3 -march=native"]
    report["native_queue_depth"]=args.native_queue_depth
    report["max_prefill_rows"]=args.max_prefill_rows
    if args.max_prefill_rows!=4:
        flags.append("-GMAX_ROWS="+str(args.max_prefill_rows))
    if args.native_queue_depth==32:
        flags.append("+define+RKV_W1_NATIVE_Q32")
    report["mxu_columns"]=args.mxu_columns
    compile_sim(args,out,report,TOP,select_columns(sources(),out,args.mxu_columns,create=True),flags)


def firmware(args,out,report):
    compile_firmware(args,out,report,ROOT/"firmware/v2/w1_runtime.c")


def protocol(args,out,report):
    top="tb_context_control"
    exe=compile_sim(args,out,report,top,[ROOT/"rtl/v2/rkv_context_control.sv",ROOT/f"tb/v2/{top}.sv"])
    with (out/"simulation.log").open("w") as log:
        subprocess.run([str(exe)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=60)
    rows=[l for l in (out/"simulation.log").read_text().splitlines() if l.startswith("W1_CONTEXT_PROTOCOL_PASS ")]
    check(len(rows)==1,"Missing context cancellation/retirement validation")
    report["result"]=rows[0]


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def qualify_free_slots(image, geometry):
    """Cold reset grants FREE only for fully zero private extents in the qualified initial image."""
    with image.open("rb") as src:
        for slot,ranges in enumerate(geometry["slots"]):
            for addr,size in ranges:
                src.seek(addr)
                block=src.read(size)
                check(len(block)==size and not block.strip(b"\0"), f"Slot {slot} has no clean startup qualification")


def device_commands(captured):
    """ISA lifecycle records the pre-operation owner. OPEN on the wire requests its successor."""
    generations=[0,0]
    rows=[]
    for record in captured:
        c=dict(record)
        s=c["slot"]
        check(c["gen"]==generations[s],"Capture uses an inconsistent slot generation")
        if c["op"]=="open":
            generations[s]+=1
            c["gen"]=generations[s]
        if c["op"]=="restore":
            check(c["peer_gen"]==generations[1-s],"Restore refers to a stale source")
        rows.append(c)
    return rows


def physical_plan(commands, inject):
    """Independent expected identities, including the firmware's conditional dirty-slot recovery."""
    rows=[]
    extra=[0,0]
    injected=False
    for original in commands:
        c=dict(original)
        s=c["slot"]
        c["gen"]+=extra[s]
        c["peer_gen"]=c.get("peer_gen",0)+extra[1-s]
        if inject and c["op"]=="restore" and not injected:
            injected=True
            rows.append({**c,"status":3,"cancelled_restore":True})
            for op,gen,status in (("open",c["gen"]+1,1),("scrub",c["gen"],0),("open",c["gen"]+1,0)):
                rows.append(dict(op=op,slot=s,gen=gen,peer_gen=0,position=0,count=0,call=c["call"],
                                 status=status,repair=True))
            extra[s]+=1
            c["gen"]+=1
        rows.append({**c,"status":0})
    check(not inject or injected,"Cancellation scenario needs an actual restore")
    for tag,row in enumerate(rows,1):
        row["tag"]=tag
    return rows


def deployment_table(commands,arena,program_insns):
    params=[len(commands),151643,151645,151936]
    for c in commands:
        op=VERBS.index(c["op"]);key=c.get("program")
        params.extend((c["tag"],op|(c["slot"]<<2)|(int(c.get("emit",False))<<3),c["gen"],c.get("peer_gen",0),
                       c["position"],c["count"],arena["addresses"][key] if op==1 else 0,
                       program_insns(key) if op==1 else 0,c.get("logits_addr",0),c["call"]))
    return struct.pack("<"+"I"*len(params),*params)


def write_geometry(runtime,arena,geometry,calls):
    values=[arena["base"],arena["limit"],geometry["logits"],geometry["feedback"],geometry["first"],geometry["stride"],
            geometry["gf"],geometry["scratch_end"],geometry["layer_bytes"]]
    delays=[(c["tool_ns"]+19)//20 for c in calls[:2]]
    (runtime/"geometry.txt").write_text(" ".join([*(f"{x:x}" for x in values),*map(str,delays),
            f"{geometry['reducer_table']:x}",*(f"{x:x}" for x in geometry["message_words"])])+"\n",encoding="ascii",newline="\n")
    return delays


def prepare_run(args,out,report):
    build_dir,fixture,fw_dir=[p.resolve() for p in (args.build,args.fixture,args.firmware)]
    built,prepared,fw=[read(p/"summary.json") for p in (build_dir,fixture,fw_dir)]
    check(all(r["status"]=="passed" for r in (built,prepared,fw)),"Unverified build, capture or firmware")
    check(built["rtl_sources"]==identities(select_columns(sources(),build_dir,built.get("mxu_columns",4)),build_dir),"RTL build is stale")
    exe=build_dir/"obj"/("V"+TOP)
    check(sha(exe)==built["executable_sha256"],"Changed RTL executable")
    inputs={k.replace("\\","/"):v for k,v in prepared["inputs"].items()}
    for name in ("dram_0.bin","layout.json","arena.json","workload.jsonl",args.mode+"/commands.json",args.mode+"/calls.json"):
        check(sha(fixture/name)==inputs[name],"Changed W1 input: "+name)
    sys.path.insert(0,str(ROOT/"tools/m1"))
    from software_cpu_cost import verify_program
    verify_program(fw_dir,fw)
    prog=(fw_dir/"firmware.bin").read_bytes()
    check(len(prog)<0x8000 and hashlib.sha256(prog).hexdigest()==fw["firmware_sha256"],"Firmware/table collision or binary mismatch")
    geometry=read(fixture/"layout.json")
    qualify_free_slots(fixture/"dram_0.bin",geometry)
    arena=read(fixture/"arena.json")
    commands=device_commands(read(fixture/args.mode/"commands.json"))
    calls=read(fixture/args.mode/"calls.json")
    table=deployment_table(commands,arena,lambda key:(fixture/"programs"/(key+".bin")).stat().st_size//32)
    check(0x8000+len(table)<0xd000,"W1 deployment overlaps stack reservation")
    rom=bytearray(65536)
    rom[:len(prog)]=prog
    rom[0x8000:0x8000+len(table)]=table
    runtime=out/"runtime"
    runtime.mkdir()
    (runtime/"firmware.hex").write_text("".join(f"{w:08x}\n" for (w,) in struct.iter_unpack("<I",rom)),encoding="ascii",newline="\n")
    tool_delays=write_geometry(runtime,arena,geometry,calls)
    try:
        os.link(fixture/"dram_0.bin",runtime/"dram_0.bin")
    except OSError:
        shutil.copyfile(fixture/"dram_0.bin",runtime/"dram_0.bin")
    rows=physical_plan(commands,args.inject_cancel)
    for row in rows:
        row["code"]=arena["addresses"].get(row.get("program"),0)
        row["insns"]=(fixture/"programs"/(row["program"]+".bin")).stat().st_size//32 if row.get("program") else 0
    with (fixture/"dram_0.bin").open("rb") as image:
        for key in {row["program"] for row in rows if row.get("program")}:
            binary=fixture/"programs"/(key+".bin")
            at=arena["addresses"][key]
            size=binary.stat().st_size
            check(at%128==0 and arena["base"]<=at<at+size<=arena["limit"] and sha(binary)==key,
                  "Program identity or immutable allocation changed")
            image.seek(at)
            check(hashlib.sha256(swap_words(image.read(size))).hexdigest()==key,"Packed program differs from binary")
        for at in geometry["message_words"]:
            image.seek(at)
            check(image.read(4)==bytes.fromhex("7fc0c0de"),"Reducer input contains a prefilled Worker response")
    save(out/"expected.json",rows)
    report.update(level="L2",mode=args.mode,inject_cancel=args.inject_cancel,tool_delays_cycles=tool_delays,
                  seed=args.seed,stall_percent=args.stall,read_latency=8,write_notice_lag=12,core_hz=50000000,
                  firmware_sha256=fw["firmware_sha256"],table_sha256=hashlib.sha256(table).hexdigest(),
                  deployed_hex_sha256=sha(runtime/"firmware.hex"),trace_sha256=prepared["trace_sha256"],model=prepared["model"],
                  build_sha256=sha(build_dir/"summary.json"),fixture_sha256=sha(fixture/"summary.json"),
                  initial_ddr_sha256=prepared["initial_ddr_sha256"],native_image_sha256=inputs["dram_0.bin"],
                  executable_sha256=sha(exe),verilator=built["verilator"],cxx=built["cxx"],
                  expected_sha256=sha(out/"expected.json"),commands=[],tool_events=[],tokens=[],cancellation={},messages=[])
    return exe,runtime,rows,calls,geometry


def extent_bytes(data, length, geometry, copy_target=None):
    """Independent stream-order view of K/KS/VT/VS, with the native V transpose."""
    cap,dim=geometry["capacity"],geometry["head_dim"]
    check(cap%256==0 and 0<=length<=cap,"Invalid native KV extent")
    data=memoryview(data)
    cursor=0
    digest=hashlib.sha256()
    def apply(at,n):
        part=data[at:at+n]
        digest.update(part)
        if copy_target is not None:
            copy_target[at:at+n]=part
    for _ in range(geometry["layers"]*geometry["kv_heads"]):
        for width,transposed in ((dim,False),(4,False),(dim,True),(4,False)):
            if not transposed:
                apply(cursor,length*width)
            else:
                whole,tail=divmod(length,256)
                apply(cursor,whole*256*width)
                for lane in range(width):
                    if tail:
                        apply(cursor+whole*256*width+lane*256,tail)
            cursor+=cap*width
    check(cursor==len(data),"Truncated native KV slot")
    return digest.hexdigest()


def check_snapshot(runtime, c, actual, geometry, known):
    tag,slot=c["tag"],c["slot"]
    paths=[runtime/f"kv-{tag}-{s}.bin" for s in range(2)]
    images=[p.read_bytes() for p in paths]
    size=geometry["layers"]*geometry["layer_bytes"]
    check(all(len(b)==size for b in images),"Short shared-slot dump")
    hashes=[hashlib.sha256(b).hexdigest() for b in images]
    check(hashes[1-slot]==known[1-slot],f"Inactive KV changed at tag {tag}")
    result={"slot_sha256":hashes}
    if c["op"]=="scrub":
        check(not any(images[slot]),f"Scrub left old data in slot {slot}")
    elif c["op"]=="restore":
        expected=bytearray(size)
        if c.get("cancelled_restore"):
            n=c["count"]*geometry["head_dim"]
            expected[:n]=images[1-slot][:n]  # exactly the accepted first K descriptor retires
            check(any(expected[:n]),"Cancelled test produced no physical dirty data")
            result["dirty_prefix_descriptor_bytes"]=n
        else:
            got=extent_bytes(images[1-slot],c["count"],geometry,expected)
            check(got==c["restored_kv_sha256"],"Restoration source differs from native reference")
            result["valid_kv_sha256"]=got
        if images[slot]!=expected:
            first=next(i for i,(x,y) in enumerate(zip(images[slot],expected)) if x!=y)
            raise ValueError(f"Restore tag {tag} first differs at slot byte {first}")
    else:
        raw=(runtime/f"logits-{tag}.bin").read_bytes()
        logits=array("f");logits.frombytes(raw)
        if sys.byteorder!="little": logits.byteswap()
        check(len(logits)==151936 and all(math.isfinite(x) for x in logits),"Invalid logits")
        digest=hashlib.sha256(raw).hexdigest()
        check(digest==c["logits_sha256"] and logits.index(max(logits))==c["output_id"]==actual["token"],
              f"Full logits/device greedy mismatch at tag {tag}: {digest}")
        valid=extent_bytes(images[slot],c["position"]+c["count"],geometry)
        check(valid==c["valid_kv_sha256"] and hashes[slot]==c["full_kv_sha256"],f"Full/valid KV differs at tag {tag}")
        result.update(logits_sha256=digest,valid_kv_sha256=valid)
    known[slot]=hashes[slot]
    return result


def run(args,out,report):
    if args.inject_cancel and args.mode!="restore":
        raise ValueError("Restoration cancellation requires a restored W1")
    exe,runtime,rows,calls,geo=prepare_run(args,out,report)
    choice=RESTORE_PATHS.index(args.restore_path)
    report.update(restore_path=args.restore_path,profiles={})
    cmd=[str(exe),f"+dir={runtime}","+boot",f"+firmware={runtime/'firmware.hex'}",f"+inject_cancel={int(args.inject_cancel)}",
         f"+restore_mode={choice}",
         f"+axi_seed={args.seed}",f"+axi_stall={args.stall}","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"]
    if args.weight_map:
        report.update(weight_map_sha256=sha(args.weight_map),npu_profiles={})
        cmd.append(f"+weight_map={args.weight_map.resolve()}")
    report["simulation_command"]=cmd
    save(out/"summary.json",report)
    zero=hashlib.sha256(bytes(geo["layer_bytes"]*geo["layers"])).hexdigest()
    known=[zero,zero]
    states=[0,0]; generations=[0,0]; lengths=[0,0]; done_roles=set()
    active=None; acked=0; finished=False; c=None
    start=time.monotonic()
    with (out/"simulation.log").open("w",encoding="utf-8",buffering=1) as log, subprocess.Popen(
            cmd,cwd=runtime,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,stdin=subprocess.PIPE,text=True,bufsize=1) as proc:
        try:
            for line in proc.stdout:
                log.write(line)
                if not line.startswith("W1_"): continue
                name,*words=line.split()
                v=list(map(int,words))
                if name=="W1_RESTORE_MODE":
                    check(v==[choice],"RTL restore path differs from deployment")
                    report["rtl_restore_mode"]=v[0]
                elif name=="W1_NPU":
                    check(args.weight_map and str(v[0]) not in report["npu_profiles"],"Unexpected or repeated NPU counters")
                    report["npu_profiles"][str(v[0])]=dict(zip(NPU_FIELDS,v[1:],strict=True))
                elif name=="W1_PROFILE":
                    tag=v[0]
                    check(str(tag) not in report["profiles"],"Duplicate command cost")
                    report["profiles"][str(tag)]={**dict(zip(PROFILE_FIELDS,v[1:-1],strict=True)),"traffic_digest":v[-1]}
                elif name=="W1_FIRMWARE":
                    report["firmware_profile"]=dict(zip(PROFILE_FIELDS,v,strict=True))
                elif name=="W1_START":
                    check("workflow_start" not in report,"Duplicate workflow");report["workflow_start"]=v[0]
                elif name=="W1_TOOL":
                    check(v[1]-report["workflow_start"]==report["tool_delays_cycles"][v[0]],"Tool release time mismatch")
                    report["tool_events"].append(dict(role=v[0],cycle=v[1]))
                elif name=="W1_ACCEPT":
                    check(active is None and acked<len(rows),"Work accepted before matching consumption")
                    c=rows[acked]; slot=c["slot"]
                    expected=[c["tag"],VERBS.index(c["op"]),slot,c["gen"],c.get("peer_gen",0),c["position"],c["count"],
                              c["code"],c["insns"],c.get("logits_addr",0),int(c.get("emit",False))]
                    check(v[:-1]==expected,f"Accepted descriptor differs at {acked}: {v[:-1]} vs {expected}")
                    if c["call"]<2: check(any(e["role"]==c["call"] for e in report["tool_events"]),"Worker before tool")
                    else: check(done_roles>={0,1},"Reducer before both worker EOS events")
                    active=dict(tag=c["tag"],op=c["op"],call=c["call"],slot=slot,gen=c["gen"],position=c["position"],
                                count=c["count"],accepted=v[-1],program=c.get("program"),expected_status=c["status"])
                elif name=="W1_CANCEL":
                    check(active is not None and active["tag"]==v[0] and v[2]>v[3],"Cancel missed a live write")
                    report["cancellation"].update(tag=v[0],cancel_cycle=v[1],accepted_writes=v[2],retired_writes=v[3])
                elif name=="W1_RELEASE_NOTICE":
                    fault=report["cancellation"]
                    check(v[0]==fault["tag"] and v[1]-fault["cancel_cycle"]>=v[2],"Retirement hold ended early")
                    fault.update(release_cycle=v[1],hold_cycles=v[2])
                elif name in ("W1_MESSAGE_WRITE","W1_MESSAGE_READ"):
                    worker,tag,word,at=v
                    produced=struct.unpack("<f",struct.pack("<I",word))[0]
                    check(worker in (0,1) and produced==calls[worker]["outputs"][0] and tag==active["tag"],
                          "Inter-agent message value or producer identity differs")
                    kind="write" if name.endswith("WRITE") else "read"
                    check((kind=="write" and c["call"]==worker) or (kind=="read" and c["call"]==2 and done_roles>={0,1}),
                          "Invalid Worker/Reducer delivery edge")
                    report["messages"].append(dict(kind=kind,worker=worker,tag=tag,token=int(produced),cycle=at))
                elif name=="W1_CQ":
                    check(active is not None and v[:4]==[c["tag"],slot,c["gen"],c["status"]],"Unexpected CQ")
                    check(v[9:]==[states[slot],generations[slot],lengths[slot]],"Published before matching ACK")
                    check(bool(v[4])==(c.get("emit",False) and c["status"]==0),"Incorrect result qualification")
                    active.update(status=v[3],available=v[6],native_read_beats=v[7],native_write_beats=v[8])
                    if v[4]:
                        number=struct.unpack("<f",struct.pack("<I",v[5]))[0]
                        check(number==c["output_id"],f"Device token differs at {c['tag']}: {number}")
                        active["token"]=int(number)
                    if c.get("cancelled_restore"):
                        fault=report["cancellation"]
                        check(v[6]>fault["release_cycle"] and lengths[slot]==0,"Cancelled before old writes retired")
                        fault["cancelled_cq"]=v[6]
                    if c["status"]==1:
                        check(c.get("repair") and states[slot]==2 and v[7]==v[8]==0,"Early reuse caused a side effect")
                        report["cancellation"]["early_open_rejected"]=v[6]
                elif name=="W1_CHECK":
                    check(v==[c["tag"]] and active is not None,"Unexpected numeric checkpoint")
                    active.update(check_snapshot(runtime,c,active,geo,known))
                    proc.stdin.write("+");proc.stdin.flush()
                elif name=="W1_ACK":
                    check(active is not None and v[0]==c["tag"] and "available" in active,"Unmatched ACK")
                    active["consumed"]=v[1]
                    if not c["status"]:
                        if c["op"]=="open":
                            states[slot]=1;generations[slot]=c["gen"];lengths[slot]=0
                        elif c["op"]=="compute": lengths[slot]+=c["count"]
                        elif c["op"]=="restore": lengths[slot]=c["count"]
                        elif c["op"]=="scrub": states[slot]=0;lengths[slot]=0
                    elif c["status"]==3: states[slot]=2
                    if c.get("repair") and not c["status"]:
                        report["cancellation"]["safe_cycle" if c["op"]=="scrub" else "reopened_cycle"]=v[1]
                    active.update(committed_after=lengths[slot],state_after=states[slot])
                    report["commands"].append(active);active=None;acked+=1
                    save(out/"summary.json",report)
                    print(f"{args.mode} {acked}/{len(rows)} {c['op']} cycle={v[1]}",flush=True)
                elif name=="W1_TOKEN":
                    call=c["call"]; n=sum(e["call"]==call for e in report["tokens"])
                    check(n<len(calls[call]["outputs"]) and v[1]==calls[call]["outputs"][n] and v[1]==report["commands"][-1]["token"],
                          "Firmware token differs from actual CQ")
                    report["tokens"].append(dict(call=call,id=v[1],cycle=v[2]))
                    if v[1] in (151643,151645):done_roles.add(call)
                elif name=="W1_PMU":
                    report["device_pmu"]=dict(zip(("device_cycles","with_tool_release_cycles","first_to_consume_cycles",
                                                   "start_to_firmware_finish_cycles"),v,strict=True))
                elif name=="W1_FINISH":
                    check(v[1:3]==[len(rows),len(rows)] and acked==len(rows) and done_roles=={0,1,2},"Incomplete W1")
                    check(sorted((m["kind"],m["worker"]) for m in report["messages"])==
                          [("read",0),("read",1),("write",0),("write",1)],"Incomplete device message exchange")
                    report["firmware_finish"]=v[0];finished=True
            if proc.wait()!=0 or not finished:
                raise RuntimeError(f"Incomplete device workflow; see {out/'simulation.log'}")
        finally:
            if proc.poll() is None: proc.kill()
            proc.wait()
            report["wall_seconds"]=time.monotonic()-start
    first,last=report["commands"][0],report["commands"][-1]
    check(report.get("rtl_restore_mode")==choice and "firmware_profile" in report and
          len(report["profiles"])==len(rows),"Missing firmware/DDR counters")
    for measured in report["commands"]:
        profile=report["profiles"][str(measured["tag"])]
        check(all(measured[k]==profile[k] for k in ("native_read_beats","native_write_beats")),
              "Cost and retirement scoreboards disagree")
        if args.weight_map:
            npu=report["npu_profiles"][str(measured["tag"])]
            check(sum(npu[k] for k in ("matrix_read_beats","scale_read_beats","static_read_beats","other_read_beats"))
                  ==measured["native_read_beats"],"Physical address classification differs from retired reads")
            check(npu["mxu_demand"]==sum(npu[k] for k in ("mxu_advances","mxu_chunk_wait","mxu_scale_wait","mxu_drain_wait"))
                  and npu["mxu_demand"]<=npu["run_cycles"]<=measured["available"]-measured["accepted"],
                  "Invalid NPU cycle decomposition")
    report["jct"]=dict(first_accept=first["accepted"],final_cq=last["available"],final_ack=last["consumed"],
                       device_cycles=last["available"]-first["accepted"],
                       with_tool_release_cycles=last["available"]-report["workflow_start"],
                       first_to_consume_cycles=last["consumed"]-first["accepted"],
                       start_to_firmware_finish_cycles=report["firmware_finish"]-report["workflow_start"])
    check(report.get("device_pmu") is not None and all(report["jct"][k]==v for k,v in report["device_pmu"].items()),
          "Independent timeline and on-device PMU disagree")
    if args.inject_cancel:
        f=report["cancellation"]
        check(f["cancel_cycle"]<f["release_cycle"]<f["cancelled_cq"]<f["early_open_rejected"]<f["safe_cycle"]<f["reopened_cycle"],
              "Cancellation/reuse chronology invalid")
        f["cancel_to_safe_cycles"]=f["safe_cycle"]-f["cancel_cycle"]
    report["log_sha256"]=sha(out/"simulation.log")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build")
    b.add_argument("--mxu-columns",type=int,choices=(4,8),default=4)
    b.add_argument("--max-prefill-rows",type=int,choices=(4,8),default=4)
    b.add_argument("--native-queue-depth",type=int,choices=(16,32),default=16,
                   help="Physical entries per channel for the existing A/B native request queues")
    local=sub.add_parser("protocol")
    for parser in (b,local):
        parser.add_argument("--jobs",type=int,default=6)
        parser.add_argument("--threads",type=int,default=1)
    fw=sub.add_parser("firmware")
    fw.add_argument("--toolchain",type=Path,required=True)
    r=sub.add_parser("run")
    for option in ("build","fixture","firmware"):
        r.add_argument("--"+option,type=Path,required=True)
    r.add_argument("--mode",choices=("cold","restore"),required=True)
    r.add_argument("--restore-path",choices=RESTORE_PATHS,default="auto")
    r.add_argument("--weight-map",type=Path,help="Collect per-command NPU and native physical-weight counters")
    r.add_argument("--inject-cancel",action="store_true")
    r.add_argument("--seed",type=int,default=7440)
    r.add_argument("--stall",type=int,default=10,choices=range(100),metavar="0..99")
    for parser in (b,local,fw,r):
        parser.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    report=manifest([Path(__file__).resolve(),ROOT/"tools/v2/common.py",ROOT/"tools/v2/n0_rtl.py",ROOT/"tools/v2/kv_copy_rtl.py"])
    report.update(action=args.action,status="running")
    save(out/"summary.json",report)
    try:
        {"build":build,"protocol":protocol,"firmware":firmware,"run":run}[args.action](args,out,report)
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__=="__main__":
    main()
