"""Prepare, build and run N0 on the openTPU RTL with native-channel memory retirement."""
import argparse
from array import array
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from common import MODEL, PROFILE, ROOT, manifest, read, save, sha
from mxu_columns import select as select_columns,identities

GOLDEN = ROOT / "evidence/v2/first-round/n0-golden.zip"
TOP = "tb_n0_rtl"


def rtl_sources():
    filelist = ROOT / "rtl/m1/files.f"
    reused = {"rkv_m1_layout_pkg.sv", "rkv_m1_compute.sv", "rkv_m1_native_memory.sv",
              "rkv_m1_native_retirement.sv", "rkv_m1_memory_arbiter.sv"}
    files = [ROOT / line for line in filelist.read_text().splitlines()
             if line.startswith("vendor/openTPU/rtl/") or Path(line).name in reused]
    return files + [ROOT / name for name in ("rtl/v2/rkv_n0_dispatch.sv", "rtl/v2/rkv_n0_backend.sv",
                    "vendor/openTPU/sim/verilator/otpu_native_mem.sv", "tb/v2/tb_n0_rtl.sv", "tb/v2/n0_verdict.cpp")]


def compile_sim(args, out, report, top, sources, parameters=()):
    if args.jobs<1 or args.threads<1:
        raise ValueError("Compiler jobs and simulator threads must be positive")
    report["rtl_sources"] = identities(sources,out)
    report["verilator"] = subprocess.check_output(["verilator","--version"],text=True).strip()
    report["cxx"] = subprocess.check_output(["c++","--version"],text=True).splitlines()[0]
    cmd = ["verilator","--binary","--timing","-O3","--x-assign","0","--x-initial","0",
           "-j",str(args.jobs),"--threads",str(args.threads),"--threads-dpi","none",
           "-Wno-fatal","-Wno-WIDTHEXPAND","-Wno-WIDTHTRUNC","--Mdir",str(out/"obj"),
           "--top-module",top,*parameters,*map(str,sources)]
    report["compile_command"] = cmd
    save(out/"summary.json", report)
    with (out/"compile.log").open("w") as log:
        subprocess.run(cmd,cwd=ROOT,stderr=subprocess.STDOUT,stdout=log,check=True)
    exe = out/"obj"/("V"+top)
    report["executable_sha256"] = sha(exe)
    return exe


def build(args, out, report):
    report["mxu_columns"]=args.mxu_columns
    compile_sim(args,out,report,TOP,select_columns(rtl_sources(),out,args.mxu_columns,create=True))


def protocol(args, out, report):
    paths = [ROOT/"rtl/v2/rkv_n0_dispatch.sv",ROOT/"tb/v2/tb_n0_dispatch.sv"]
    exe = compile_sim(args,out,report,"tb_n0_dispatch",paths)
    with (out/"simulation.log").open("w") as log:
        subprocess.run([str(exe)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=60)
    passed = [line for line in (out/"simulation.log").read_text().splitlines() if line.startswith("N0_PROTOCOL_PASS ")]
    if len(passed)!=1:
        raise ValueError("Missing dispatch protocol PASS")
    report["result"] = passed[0]


def merged_planes(engine, slot):
    from isa_backend import kv_planes
    spans = []
    for _, addr, width in kv_planes(engine,slot):
        size = engine.cap*width
        if addr % 64 or size % 64 or size <= 0 or addr+size > engine.image.nbytes:
            raise ValueError("KV plane is not an aligned physical extent")
        if spans and spans[-1][0]+spans[-1][1] == addr:
            spans[-1][1] += size
        else:
            spans.append([addr,size])
    return spans


def inspect_layout(summary):
    sys.path.insert(0,str(ROOT/"vendor/openTPU"))
    from opentpu.isasim import Config
    from opentpu.llm.qwen3 import Spec
    if any(sha(MODEL/name) != summary["model"]["files"][name] for name in ("config.json","generation_config.json")):
        raise ValueError("Layout model differs from the ISA recording")
    cfg = Config(**read(PROFILE)["architecture"])
    spec = Spec.from_hf(MODEL)
    cap = summary["capacity"]
    image = spec.image(cfg,cap,batch=2,rows=4,wformat="int8",head_format="int8",lookup=True,embed_host=False)
    engine = SimpleNamespace(spec=spec,cfg=cfg,cap=cap,image=image)
    spans = [merged_planes(engine,s) for s in range(2)]
    ordered = sorted(spans[0]+spans[1])
    if any(a+n>b for (a,n),(b,_) in zip(ordered,ordered[1:])) or len(spans[0]) != len(spans[1]):
        raise ValueError("Overlapping or inconsistent slot layout")
    if (image.io["logits"] != summary["initial_ddr"]["logits_base"] or cfg.DRAM_BYTES != summary["initial_ddr"]["bytes"]
            or spec.vocab != summary["vocab"] or any(sum(n for _,n in s)!=image.kv_bytes for s in spans)):
        raise ValueError("Recorded hardware profile and observer disagree")
    return image, spans


def slot_digest(path, spans):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for addr,size in spans:
            source.seek(addr)
            data = source.read(size)
            if len(data) != size:
                raise ValueError("DDR image truncated in a KV plane")
            digest.update(data)
    return digest.hexdigest()


def swap_words(data):
    words = array("I")
    words.frombytes(data)
    if words.itemsize != 4:
        raise ValueError("Expected four-byte words")
    words.byteswap()
    return words


def native_image(original, target, memory, base, limit, programs):
    if original.stat().st_size != memory["bytes"] or memory["byte_order"] != "little":
        raise ValueError("Incorrect initial DDR size or ordering")
    digest = hashlib.sha256()
    with original.open("rb") as source, target.open("xb") as dest:
        pos = 0
        while data := source.read(8 << 20):
            digest.update(data)
            lo, hi = max(base,pos), min(limit,pos+len(data))
            if lo < hi and any(data[lo-pos:hi-pos]):
                raise ValueError("Program installation would overwrite initial model data")
            dest.write(swap_words(data))
            pos += len(data)
        if digest.hexdigest() != memory["sha256"]:
            raise ValueError("N0 initial DDR SHA-256 mismatch")
        for addr,code in programs.values():
            dest.seek(addr)
            dest.write(swap_words(code))


def prepare(args, out, report):
    with ZipFile(args.golden) as archive:
        summary = json.loads(archive.read("summary.json"))
        raw = archive.read("events.json")
        if summary["status"] != "passed" or hashlib.sha256(raw).hexdigest() != summary["events_sha256"]:
            raise ValueError("Golden ISA events did not pass their recorded check")
        image, spans = inspect_layout(summary)
        base = (image.nbytes+127)//128*128
        limit = base
        programs, steps, descriptor_rows = {}, [], []
        hashes = [slot_digest(args.image,ranges) for ranges in spans]
        initial_hashes = hashes.copy()
        for index, event in enumerate(json.loads(raw)):
            if len(event["programs"]) != 1 or event["slot"] not in (0,1):
                raise ValueError("N0 RTL intake needs one complete program per event and two slots")
            program = event["programs"][0]
            key = program["program_sha256"]
            count, regs = program["instructions"], program["args_r8_to_r15"]
            if key not in programs:
                code = archive.read(f"programs/{key}.bin")
                if hashlib.sha256(code).hexdigest()!=key or len(code)!=32*count or not 0<count<=image.cfg.IMEM_WORDS//8:
                    raise ValueError("Golden instruction image or extent differs")
                programs[key] = limit, code
                limit += (len(code)+127)//128*128
            addr, code = programs[key]
            if len(regs)!=8 or any(type(v) is not int or not 0<=v<2**32 for v in regs) or len(code)!=32*count:
                raise ValueError("Invalid instruction count or R8..R15")
            transfers = event["host_transfers"]
            emit = "output_id" in event
            if len(transfers) != int(emit):
                raise ValueError("Unexpected host transfer inside N0 program")
            output_addr, output_hash = 0, None
            if emit:
                transfer = transfers[0]
                size = 4*summary["vocab"]
                allowed = [image.io["logits"]+row*size for row in range(4)]
                if (transfer["op"]!="read_logits" or transfer["slice"]!=0 or transfer["bytes"]!=size or
                        transfer["after_program"]!=index+1 or transfer["address"] not in allowed):
                    raise ValueError("Golden read is outside its logits row or dispatch")
                output_addr, output_hash = transfer["address"], transfer["raw_sha256"]
            slot, tag = event["slot"], index+1
            hashes[slot] = event["kv_sha256"]
            steps.append(dict(tag=tag,slot=slot,position=event["position"],phase=event["phase"],input_ids=event["input_ids"],
                              program_sha256=key,addr=addr,insns=count,args=regs,kv_sha256=hashes.copy(),
                              logits_addr=output_addr,logits_sha256=output_hash,output_id=event.get("output_id")))
            descriptor_rows.append(f"{tag} {slot} {addr:x} {count} {int(emit)} {output_addr:x} " +
                                   " ".join(f"{v:08x}" for v in regs))
    if not steps or limit>summary["initial_ddr"]["bytes"]:
        raise ValueError("Empty schedule or insufficient immutable program space")
    header = f"{len(steps)} {base:x} {limit:x} {image.io['logits']:x} {image.io['gf']:x} {image.layer0:x}"
    (out/"commands.txt").write_text("\n".join([header,*descriptor_rows])+"\n",encoding="ascii",newline="\n")
    lines = [str(len(spans[0]))] + [f"{addr:x} {size:x}" for ranges in spans for addr,size in ranges]
    (out/"kv-spans.txt").write_text("\n".join(lines)+"\n",encoding="ascii",newline="\n")
    native_image(args.image,out/"dram_0.bin",summary["initial_ddr"],base,limit,programs)
    save(out/"plan.json",dict(steps=steps,program_base=base,program_limit=limit,vocab=summary["vocab"],
                              initial_kv_sha256=initial_hashes,slot_bytes=image.kv_bytes,
                              spans=spans,initial_ddr_sha256=summary["initial_ddr"]["sha256"]))
    report.update(golden_sha256=sha(args.golden),profile_sha256=sha(PROFILE),
                  inputs={n:sha(out/n) for n in ("commands.txt","kv-spans.txt","dram_0.bin","plan.json")})


def verify_event(runtime, plan, index, fields):
    expected = plan["steps"][index]
    if len(fields)!=10 or fields[0]!=index:
        raise ValueError("Incorrect RTL checkpoint index/field count")
    _, accept, load, launch, done, loads, reads, writes, payload, stalls = fields
    previous = plan["steps"][index-1] if index else None
    miss = previous is None or (previous["addr"],previous["insns"]) != (expected["addr"],expected["insns"])
    if (loads!=int(miss) or not accept<launch<done or
            (miss and not accept<load<launch) or (not miss and load!=0) or min(reads,writes,payload,stalls)<0):
        raise ValueError("RTL loader/cache events disagree with accepted descriptor")
    hashes = []
    for slot in range(2):
        path = runtime/f"kv-{index}-{slot}.bin"
        actual = sha(path)
        if path.stat().st_size != plan["slot_bytes"] or actual!=expected["kv_sha256"][slot]:
            raise ValueError(f"Step {index} slot {slot} full KV differs: {actual}, expected {expected['kv_sha256'][slot]}")
        hashes.append(actual)
    row = dict(tag=expected["tag"],slot=expected["slot"],phase=expected["phase"],position=expected["position"],
               program_sha256=expected["program_sha256"],instructions=expected["insns"],accepted_cycle=accept,
               load_cycle=load if miss else None,launch_cycle=launch,completion_cycle=done,loads=loads,
               dispatch_to_launch_cycles=launch-accept,launch_to_completion_cycles=done-launch,
               retired_read_beats=reads,retired_write_beats=writes,strobed_write_bytes=payload,
               native_command_stall_channel_cycles=stalls,kv_sha256=hashes)
    if expected["logits_sha256"]:
        path = runtime/f"logits-{index}.bin"
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if len(raw)!=4*plan["vocab"] or digest!=expected["logits_sha256"]:
            raise ValueError(f"Step {index} logits differ: {digest}, expected {expected['logits_sha256']}")
        logits = array("f")
        logits.frombytes(raw)
        if sys.byteorder!="little":
            logits.byteswap()
        if not all(math.isfinite(x) for x in logits) or logits.index(max(logits))!=expected["output_id"]:
            raise ValueError(f"Step {index} invalid logits/greedy token")
        row.update(logits_sha256=digest,output_id=expected["output_id"])
    return row


def verify_feedback(steps, observations):
    positions = [0,0]
    last_output = [None,None]
    decode_inputs = []
    for step,observed in zip(steps,observations,strict=True):
        slot = step["slot"]
        if slot!=observed["slot"] or step["position"]!=positions[slot] or not step["input_ids"]:
            raise ValueError("Non-contiguous context position in RTL trace")
        if step["phase"]=="decode":
            if last_output[slot] is None or step["input_ids"]!=[last_output[slot]]:
                raise ValueError(f"Decode input differs from preceding RTL output in slot {slot}")
            decode_inputs.append(dict(tag=step["tag"],slot=slot,input_id=last_output[slot]))
        elif step["phase"]!="prefill" or last_output[slot] is not None:
            raise ValueError("Unexpected prefill or phase after generation began")
        positions[slot]+=len(step["input_ids"])
        if "output_id" in observed:
            last_output[slot]=observed["output_id"]
    return decode_inputs


def run(args, out, report):
    build_dir, fixture = args.build.resolve(), args.fixture.resolve()
    built, prepared = read(build_dir/"summary.json"), read(fixture/"summary.json")
    if (built["status"],built["action"],prepared["status"],prepared["action"]) != ("passed","build","passed","prepare"):
        raise ValueError("Require completed RTL build and fixture preparation")
    if built["rtl_sources"]!=identities(select_columns(rtl_sources(),build_dir,built.get("mxu_columns",4)),build_dir):
        raise ValueError("RTL build does not match current sources")
    exe = build_dir/"obj"/("V"+TOP)
    if sha(exe)!=built["executable_sha256"]:
        raise ValueError("Simulation executable identity mismatch")
    runtime = out/"runtime"
    runtime.mkdir()
    for name in ("commands.txt","kv-spans.txt","plan.json","dram_0.bin"):
        src = fixture/name
        if sha(src)!=prepared["inputs"][name]:
            raise ValueError(f"Prepared input changed: {name}")
        if name=="dram_0.bin":
            # Verilog $fread opens this file read-only. Separate runs never share writable state.
            try:
                os.link(src,runtime/name)
            except OSError:
                shutil.copyfile(src,runtime/name)
        else:
            shutil.copyfile(src,runtime/name)
    plan = read(runtime/"plan.json")
    cmd = [str(exe),f"+dir={runtime}","+boot",f"+axi_seed={args.seed}",f"+axi_stall={args.stall}",
           f"+axi_lat={args.latency}",f"+nat_wdl={args.write_lag}","+nat_cq=16","+nat_wq=16"]
    report.update(level="L2",backend="openTPU + M1 native adapter and retirement + openTPU native memory model",
                  simulation_command=cmd,executable_sha256=sha(exe),build_sha256=sha(build_dir/"summary.json"),
                  fixture_sha256=sha(fixture/"summary.json"),golden_sha256=prepared["golden_sha256"],
                  verilator=built["verilator"],cxx=built["cxx"],seed=args.seed,stall_percent=args.stall,
                  minimum_read_latency=args.latency,write_notice_lag=args.write_lag,events=[])
    save(out/"summary.json",report)
    passed = False
    start = time.monotonic()
    with (out/"simulation.log").open("w",encoding="utf-8",buffering=1) as log, subprocess.Popen(
            cmd,cwd=runtime,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,stdin=subprocess.PIPE,text=True,bufsize=1) as proc:
        try:
            for line in proc.stdout:
                log.write(line)
                if line.startswith("N0_CHECK "):
                    idx = len(report["events"])
                    report["checking_step"] = idx
                    row = verify_event(runtime,plan,idx,[int(s) for s in line.split()[1:]])
                    report["events"].append(row)
                    report.pop("checking_step")
                    save(out/"summary.json",report)
                    proc.stdin.write("+")
                    proc.stdin.flush()
                    print(f"verified step {idx}: {row['launch_to_completion_cycles']} core cycles",flush=True)
                elif line.startswith("N0_RTL_PASS "):
                    passed = True
            if proc.wait()!=0 or not passed or len(report["events"])!=len(plan["steps"]):
                raise RuntimeError(f"RTL did not complete the schedule; see {out/'simulation.log'}")
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            report["wall_seconds"] = time.monotonic()-start
    report["log_sha256"] = sha(out/"simulation.log")
    report["verified_decode_inputs"] = verify_feedback(plan["steps"],report["events"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action",required=True)
    for name in ("build","protocol"):
        b = sub.add_parser(name)
        if name=="build":b.add_argument("--mxu-columns",type=int,choices=(4,8),default=4)
        b.add_argument("--jobs",type=int,default=4)
        b.add_argument("--threads",type=int,default=1)
        b.add_argument("--output",type=Path,required=True)
    f = sub.add_parser("prepare")
    f.add_argument("--image",type=Path,required=True)
    f.add_argument("--golden",type=Path,default=GOLDEN)
    f.add_argument("--output",type=Path,required=True)
    r = sub.add_parser("run")
    r.add_argument("--build",type=Path,required=True)
    r.add_argument("--fixture",type=Path,required=True)
    r.add_argument("--seed",type=int,default=7440)
    r.add_argument("--stall",type=int,default=10)
    r.add_argument("--latency",type=int,default=8)
    r.add_argument("--write-lag",type=int,default=12)
    r.add_argument("--output",type=Path,required=True)
    args = p.parse_args()
    if args.action=="run" and not (0<=args.stall<100 and args.latency>0 and args.write_lag>=0):
        p.error("Invalid native memory parameters")
    out = args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    report = manifest([Path(__file__).resolve(),ROOT/"tools/v2/common.py"])
    report.update(status="running",action=args.action)
    save(out/"summary.json",report)
    try:
        {"build":build,"run":run,"prepare":prepare,"protocol":protocol}[args.action](args,out,report)
        report["status"] = "passed"
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__ == "__main__":
    main()
