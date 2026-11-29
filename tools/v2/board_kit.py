"""Build or verify the W1 board payload against the archived numerical and firmware evidence."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from zipfile import ZipFile

from common import ROOT, read, save, sha
from n0_rtl import swap_words
from w1_rtl import check, physical_plan, device_commands, write_geometry

ABI=0x52563231
SCHEMA="rkv-v2-board-kit-1"


def work_signature(commands):
    """Hash logical tokens, emissions and ownership events independently of tile grouping."""
    events=[]
    for c in commands:
        ctx=(c["call"],c["slot"],c["gen"])
        if c["op"]=="compute":
            phase="decode" if c.get("decode") else "prefill"
            events.extend((*ctx,phase,c["position"]+i) for i in range(c["count"]))
            if c.get("emit"):
                events.append((*ctx,"emit",c["position"]+c["count"],c["output_id"],c["logits_sha256"],c["valid_kv_sha256"]))
        else:
            events.append((*ctx,c["op"],c["position"],c["count"],c.get("peer_gen",0),c.get("status",0)))
    return hashlib.sha256(json.dumps(events,separators=(",",":")).encode("ascii")).hexdigest()


def reference():
    evidence=ROOT/"evidence/v2"
    inputs=evidence/"w1-runtime";ablation=evidence/"w1-restore-ablation"
    frames=read(inputs/"summary.json");pair=read(ablation/"summary.json")
    for path,summary in ((inputs,frames),(ablation,pair)):
        check(sha(path/"raw.zip")==summary["artifacts"]["raw.zip"],"Archived W1 evidence changed")
    with ZipFile(ablation/"raw.zip") as z:
        rom=z.read("runs/7440-auto/firmware.hex")
        ref=json.loads(z.read("runs/7440-auto/summary.json"))
    with ZipFile(inputs/"raw.zip") as z:
        geom=json.loads(z.read("fixture/layout.json"));arena=json.loads(z.read("fixture/arena.json"))
        trace=z.read("fixture/workload.jsonl")
        plan=device_commands(json.loads(z.read("fixture/restore/commands.json")))
        cancelled=json.loads(z.read("runs/cancel/summary.json"))
    check(ref["status"]==cancelled["status"]=="passed" and ref["native_image_sha256"]==pair["packed_image_sha256"]
          and hashlib.sha256(rom).hexdigest()==ref["deployed_hex_sha256"]==pair["deployed_hex_sha256"]
          and hashlib.sha256(trace).hexdigest()==ref["trace_sha256"] and len(rom.splitlines())==16384,"Invalid W1 reference")
    schedules={}
    for name,trial in (("normal",ref),("cancel",cancelled)):
        rows=physical_plan(plan,name=="cancel")
        for p,c in zip(rows,trial["commands"],strict=True):
            check(p["tag"]==c["tag"] and p["slot"]==c["slot"] and p["gen"]==c["gen"] and p["status"]==c["status"],
                  "Mismatch in reference command identities")
            if "slot_sha256" in c:p["slot_sha256"]=c["slot_sha256"]
        schedules[name]=rows
    spec=dict(geometry=geom,arena=arena,tool_delays=ref["tool_delays_cycles"],tokens=[r["id"] for r in ref["tokens"]]
              if all("id" in r for r in ref["tokens"]) else [c["token"] for c in ref["commands"] if "token" in c],
              messages=ref["messages"],schedules=schedules)
    check(spec["tokens"]==[24,151645]*3,"Unexpected W1 EOS trace")
    return rom,trace,spec,pair


def emit(a):
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    rom,trace,spec,prior=reference()
    check(sha(a.image)==prior["packed_image_sha256"] and a.image.stat().st_size==spec["arena"]["limit"],
          "Supply the qualified native W1 image, including its complete program arena")
    (out/"firmware.hex").write_bytes(rom)
    (out/"workload.jsonl").write_bytes(trace)
    save(out/"expected.json",spec)
    with a.image.open("rb") as src,(out/"ddr-le.bin").open("xb") as dst:
        for chunk in iter(lambda:src.read(8<<20),b""):dst.write(swap_words(chunk))
    shutil.copyfile(ROOT/"models/Qwen3-0.6B-hf/LICENSE",out/"MODEL-LICENSE")
    names=("firmware.hex","workload.jsonl","expected.json","ddr-le.bin","MODEL-LICENSE")
    save(out/"manifest.json",dict(schema=SCHEMA,abi=ABI,native_image_sha256=prior["packed_image_sha256"],
         endian="little-endian FPGA AXI bytes",logical_bytes=1<<31,ddr_image_bytes=a.image.stat().st_size,
         files={n:sha(out/n) for n in names}))
    print(verify(out))


def verify(out):
    m=read(out/"manifest.json")
    if m["schema"]=="rkv-v2-dag-board-kit-1":
        from dag_board_kit import verify as verify_dag
        return verify_dag(out)
    if m["schema"]=="rkv-v2-wide-board-kit-1":
        from board_wide_kit import verify_expanded
        return verify_expanded(out)
    rom,trace,spec,prior=reference()
    names={"firmware.hex","workload.jsonl","expected.json","ddr-le.bin","MODEL-LICENSE"}
    check(m["schema"]==SCHEMA and m["abi"]==ABI and set(m["files"])==names and
          all(sha(out/n)==h for n,h in m["files"].items()),"Changed board payload")
    check((out/"firmware.hex").read_bytes()==rom and (out/"workload.jsonl").read_bytes()==trace and
          m["files"]["MODEL-LICENSE"]==sha(ROOT/"models/Qwen3-0.6B-hf/LICENSE") and
          spec==read(out/"expected.json") and m["logical_bytes"]==1<<31 and
          (out/"ddr-le.bin").stat().st_size==m["ddr_image_bytes"]==spec["arena"]["limit"],"Unqualified deployment")
    be=hashlib.sha256()
    with (out/"ddr-le.bin").open("rb") as image:
        for chunk in iter(lambda:image.read(8<<20),b""):be.update(swap_words(chunk))
        check(be.hexdigest()==prior["packed_image_sha256"]==m["native_image_sha256"],"Incorrect AXI word order")
        for at in spec["geometry"]["message_words"]:
            image.seek(at);check(image.read(4)==bytes.fromhex("dec0c07f"),"Reducer input already filled")
        with ZipFile(ROOT/"evidence/v2/w1-runtime/raw.zip") as z:
            for key,at in spec["arena"]["addresses"].items():
                native=z.read("fixture/programs/"+key+".bin")
                image.seek(at)
                check(at%128==0 and spec["arena"]["base"]<=at<at+len(native)<=spec["arena"]["limit"] and
                      hashlib.sha256(native).hexdigest()==key and image.read(len(native))==native,"Bad deployed kernel "+key)
    return dict(status="verified",rom_bytes=len(rom.splitlines())*4,ddr_bytes=m["ddr_image_bytes"],
                programs=len(spec["arena"]["addresses"]),normal_commands=len(spec["schedules"]["normal"]),
                cancel_commands=len(spec["schedules"]["cancel"]),hardware_actions=[])


def restore(a):
    """Restore the simulator byte order, original native programs and board ROM entirely offline."""
    kit=a.kit.resolve();out=a.output.resolve()
    if read(kit/"manifest.json")["schema"]=="rkv-v2-dag-board-kit-1":
        from dag_board_kit import restore_input
        return restore_input(kit,out)
    if read(kit/"manifest.json")["schema"]=="rkv-v2-wide-board-kit-1":
        from board_wide_kit import restore_runtime
        return restore_runtime(kit,out)
    verify(kit);out.mkdir(parents=True,exist_ok=False)
    fixture=out/"fixture";fw=out/"firmware";runtime=out/"runtime"
    for d in (fixture,fw,runtime,fixture/"programs"):d.mkdir()
    with ZipFile(ROOT/"evidence/v2/w1-runtime/raw.zip") as z:
        metadata=json.loads(z.read("fixture/summary.json"));names={k.replace("\\","/"):v for k,v in metadata["inputs"].items()}
        expected={"arena.json","layout.json","workload.jsonl","cold/calls.json","cold/commands.json","restore/calls.json","restore/commands.json","dram_0.bin"}
        check(set(names)==expected,"Unrecognized archived input set")
        for n in sorted(expected-{"dram_0.bin"}):
            dst=fixture/n;dst.parent.mkdir(exist_ok=True);dst.write_bytes(z.read("fixture/"+n))
            check(sha(dst)==names[n],"Changed archived fixture member "+n)
        for h in read(fixture/"arena.json")["addresses"]:
            dst=fixture/"programs"/(h+".bin");dst.write_bytes(z.read("fixture/programs/"+h+".bin"))
            check(sha(dst)==h,"Changed NPU program "+h)
        save(fixture/"summary.json",metadata)
    with (kit/"ddr-le.bin").open("rb") as src,(fixture/"dram_0.bin").open("xb") as dst:
        for chunk in iter(lambda:src.read(8<<20),b""):dst.write(swap_words(chunk))
    check(sha(fixture/"dram_0.bin")==names["dram_0.bin"],"Different restored simulation image")
    with ZipFile(ROOT/"evidence/v2/w1-restore-ablation/raw.zip") as z:
        f=json.loads(z.read("firmware/summary.json"));binary=z.read("firmware/firmware.bin")
        check(len(binary)==f["bytes"] and hashlib.sha256(binary).hexdigest()==f["firmware_sha256"],"Archived CPU binary mismatch")
        (fw/"firmware.bin").write_bytes(binary)
        rom=binary.ljust(65536,b"\0")
        (fw/"firmware.hex").write_text("".join(f"{int.from_bytes(rom[i:i+4],'little'):08x}\n" for i in range(0,65536,4)),encoding="ascii",newline="\n")
        check(sha(fw/"firmware.hex")==f["hex_sha256"],"Different stand-alone ROM");save(fw/"summary.json",f)
    shutil.copyfile(kit/"firmware.hex",runtime/"firmware.hex")
    try:os.link(fixture/"dram_0.bin",runtime/"dram_0.bin")
    except OSError:shutil.copyfile(fixture/"dram_0.bin",runtime/"dram_0.bin")
    delays=write_geometry(runtime,read(fixture/"arena.json"),read(fixture/"layout.json"),read(fixture/"restore/calls.json"))
    result=dict(status="restored",kit_manifest_sha256=sha(kit/"manifest.json"),native_image_sha256=names["dram_0.bin"],
                firmware_sha256=f["firmware_sha256"],deployed_hex_sha256=sha(runtime/"firmware.hex"),
                geometry_sha256=sha(runtime/"geometry.txt"),tool_delays=delays)
    save(out/"summary.json",result);print(result)


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    e=sub.add_parser("prepare");e.add_argument("--image",type=Path,required=True);e.add_argument("--output",type=Path,required=True)
    v=sub.add_parser("verify");v.add_argument("--kit",type=Path,required=True)
    r=sub.add_parser("restore");r.add_argument("--kit",type=Path,required=True);r.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    if a.action=="prepare":emit(a)
    elif a.action=="restore":restore(a)
    else:print(verify(a.kit))


if __name__=="__main__":main()
