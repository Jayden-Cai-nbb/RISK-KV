"""Compare native full-tail restore, flat valid spans and a 2-D valid-span frontend in RTL."""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from common import ROOT, manifest, read, save, sha
from extent_study import spans
from n0_rtl import compile_sim, swap_words

PREFIX = ROOT/"assets/reference/reference-prefix.bin"
TRIAL = ROOT/"evidence/v2/first-round/measurements.json"
TOP = "tb_kv_copy"
MEM_BYTES = 32 << 20
SRC_BASE, DST_BASE = 4096, 16 << 20
TOKENS, DIM, HEADS = 256, 128, 28*8
HEAD_BYTES = TOKENS*(2*DIM+8)


def sources(rv32=False):
    files = [ROOT / p for p in ("vendor/openTPU/rtl/tech/generic/otpu_tech_ram.sv",
            "vendor/openTPU/rtl/mem/otpu_native_dram.sv","rtl/m1/rkv_m1_native_retirement.sv",
            "rtl/m1/rkv_m1_native_memory.sv","rtl/m1/rkv_m1_memory_arbiter.sv","rtl/v2/rkv_kv_copy.sv",
            "vendor/openTPU/sim/verilator/otpu_native_mem.sv","tb/v2/tb_kv_copy.sv")]
    if rv32:
        files += [ROOT/"vendor/picorv32/picorv32.v", ROOT/"tb/v2/kv_copy_rv32.sv"]
    return files


def descriptor_rows(mode, head, valid, saved):
    base = head*HEAD_BYTES
    if mode=="flat":
        for offset,size in spans(valid,TOKENS,DIM,1):
            yield 0,base+offset,size
        return
    size = saved if mode=="full" else valid
    yield 0,base,size*DIM
    yield 0,base+TOKENS*DIM,size*4
    if mode=="full":
        yield 0,base+TOKENS*(DIM+4),TOKENS*DIM
    else:
        yield 1,base+TOKENS*(DIM+4),valid
    yield 0,base+TOKENS*(2*DIM+4),size*4


def initial_image():
    prefix = PREFIX.read_bytes()
    expected = read(ROOT/"assets/reference/summary.json")["runs"]["native"]["prefix_sha256"]
    if len(prefix)!=HEADS*HEAD_BYTES or hashlib.sha256(prefix).hexdigest()!=expected:
        raise ValueError("Incorrect M1 numeric prefix fixture")
    image = bytearray([0x3c])*MEM_BYTES
    image[SRC_BASE:SRC_BASE+len(prefix)] = prefix
    image[DST_BASE:DST_BASE+len(prefix)] = bytes([0xa5])*len(prefix)
    return image


def prepare_case(out, initial, name, mode, lengths):
    import numpy as np
    dtype = np.dtype([("k","u1",(TOKENS,DIM)),("ks","u1",(TOKENS,4)),
                      ("vt","u1",(DIM,TOKENS)),("vs","u1",(TOKENS,4))])
    prefix = np.frombuffer(initial,dtype=dtype,count=HEADS,offset=SRC_BASE)
    expected = bytearray(initial)
    dst = np.frombuffer(expected,dtype=dtype,count=HEADS,offset=DST_BASE)
    descs = []
    useful = 0
    for head, (valid,saved) in enumerate(lengths):
        if not 0<valid<=saved<=TOKENS:
            raise ValueError("Invalid source or match length")
        keep = saved if mode=="full" else valid
        for field in ("k","ks","vs"):
            dst[head][field][:keep] = prefix[head][field][:keep]
        vt = TOKENS if mode=="full" else valid
        dst[head]["vt"][:,:vt] = prefix[head]["vt"][:,:vt]
        useful += valid*(2*DIM+8)
        descs.extend(descriptor_rows(mode,head,valid,saved))
    result = dict(name=name, mode=mode, descriptors=len(descs), valid_bytes=useful,
                  expected_image=hashlib.sha256(expected).hexdigest(),
                  expected_dst=hashlib.sha256(dst.tobytes()).hexdigest())
    # The logical service port selects full 32-bit words. A partial word must preserve
    # its unselected bytes via a destination read in this first single-outstanding design.
    result["source_chunks"] = sum((DIM if v else 1)*((size+127)//128) for v,_,size in descs)
    result["destination_rmw_chunks"] = sum((DIM if v else 1)*bool(size%4) for v,_,size in descs)
    result["strobed_bytes"] = sum((DIM if v else 1)*((size+3)//4*4) for v,_,size in descs)
    folder = out/name
    folder.mkdir()
    header = f"{len(descs)} {SRC_BASE:x} {SRC_BASE+prefix.nbytes:x} {DST_BASE:x} {DST_BASE+prefix.nbytes:x}"
    with (folder/"copy.txt").open("x",encoding="ascii",newline="\n") as stream:
        stream.write(header+"\n")
        for vertical,offset,length in descs:
            stream.write(f"{vertical} {SRC_BASE+offset:x} {DST_BASE+offset:x} {length}\n")
    result["descriptor_sha256"] = sha(folder/"copy.txt")
    golden = out/(result["expected_dst"]+".kv")
    if not golden.exists():
        golden.write_bytes(dst.tobytes())
    return result


def prepare(args,out,report):
    initial = initial_image()
    (out/"dram_0.bin").write_bytes(swap_words(initial).tobytes())
    trial = read(TRIAL)["prefix_trial"]
    extent = {r["id"]:r for r in trial["extent_study"]["record"]["rows"]}
    report.update(prefix_sha256=sha(PREFIX),trial_sha256=sha(TRIAL),dram_sha256=sha(out/"dram_0.bin"), cases=[])
    for r in trial["restore"]:
        valid = r["restored_tokens"]
        if not valid:
            continue
        # For a single partial native tile, the entire VT tile and the saved K/KS/VS rows were written.
        saved,rem = divmod(r["cache_write_bytes"]-HEADS*TOKENS*DIM,HEADS*(DIM+8))
        if rem or not 0<valid<=saved<=TOKENS:
            raise ValueError("Recorded restore is not a single partial native tile")
        for mode in ("full","flat","strided"):
            case = prepare_case(out,initial,f"match-{valid}-{mode}",mode,[(valid,saved)]*HEADS)
            if mode!="full" and case["expected_dst"]!=extent[r["id"]]["destination_sha256"]:
                raise ValueError("Independent destination differs from the published valid-span probe")
            case.update(matched_tokens=valid,saved_tokens=saved,source_operation=r["id"])
            report["cases"].append(case)
    limits = (1,2,3,4,63,64,65,127,128,129,255,256)
    report["cases"].append(prepare_case(out,initial,"boundaries","strided",[(k,TOKENS) for k in limits]))


def build(args,out,report):
    report["enable_2d"] = not args.flat_only
    report["rv32_available"] = args.rv32
    flags=[f"-GENABLE_2D={int(not args.flat_only)}"]
    if args.rv32:
        flags.append("+define+RKV_COPY_RV32")
    compile_sim(args,out,report,TOP,sources(args.rv32),flags)


def firmware(args,out,report,source=None,*,defines=()):
    prefix=args.toolchain.resolve()/"bin"/"riscv-none-elf-"
    suffix=".exe" if os.name=="nt" else ""
    gcc,objcopy=[str(prefix)+name+suffix for name in ("gcc","objcopy")]
    files=[ROOT/"firmware/start.S",source or ROOT/"firmware/v2/kv_copy_bench.c",ROOT/"firmware/m1/link.ld"]
    report["firmware_sources"]={f.relative_to(ROOT).as_posix():sha(f) for f in files}
    report["compiler"]=subprocess.check_output([gcc,"--version"],text=True).splitlines()[0]
    cmd=[gcc,"-march=rv32i","-mabi=ilp32","-O2","-ffreestanding","-fno-builtin","-nostdlib",*("-D"+name for name in defines),
         "-msmall-data-limit=0","-mno-relax","-Wall","-Wextra","-Werror","-Wl,--no-relax",
         "-T",str(files[2]),"-o",str(out/"firmware.elf"),str(files[0]),str(files[1])]
    report["compile_command"]=cmd
    with (out/"compile.log").open("w") as log:
        subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,check=True)
        subprocess.run([objcopy,"-O","binary",out/"firmware.elf",out/"firmware.bin"],stdout=log,stderr=subprocess.STDOUT,check=True)
    data=(out/"firmware.bin").read_bytes()
    if not 0<len(data)<0xd000:
        raise ValueError("RV32 code outside local program RAM")
    rom=data.ljust(65536,b"\0")
    (out/"firmware.hex").write_text("".join(f"{int.from_bytes(rom[i:i+4],'little'):08x}\n"
                                           for i in range(0,len(rom),4)),encoding="ascii",newline="\n")
    report.update(bytes=len(data),firmware_sha256=sha(out/"firmware.bin"),hex_sha256=sha(out/"firmware.hex"))


def faults(args,out,report):
    paths=[ROOT/"rtl/v2/rkv_kv_copy.sv",ROOT/"tb/v2/tb_kv_copy_faults.sv"]
    exe=compile_sim(args,out,report,"tb_kv_copy_faults",paths)
    with (out/"simulation.log").open("w") as log:
        subprocess.run([str(exe)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=60)
    if "KV_COPY_FAULTS_PASS" not in (out/"simulation.log").read_text().splitlines():
        raise ValueError("Missing copy retirement/fault test result")


def run(args,out,report):
    build_dir, fixture = args.build.resolve(),args.fixture.resolve()
    built, prepared = read(build_dir/"summary.json"), read(fixture/"summary.json")
    exe = build_dir/"obj"/("V"+TOP)
    if (built["status"],built["action"],prepared["status"],prepared["action"])!=("passed","build","passed","prepare"):
        raise ValueError("Incomplete KV copy build or fixture")
    if (sha(exe)!=built["executable_sha256"] or built["rtl_sources"]!={p.relative_to(ROOT).as_posix():sha(p) for p in sources(built["rv32_available"])}
            or sha(fixture/"dram_0.bin")!=prepared["dram_sha256"]):
        raise ValueError("Changed executable, RTL or initial memory")
    if args.firmware:
        args.firmware=args.firmware.resolve()
        fw=read(args.firmware/"summary.json")
        if not built["rv32_available"] or (fw["status"],fw["action"])!=("passed","firmware") or fw["hex_sha256"]!=sha(args.firmware/"firmware.hex"):
            raise ValueError("RV32 feeder requires an enabled build and verified firmware")
        sys.path.insert(0,str(ROOT/"tools/m1"))
        from software_cpu_cost import verify_program
        verify_program(args.firmware,fw)
        report["firmware_sha256"]=fw["firmware_sha256"]
    report.update(seed=args.seed,stall_percent=args.stall,minimum_read_latency=args.latency,write_notice_lag=args.write_lag,
                  level="L2",executable_sha256=sha(exe),build_sha256=sha(build_dir/"summary.json"),
                  fixture_sha256=sha(fixture/"summary.json"),verilator=built["verilator"],cxx=built["cxx"],
                  frontend="PicoRV32" if args.firmware else "ideal",enable_2d=built["enable_2d"],cases=[])
    initial = initial_image()
    for case in prepared["cases"]:
        if not built["enable_2d"] and case["mode"]=="strided":
            continue
        if args.firmware and "matched_tokens" not in case:
            continue  # the firmware consumes a single observed length for a full 28-layer slot
        name=case["name"]
        path=out/name
        path.mkdir()
        report["running_case"]=name
        save(out/"summary.json",report)
        desc = fixture/name/"copy.txt"
        if sha(desc)!=case["descriptor_sha256"]:
            raise ValueError("Descriptor stream changed")
        shutil.copyfile(desc,path/"copy.txt")
        try:
            os.link(fixture/"dram_0.bin",path/"dram_0.bin")
        except OSError:
            shutil.copyfile(fixture/"dram_0.bin",path/"dram_0.bin")
        cmd=[str(exe),f"+dir={path}",f"+axi_seed={args.seed}",f"+axi_stall={args.stall}",
             f"+axi_lat={args.latency}",f"+nat_wdl={args.write_lag}","+nat_cq=16","+nat_wq=16"]
        if args.firmware:
            cmd+=["+cpu_feeder",f"+firmware={args.firmware/'firmware.hex'}",
                  f"+mode={('full','flat','strided').index(case['mode'])}",
                  f"+matched={case['matched_tokens']}",f"+saved={case['saved_tokens']}"]
        with (path/"simulation.log").open("w") as log:
            subprocess.run(cmd,cwd=path,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=600)
        lines=(path/"simulation.log").read_text().splitlines()
        pmu=[line for line in lines if line.startswith("COPY_METRICS ")]
        if len(pmu)!=1 or "KV_COPY_RTL_PASS" not in lines:
            raise ValueError("Missing RTL copy checks")
        fields=("descriptors","core_cycles","source_reads","destination_rmw_reads","logical_writes",
                "native_read_beats","native_write_beats","strobed_bytes","native_command_stall_channel_cycles","rejections_checked")
        counters=dict(zip(fields,map(int,pmu[0].split()[1:]),strict=True))
        feeder=[line.split()[1:] for line in lines if line.startswith("COPY_FEEDER ")]
        if len(feeder)!=1:
            raise ValueError("Missing descriptor-source timing")
        use_cpu,window,idle,waiting,instructions=map(int,feeder[0])
        if use_cpu!=int(bool(args.firmware)) or window<=0 or (use_cpu and instructions<=case["descriptors"]):
            raise ValueError("Incorrect feeder identity or timing")
        counters.update(issue_to_consume_cycles=window,descriptor_idle_cycles=idle,
                        cq_backpressure_cycles=waiting,rv32_retired_instructions=instructions)
        if (counters["descriptors"]!=case["descriptors"] or counters["source_reads"]!=case["source_chunks"] or
                counters["logical_writes"]!=counters["source_reads"] or counters["destination_rmw_reads"]!=case["destination_rmw_chunks"] or
                counters["strobed_bytes"]!=case["strobed_bytes"]):
            raise ValueError(f"KV copy counters do not conserve work: {name} {counters}")
        dump = path/"dram_out_0.bin"
        digest = sha(dump)
        if digest!=case["expected_image"]:
            expected = initial.copy()
            expected[DST_BASE:DST_BASE+HEADS*HEAD_BYTES]=(fixture/(case["expected_dst"]+".kv")).read_bytes()
            got=dump.read_bytes()
            at=next((i for i,(x,y) in enumerate(zip(got,expected)) if x!=y),min(len(got),len(expected)))
            raise ValueError(f"KV copy memory mismatch {name} at byte {at:#x}, got SHA-256 {digest}")
        report["cases"].append({**case,**counters,"actual_image_sha256":digest,"log_sha256":sha(path/"simulation.log")})
        print(name,counters["core_cycles"],digest[:12],flush=True)
    report.pop("running_case")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build")
    b.add_argument("--flat-only",action="store_true",help="Elaborate the flat-only control ablation")
    b.add_argument("--rv32",action="store_true",help="Include the optional real RV32I descriptor producer")
    fault=sub.add_parser("faults")
    for parser in (b,fault):
        parser.add_argument("--jobs",type=int,default=4)
        parser.add_argument("--threads",type=int,default=1)
    f=sub.add_parser("prepare")
    fw=sub.add_parser("firmware")
    fw.add_argument("--toolchain",type=Path,required=True)
    r=sub.add_parser("run")
    r.add_argument("--fixture",type=Path,required=True)
    r.add_argument("--build",type=Path,required=True)
    r.add_argument("--firmware",type=Path,help="Feed descriptors from the checked RV32I binary")
    r.add_argument("--seed",type=int,default=7440)
    r.add_argument("--stall",type=int,default=10)
    r.add_argument("--latency",type=int,default=8)
    r.add_argument("--write-lag",type=int,default=12)
    for parser in (b,f,r,fault,fw):
        parser.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    if args.action=="run" and not (0<=args.stall<100 and args.latency>0 and args.write_lag>=0):
        p.error("Invalid native timing configuration")
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    report=manifest([Path(__file__).resolve(),ROOT/"tools/v2/common.py",ROOT/"tools/v2/n0_rtl.py",ROOT/"tools/v2/extent_study.py"])
    report.update(action=args.action,status="running")
    save(out/"summary.json",report)
    try:
        {"build":build,"prepare":prepare,"run":run,"faults":faults,"firmware":firmware}[args.action](args,out,report)
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(out/"summary.json",report)


if __name__=="__main__":
    main()
