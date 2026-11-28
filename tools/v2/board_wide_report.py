"""Verify the joint-ROM W1 board preflight and equal-eight-token service pair."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from board_kit import work_signature
from board_matrix import PREFILL
from board_wide_kit import expanded_spec, tables
from common import ROOT, read, save, sha
from rtl_report import add, numeric_log, receipt
from w1_prefill import routed_pair
from w1_rtl import check


def audit(z):
    def load(name):
        return json.loads(z.read(name))

    meta=load("wide-plan.json")
    spec=expanded_spec(meta)
    kit=load("kit.json")
    rom=z.read("firmware.hex")
    words=b"".join(int(w,16).to_bytes(4,"little") for w in rom.splitlines())
    check(len(words)==65536 and hashlib.sha256(rom).hexdigest()==kit["files"]["firmware.hex"] and
          hashlib.sha256(words[:meta["firmware_bytes"]]).hexdigest()==meta["firmware_sha256"],"Wrong paired ROM")
    for at,table in zip((0x8000,0x9000),tables(spec,meta["program_bytes"]),strict=True):
        check(words[at:at+len(table)]==table,"Deployed schedule differs")
    check(hashlib.sha256(z.read("wide-plan.json")).hexdigest()==kit["files"]["wide-plan.json"] and
          kit["base_manifest_sha256"]==read(ROOT/"evidence/v2/vu440-preflight/delivery.json")["kit_sha256"],"Wrong plan or base")
    setup=load("preflight/summary.json")
    ports=load("ports/summary.json")
    cases=load("matrix/summary.json")["cases"]
    check([(r["case"],r["policy"],r["tile_rows"]) for r in cases]==list(PREFILL) and
          ports["top"]=="rkv_m1_board_top" and ports["max_prefill_rows"]==8 and
          ports["bound_platform_sha256"]==setup["bound_platform_sha256"] and
          len(ports["interfaces"])==9 and sum(v["port_count"] for v in ports["interfaces"].values())==484,
          "Wrong station matrix or candidate top")
    built=load("rtl/summary.json")
    check(built["max_prefill_rows"]==8 and setup["payload"]["programs"]==len(meta["program_bytes"])==148 and
          setup["kit_sha256"]==hashlib.sha256(z.read("kit.json")).hexdigest(),"Wrong candidate build or image")
    runs={}
    for width in (4,8):
        label=f"tile{width}"
        result=load(label+"/summary.json")
        lines=z.read(label+"/events.log").decode().splitlines()
        seen=[list(map(int,l.split()[1:])) for l in lines if l.startswith("BOARD_CMD ")]
        final,=[l for l in lines if l.startswith("BOARD_TILE_PREFIX_PASS ")]
        rows,commands,cycles,reads,writes,retired=map(int,final.split()[1:])
        timing={s for s in result["options"] if s.startswith(("+axi_","+nat_"))}
        check(timing=={"+axi_seed=7440","+axi_stall=10","+axi_lat=8","+nat_wdl=12","+nat_cq=16","+nat_wq=16"} and
              result["case"]=="prefix" and result["tile_rows"]==width,"Different input or native memory conditions")
        check(rows==width and result["result"]==final and commands==len(seen)==1+8//width and
              [r[:4] for r in seen]==[[1,0,0,1]]+[[i,1,0,1] for i in range(2,commands+1)] and
              cycles>0 and reads>0 and writes==retired>0 and result["slot_sha256"]==spec["prefix_kv"]["8"],
              "Wrong board prefix, slot generation or retirement")
        check(result["executable_sha256"]==built["executable_sha256"] and result["native_image_sha256"]==kit["native_image_sha256"]
              and result["deployed_hex_sha256"]==kit["files"]["firmware.hex"],"Two rows did not run the same build or payload")
        runs[label]=dict(commands=commands,device_cycles=cycles,read_bytes=64*reads,write_beat_bytes=64*writes,retired_writes=retired)
    area=routed_pair(z,(("tile4","context4"),("tile8","context8")))
    for label in runs:
        source="rtl/v2/rkv_context_control.sv"
        check(load(f"ooc/{label}/summary.json")["sources"][source]==built["rtl_sources"][source],"Different context RTL in route and simulation")
    return dict(runs=runs,whole_slot_sha256=spec["prefix_kv"]["8"],programs=len(meta["program_bytes"]),
                deployed_hex_sha256=kit["files"]["firmware.hex"],native_image_sha256=kit["native_image_sha256"],
                firmware_bytes=meta["firmware_bytes"],ddr_bytes=kit["ddr_image_bytes"],
                work_sha256={k:work_signature(v) for k,v in spec["schedules"].items()},vendor_ports=484,context_ooc=area)


def collect(a):
    out=a.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"raw.zip","x") as z:
        for name,path in (("kit.json",a.kit/"manifest.json"),("wide-plan.json",a.kit/"wide-plan.json"),("firmware.hex",a.kit/"firmware.hex")):
            add(z,name,path.read_bytes())
        for label,path,status in (("rtl",a.build,"passed"),("ports",a.ports,"passed"),
                                  ("preflight",a.preflight,"offline_preflight_passed"),("matrix",a.matrix,"planned")):
            receipt(z,label,path,status)
        for width,folder,route in ((4,a.tile4,a.ooc4),(8,a.tile8,a.ooc8)):
            label=f"tile{width}"
            run=receipt(z,label,folder)
            check(run["slot_sha256"]==[sha(folder/f"slot-{s}.bin") for s in range(2)],"Changed RTL memory dump")
            numeric_log(z,label+"/events.log",folder/"simulation.log",("BOARD_",))
            ooc="ooc/"+label
            result=receipt(z,ooc,route,"routed")
            for f in (*result["reports"],"metrics.tsv"):add(z,ooc+"/"+f,(route/f).read_bytes())
    with ZipFile(out/"raw.zip") as z:result=audit(z)
    save(out/"summary.json",dict(status="passed",scope="joint board image and native service, first eight W1 tokens",
        raw_sha256=sha(out/"raw.zip"),result=result,physical_measurement="pending station"))
    return result


def verify(folder):
    summary=read(folder/"summary.json")
    check(sha(folder/"raw.zip")==summary["raw_sha256"],"Changed board pair archive")
    with ZipFile(folder/"raw.zip") as z:result=audit(z)
    check(result==summary["result"],"Changed board prefix or route measurements")
    return result


def bridge_result(archive,board):
    run=json.loads(archive.read("run/summary.json"))
    built=json.loads(archive.read("rtl/summary.json"))
    base_fw=json.loads(archive.read("default-firmware/summary.json"))
    digest=hashlib.sha256(archive.read("default-firmware/firmware.bin")).hexdigest()
    check(digest==base_fw["firmware_sha256"]==read(ROOT/"evidence/v2/w1-restore-ablation/summary.json")["firmware_sha256"],
          "The default standalone firmware changed")
    check(built["axi_bridge"] and run["case"]=="axi-reset" and run["executable_sha256"]==built["executable_sha256"] and
          run["deployed_hex_sha256"]==board["deployed_hex_sha256"] and run["native_image_sha256"]==board["native_image_sha256"],
          "AXI test used a different board program or image")
    for source in ("platform/m1/rkv_m1_native_axi.sv","tb/v2/tb_v2_board_axi_retire.sv"):
        check(hashlib.sha256(archive.read(source)).hexdigest()==built["rtl_sources"][source],"Different executed bridge or monitor")
    first,last=archive.read("events.log").decode().splitlines()
    check(first.startswith("BOARD_AXI_FIRST_WRITE_VERIFIED ") and last.startswith("BOARD_AXI_RECOVERY_PASS ") and
          run["result"]==last,"Incomplete bridge transcript")
    epoch,gen,scrub,native,reads,writes,verified=map(int,last.split()[1:])
    check(epoch==gen==2 and scrub*64==30277632 and native>0 and writes==verified>scrub and reads==native+verified,
          "Bridge transactions or slot reuse did not balance")
    return dict(epoch=epoch,reopened_generation=gen,first_verified_cycle=int(first.split()[1]),
                held_cycles_per_response=127,held_responses=["cancelled write B","its verification R","last scrub verification R"],
                scrub_writes=scrub,native_reads=native,axi_read_beats=reads,axi_write_beats=writes,
                verified_writes=verified,default_firmware_sha256=digest)


def collect_bridge(a):
    folder=a.evidence
    board=verify(folder)
    with ZipFile(folder/"bridge-raw.zip","x") as z:
        receipt(z,"rtl",a.build)
        receipt(z,"run",a.run)
        receipt(z,"default-firmware",a.default_firmware)
        add(z,"default-firmware/firmware.bin",(a.default_firmware/"firmware.bin").read_bytes())
        for source in ("platform/m1/rkv_m1_native_axi.sv","tb/v2/tb_v2_board_axi_retire.sv"):
            add(z,source,(ROOT/source).read_bytes())
        numeric_log(z,"events.log",a.run/"simulation.log",("BOARD_AXI_",))
    with ZipFile(folder/"bridge-raw.zip") as z:result=bridge_result(z,board)
    save(folder/"bridge.json",dict(status="passed",scope="production service and AXI bridge with functional memory",
         result=result,raw_sha256=sha(folder/"bridge-raw.zip")))
    return result


def verify_bridge(folder):
    record=read(folder/"bridge.json")
    check(sha(folder/"bridge-raw.zip")==record["raw_sha256"],"Changed AXI evidence")
    with ZipFile(folder/"bridge-raw.zip") as z:result=bridge_result(z,verify(folder))
    check(result==record["result"],"Changed bridge counts")
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    actions=p.add_subparsers(dest="action",required=True)
    c=actions.add_parser("collect")
    for name in ("kit","build","ports","preflight","matrix","tile4","tile8","ooc4","ooc8","output"):
        c.add_argument("--"+name,type=Path,required=True)
    actions.add_parser("verify").add_argument("--evidence",type=Path,required=True)
    b=actions.add_parser("collect-bridge")
    for name in ("build","run","default-firmware","evidence"):b.add_argument("--"+name,type=Path,required=True)
    actions.add_parser("verify-bridge").add_argument("--evidence",type=Path,required=True)
    a=p.parse_args()
    if a.action=="collect-bridge":print(collect_bridge(a))
    elif a.action=="verify-bridge":print(verify_bridge(a.evidence))
    else:print((collect(a) if a.action=="collect" else verify(a.evidence))["runs"])
