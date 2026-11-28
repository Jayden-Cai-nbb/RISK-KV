"""Archive production-interface, firmware and warm-reset evidence without a station or model."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from common import ROOT, read, save, sha
from rtl_report import add, receipt
from w1_rtl import check


def inspect(z):
    def item(path):return json.loads(z.read(path+"/summary.json"))
    port,setup,fw,reset,build,kit=[item(k) for k in ("ports","preflight","firmware-probe","reset","rtl","kit")]
    pin=json.loads(z.read("preflight/pin-plan.json"))
    check(port["top"]=="rkv_m1_board_top" and len(port["interfaces"])==9 and
          port["bound_platform_sha256"]==setup["bound_platform_sha256"] and
          pin["port_count"]==119 and setup["hardware_actions"]==[],"Wrong shell, pinout or staging")
    check(setup["kit_sha256"]==kit["kit_sha256"] and kit["payload"]==setup["payload"] and
          setup["payload"]["rom_bytes"]==65536 and setup["payload"]["normal_commands"]==72 and
          setup["payload"]["cancel_commands"]==76,"Unqualified station payload")
    events=[l.split() for l in z.read("reset/events.log").decode().splitlines()]
    commands=[[int(x) for x in row[1:]] for row in events if row[0]=="BOARD_CMD"]
    ids=[[t,op,slot,gen] for t,op,slot,gen,_ in commands]
    match=events[-1]
    check(ids==[[1,0,0,1],[2,1,0,1],[3,3,0,1],[4,0,0,2]] and match[:3]==["BOARD_RECOVERY_PASS","2","2"] and
          int(match[3])>0 and int(match[4])==4 and " ".join(match)==reset["result"] and
          build["executable_sha256"]==reset["executable_sha256"],"Warm reset skipped physical retirement or scrub")
    cases=fw["cases"]
    check(len(cases)==16 and {c["path"] for c in cases}=={"auto","flat","strided"} and
          {(49,14),(512,257),(256,1)}<={tuple(c["lengths"]) for c in cases} and
          any(c["hold_cycles"]>0 for c in cases),"Firmware stream probe lost a required case")
    return dict(port_count=sum(v["port_count"] for v in port["interfaces"].values()),vendor_ip_interfaces=len(port["interfaces"]),
                package_pins=pin["port_count"],deployed_hex_sha256=reset["deployed_hex_sha256"],
                native_image_sha256=reset["native_image_sha256"],rom_bytes=setup["payload"]["rom_bytes"],
                ddr_bytes=setup["payload"]["ddr_bytes"],kernels=setup["payload"]["programs"],
                firmware_port_cases=len(cases),reset_outstanding_writes=int(match[3]),reopened_generation=int(match[2]),
                reset_epoch=int(match[1]),offline_transfer_sha256=kit["sha256"],transfer_source=kit["source_commit"])


def collect(a):
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"raw.zip","x") as z:
        for label,folder,status in (("ports",a.ports,"passed"),("firmware-probe",a.probe,"passed"),("rtl",a.build,"passed")):
            receipt(z,label,folder,status=status)
        for label,folder,status in (("preflight",a.preflight,"offline_preflight_passed"),("reset",a.reset,"passed")):
            row=read(folder/"summary.json");check(row["status"]==status,"Incomplete "+label)
            row={k:v for k,v in row.items() if k not in ("command","stages","options")}
            row["original_summary_sha256"]=sha(folder/"summary.json")
            add(z,label+"/summary.json",json.dumps(row,sort_keys=True).encode())
        kit=read(a.transfer/"receipt.json")
        check(kit["status"]=="verified" and sha(a.transfer/kit["archive"])==kit["sha256"],"Changed transfer file")
        add(z,"kit/summary.json",json.dumps(kit,sort_keys=True).encode())
        add(z,"preflight/pin-plan.json",(a.preflight/"pins/pin-plan.json").read_bytes())
        add(z,"reset/events.log","\n".join(l for l in (a.reset/"simulation.log").read_text().splitlines()
                                           if l.startswith("BOARD_")).encode())
        for f in sorted(a.probe.glob("*.log")):
            if f.name!="compile.log":add(z,"firmware-probe/"+f.name,f.read_bytes())
    with ZipFile(out/"raw.zip") as z:result=inspect(z)
    save(out/"summary.json",dict(status="passed",scope="pre-board structural and native-boundary RTL verification",
                                result=result,raw_sha256=sha(out/"raw.zip"),physical_station_acceptance="pending"))
    print(result)


def verify(out):
    summary=read(out/"summary.json");check(sha(out/"raw.zip")==summary["raw_sha256"],"Changed board evidence")
    with ZipFile(out/"raw.zip") as z:check(inspect(z)==summary["result"],"Changed preflight result")
    return summary["result"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    c=sub.add_parser("collect");v=sub.add_parser("verify")
    for n in ("ports","preflight","probe","reset","build","transfer","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True)
    a=p.parse_args()
    if a.action=="collect":collect(a)
    else:print(verify(a.evidence))
