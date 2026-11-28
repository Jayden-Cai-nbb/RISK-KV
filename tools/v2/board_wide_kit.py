"""Create/apply the small same-bit tile overlay on the released V2 board payload."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import json
from zipfile import ZipFile

from board_kit import ABI,reference,work_signature
from common import ROOT,read,save,sha
from kv_copy_rtl import firmware
from n0_rtl import swap_words
from w1_rtl import check,device_commands,physical_plan,deployment_table,write_geometry

DELTA="rkv-v2-wide-overlay-1"
EXPANDED="rkv-v2-wide-board-kit-1"
SMALL=("firmware.hex","wide-plan.json","extra-le.bin")


def identity(c):
    return (c["op"],c["call"],c["slot"],c["gen"],c["position"],c["count"],c["status"],bool(c.get("emit")))


def expanded_spec(meta):
    _,_,spec,_=reference();source=spec["schedules"];arena=meta["arena"];sizes=meta["program_bytes"]
    old_arena=spec["arena"]
    check(arena["base"]==old_arena["base"] and arena["limit"]<=1<<31 and
          all(arena["addresses"].get(h)==a for h,a in old_arena["addresses"].items()) and
          set(arena["addresses"])==set(sizes),"Changed shared immutable model/program allocation")
    wide=device_commands(meta["capture"])
    check(len(wide)==42,"Unexpected wide W1 plan length")
    schedules={}
    for label in ("normal","cancel"):
        rows=physical_plan(wide,label=="cancel")
        check(work_signature(rows)==work_signature(source[label]),"Different mathematical W1, ownership or prefix strategy")
        original={identity(c):c for c in source[label] if "slot_sha256" in c}
        seen=set()
        for c in rows:
            if c.get("emit") or c["op"] in ("restore","scrub"):
                key=identity(c);check(key in original,"New numerical boundary in wide W1");seen.add(key)
                o=original[key];c["slot_sha256"]=o["slot_sha256"]
                for prop in ("logits_sha256","valid_kv_sha256","restored_kv_sha256"):
                    if prop in o:check(o[prop]==c[prop],"Wrong reference "+prop)
        check(seen==set(original),"Dropped checkpoint");schedules[label]=rows
    with ZipFile(ROOT/"evidence/v2/prefill-tile/raw.zip") as z:
        gold=json.loads(z.read("fixture/golden.json"))["checkpoints"]
    spec.update(arena=arena,wide_schedules=schedules,prefix_kv={n:gold[n]["kv_sha256"] for n in ("4","8")})
    return spec


def tables(spec,sizes):
    return [deployment_table(spec[k]["normal"],spec["arena"],lambda h:sizes[h]//32) for k in ("schedules","wide_schedules")]


def prepare(a,out):
    from board_kit import verify
    base=a.base.resolve();verify(base);union=a.union.resolve()
    u=read(union/"summary.json");orig=read(base/"manifest.json");arena=read(union/"arena.json")
    check(u["status"]=="passed" and u["merged_pairs"]==30 and u["checkpoint_pairs"]==9 and
          sha(union/"dram_0.bin")==u["shared_image_sha256"],"Unqualified full W1 union")
    sizes={k:(union/"programs"/(k+".bin")).stat().st_size for k in arena["addresses"]}
    meta=dict(arena=arena,program_bytes=sizes,capture=read(union/"tile8/restore/commands.json"),
              numeric_plan_sha256=sha(union/"paired-plan.json"),union_receipt_sha256=sha(union/"summary.json"))
    spec=expanded_spec(meta);base_len=orig["ddr_image_bytes"]
    first=hashlib.sha256()
    with (union/"dram_0.bin").open("rb") as src:
        remaining=base_len
        while remaining:
            buf=src.read(min(8<<20,remaining));check(buf,"Short base image");first.update(buf);remaining-=len(buf)
        extra=swap_words(src.read()).tobytes()
    check(first.hexdigest()==orig["native_image_sha256"] and base_len+len(extra)==arena["limit"],"Old W1 memory differs")
    (out/"extra-le.bin").write_bytes(extra)
    compiled=out/"compiler";compiled.mkdir();f={}
    firmware(a,compiled,f,ROOT/"firmware/v2/w1_runtime.c",defines=("RKV_DUAL_W1_PLAN",))
    nm=a.toolchain.resolve()/"bin"/("riscv-none-elf-nm.exe" if os.name=="nt" else "riscv-none-elf-nm")
    symbols=subprocess.check_output([str(nm),"--defined-only",str(compiled/"firmware.elf")],text=True)
    end,=[int(l.split()[0],16) for l in symbols.splitlines() if l.split()[-1]=="_bss_end"]
    binary=(compiled/"firmware.bin").read_bytes();rom=bytearray(binary.ljust(65536,b"\0"))
    t4,t8=tables(spec,sizes)
    check(end<=0x8000 and len(binary)<0x8000 and 0x8000+len(t4)<=0x9000 and 0x9000+len(t8)<0xd000,"Dual ROM overlap")
    rom[0x8000:0x8000+len(t4)]=t4;rom[0x9000:0x9000+len(t8)]=t8
    (out/"firmware.hex").write_text("".join(f"{w:08x}\n" for (w,) in struct.iter_unpack("<I",rom)),encoding="ascii",newline="\n")
    meta.update(firmware_bytes=len(binary),firmware_sha256=f["firmware_sha256"],bss_end=end,compiler=f["compiler"],
                firmware_sources=f["firmware_sources"])
    save(out/"wide-plan.json",meta)
    save(out/"manifest.json",dict(schema=DELTA,base_manifest_sha256=sha(base/"manifest.json"),base_bytes=base_len,
        native_image_sha256=u["shared_image_sha256"],files={n:sha(out/n) for n in SMALL}))


def verify_delta(base,delta):
    from board_kit import verify
    verify(base);d=read(delta/"manifest.json");m=read(base/"manifest.json")
    check(d["schema"]==DELTA and set(d["files"])==set(SMALL) and all(sha(delta/n)==h for n,h in d["files"].items()) and
          sha(base/"manifest.json")==d["base_manifest_sha256"]==read(ROOT/"evidence/v2/vu440-preflight/delivery.json")["kit_sha256"]
          and m["ddr_image_bytes"]==d["base_bytes"],"Wrong base or overlay")
    return d


def apply(a,out):
    base=a.base.resolve();delta=a.delta.resolve();d=verify_delta(base,delta)
    for n in ("MODEL-LICENSE","workload.jsonl"):shutil.copyfile(base/n,out/n)
    for n in ("firmware.hex","wide-plan.json"):shutil.copyfile(delta/n,out/n)
    with (out/"ddr-le.bin").open("xb") as dst:
        for f in (base/"ddr-le.bin",delta/"extra-le.bin"):
            with f.open("rb") as src:shutil.copyfileobj(src,dst,8<<20)
    save(out/"expected.json",expanded_spec(read(out/"wide-plan.json")))
    files=("firmware.hex","wide-plan.json","MODEL-LICENSE","workload.jsonl","ddr-le.bin","expected.json")
    save(out/"manifest.json",dict(schema=EXPANDED,abi=ABI,max_prefill_rows=8,logical_bytes=1<<31,
        base_manifest_sha256=d["base_manifest_sha256"],base_bytes=d["base_bytes"],overlay_sha256=sha(delta/"manifest.json"),
        ddr_image_bytes=(out/"ddr-le.bin").stat().st_size,native_image_sha256=d["native_image_sha256"],files={n:sha(out/n) for n in files}))
    print(verify_expanded(out))


def verify_expanded(out):
    m=read(out/"manifest.json");meta=read(out/"wide-plan.json");spec=expanded_spec(meta)
    _,trace,original,prior=reference()
    files={"firmware.hex","wide-plan.json","MODEL-LICENSE","workload.jsonl","ddr-le.bin","expected.json"}
    check(m["schema"]==EXPANDED and m["abi"]==ABI and m["max_prefill_rows"]==8 and m["logical_bytes"]==1<<31 and
          set(m["files"])==files and all(sha(out/n)==h for n,h in m["files"].items()) and
          m["files"]["MODEL-LICENSE"]==sha(ROOT/"models/Qwen3-0.6B-hf/LICENSE") and
          (out/"workload.jsonl").read_bytes()==trace and spec==read(out/"expected.json"),"Invalid expanded W1 kit")
    rom=b"".join(int(w,16).to_bytes(4,"little") for w in (out/"firmware.hex").read_text().splitlines())
    t4,t8=tables(spec,meta["program_bytes"]);n=meta["firmware_bytes"]
    check(len(rom)==65536 and hashlib.sha256(rom[:n]).hexdigest()==meta["firmware_sha256"] and not any(rom[n:0x8000]) and
          rom[0x8000:0x8000+len(t4)]==t4 and rom[0x9000:0x9000+len(t8)]==t8 and not any(rom[0x8000+len(t4):0x9000]) and
          not any(rom[0x9000+len(t8):]),"Incorrect dual firmware or descriptor tables")
    with (out/"ddr-le.bin").open("rb") as image:
        oldh=hashlib.sha256();complete=hashlib.sha256();remaining=m["base_bytes"]
        check(remaining==original["arena"]["limit"],"Wrong base length")
        while remaining:
            block=image.read(min(remaining,8<<20));check(block,"Truncated immutable image");words=swap_words(block)
            oldh.update(words);complete.update(words);remaining-=len(block)
        for block in iter(lambda:image.read(8<<20),b""):complete.update(swap_words(block))
        check(image.tell()==spec["arena"]["limit"]==m["ddr_image_bytes"] and oldh.hexdigest()==prior["packed_image_sha256"] and
              complete.hexdigest()==m["native_image_sha256"],"Word order or original W1 data changed")
        for h,at in spec["arena"]["addresses"].items():
            count=meta["program_bytes"][h];check(0<count<=32768*4 and count%32==0 and at%128==0 and
                spec["arena"]["base"]<=at<at+count<=m["ddr_image_bytes"],"Invalid trusted program range")
            image.seek(at);check(hashlib.sha256(image.read(count)).hexdigest()==h,"Mismatch in packed program "+h)
    return dict(status="verified",rom_bytes=65536,ddr_bytes=m["ddr_image_bytes"],programs=len(meta["program_bytes"]),
        normal_commands=72,cancel_commands=76,wide_commands=42,wide_cancel_commands=46,hardware_actions=[])


def restore_runtime(kit,out):
    verify_expanded(kit);out.mkdir(parents=True,exist_ok=False);runtime=out/"runtime";runtime.mkdir()
    with (kit/"ddr-le.bin").open("rb") as src,(runtime/"dram_0.bin").open("xb") as dst:
        for block in iter(lambda:src.read(8<<20),b""):dst.write(swap_words(block))
    shutil.copyfile(kit/"firmware.hex",runtime/"firmware.hex");spec=read(kit/"expected.json")
    with ZipFile(ROOT/"evidence/v2/w1-runtime/raw.zip") as z:calls=json.loads(z.read("fixture/restore/calls.json"))
    delays=write_geometry(runtime,spec["arena"],spec["geometry"],calls)
    m=read(kit/"manifest.json");digest=sha(runtime/"dram_0.bin")
    check(digest==m["native_image_sha256"],"Restored image differs")
    result=dict(status="restored",kit_manifest_sha256=sha(kit/"manifest.json"),native_image_sha256=digest,
                deployed_hex_sha256=sha(runtime/"firmware.hex"),tool_delays=delays,max_prefill_rows=8)
    save(out/"summary.json",result);print(result)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    create=s.add_parser("prepare");merge=s.add_parser("apply")
    for sub,keys in ((create,("base","union","toolchain","output")),(merge,("base","delta","output"))):
        for k in keys:sub.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    {"prepare":prepare,"apply":apply}[a.action](a,out)
