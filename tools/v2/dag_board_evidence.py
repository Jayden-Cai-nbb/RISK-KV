"""Validate the offline four-slot board payload, real firmware recovery and actual site entry points."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile
from common import ROOT,read,save,sha
from dag_board_kit import ABI,EVIDENCE,reference,verify as verify_kit
from rtl_report import add,receipt
from w1_rtl import check


def inspect(z):
    def item(group):return json.loads(z.read(group+"/summary.json"))
    def words(group,kind):return [list(map(int,l.split()[1:])) for l in z.read(group+"/events.log").decode().splitlines() if l.startswith(kind+" ")]
    dep,oracle,events,rom,gold,_,geo=reference()
    kit=json.loads(z.read("kit.json"));overlay=json.loads(z.read("delta.json"));setup=item("preflight")
    board=item("rtl");reset=item("reset");retry=item("retry");ports=item("ports");plan=item("matrix");ev=item("mailbox")
    refzip=ZipFile(EVIDENCE/"raw.zip")
    with refzip:
        first=next(o for o in json.loads(refzip.read("prefix/summary.json"))["observed"] if o["slot"]==1 and o["position"]==0)
        old_trial=json.loads(refzip.read("retry/summary.json"))
    retry_input=item("retry-input");small=json.loads(z.read("retry-expected.json"))
    check(kit["abi"]==ABI and hashlib.sha256(z.read("kit.json")).hexdigest()==setup["kit_sha256"]==plan["kit_sha256"] and
          kit["native_image_sha256"]==overlay["native_image_sha256"]==dep["inputs"]["dram_0.bin"] and
          kit["delta_sha256"]==hashlib.sha256(z.read("delta.json")).hexdigest() and kit["files"]["firmware.hex"]==hashlib.sha256(rom).hexdigest() and
          geo[1]==kit["ddr_image_bytes"]==setup["payload"]["ddr_bytes"],"Different site build input")
    check(ports["top"]=="rkv_m1_board_top" and len(ports["interfaces"])==9 and
          sum(x["port_count"] for x in ports["interfaces"].values())==484 and setup["bound_platform_sha256"]==ports["bound_platform_sha256"] and
          setup["personality"]=="dag4" and not setup["hardware_actions"] and setup["payload"]["contexts"]==4,"Wrong four-slot platform")
    for name in ("rtl/v2/rkv_dag_guard.sv","rtl/v2/rkv_dag_events.sv","platform/v2/rkv_v2_dag_board_service.sv","rtl/v2/rkv_batch_port.sv"):
        check(ports["sources"][name]==setup["rtl_sources"][name]==board["rtl_sources"][name],"Site and actual recovery RTL differ")
    check(ev["rtl_sources"]["rtl/v2/rkv_dag_events.sv"]==board["rtl_sources"]["rtl/v2/rkv_dag_events.sv"] and
          "DAG_EVENTS_PASS 128 2 7" in z.read("mailbox/events.log").decode().splitlines(),"Incorrect event RAM or mailbox")
    check([(c["case"],c["rows"]) for c in plan["cases"]]==[("numeric",1),("numeric",4),("retry",4),("perf",1),("perf",4)] and
          not plan["hardware_actions"],"Different same-bit matrix")
    check(reset["build_sha256"]==retry["build_sha256"]==board["original_summary_sha256"] and
          reset["deployed_hex_sha256"]==kit["files"]["firmware.hex"] and
          reset["native_image_sha256"]==retry["native_image_sha256"]==kit["native_image_sha256"] and
          [r[:3] for r in words("reset","BOARD4_ISSUE")]==[[1,9,2],[2,24,2],[3,9,2]] and
          reset["checked"]==[dict(identity=[3,1,2],slot_sha256=first["slot_sha256"])] and
          words("reset","BOARD4_RESET_PASS")==[reset["result"]] and reset["result"][:4]==[2,2,3,127],"Incomplete four-slot reboot")
    check(retry["deployed_hex_sha256"]==retry_input["inputs"]["firmware.hex"] and
          retry_input["original_summary_sha256"]==old_trial["input_sha256"] and
          hashlib.sha256(z.read("retry-expected.json")).hexdigest()==retry_input["inputs"]["expected.json"] and
          words("retry","BOARD4_RETRY_PASS")==[retry["result"]] and retry["result"][:2]==[4,2] and retry["result"][2]>0 and retry["result"][3]==127 and
          [(r["identity"],r["slot_sha256"]) for r in retry["checked"]]==[([2,1],small["zero"]),([3,2],small["four"]),([4,2],small["five"])] and
          small["token"]==1372,"Incorrect restored numerical generation")
    return dict(contexts=4,model_tasks=len(gold["model_inputs"]),outputs=len(gold["observations"]),tools=len(oracle["events"]),
        firmware_hex_sha256=kit["files"]["firmware.hex"],native_image_sha256=kit["native_image_sha256"],image_bytes=geo[1],
        delta_sha256=kit["delta_sha256"],patch_bytes=overlay["patch_bytes"],programs=setup["payload"]["programs"],vendor_ports=484,
        rearmed_epoch=reset["result"][0],rearmed_generation=reset["result"][1],held_cycles=127,retry_token=small["token"],
        reset_retired_writes=reset["result"][-1],retry_outstanding_writes=retry["result"][2])


def collect(a):
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);verify_kit(a.kit)
    with ZipFile(out/"raw.zip","x") as z:
        for label,path,status in (("preflight",a.preflight,"offline_preflight_passed"),("ports",a.ports,"passed"),
            ("rtl",a.build,"passed"),("mailbox",a.events,"passed"),("reset",a.reset,"passed"),("retry",a.retry,"passed"),
            ("matrix",a.matrix,"planned"),("retry-input",a.retry_input,"passed")):receipt(z,label,path,status)
        for name,path in (("kit.json",a.kit/"manifest.json"),("delta.json",a.delta/"manifest.json"),("retry-expected.json",a.retry_input/"expected.json"),
                          ("mailbox/events.log",a.events/"events.log")):add(z,name,path.read_bytes())
        for name,path in (("reset",a.reset),("retry",a.retry)):
            check(sha(path/"simulation.log")==read(path/"summary.json")["log_sha256"],"Different native transcript")
            add(z,name+"/events.log",("\n".join(l for l in (path/"simulation.log").read_text().splitlines() if l.startswith("BOARD4_"))+"\n").encode())
    with ZipFile(out/"raw.zip") as z:result=inspect(z)
    save(out/"summary.json",dict(status="passed",scope="four-slot production board preflight, whole-chain-owned warm reset and live retry",
         raw_sha256=sha(out/"raw.zip"),result=result,offsite_physical_signoff="pending"))
    return result


def verify(out):
    r=read(out/"summary.json");check(sha(out/"raw.zip")==r["raw_sha256"],"Changed DAG board evidence")
    with ZipFile(out/"raw.zip") as z:result=inspect(z)
    check(result==r["result"],"Changed recovery or payload report");return result


def inspect_elaboration(z):
    bad,good=[json.loads(z.read(k+"/summary.json")) for k in ("first","fixed")]
    dep,_,_,rom,_,_,_=reference()
    check(bad["phase"]==good["phase"]=="elaborate" and
          bad["firmware_sha256"]==good["firmware_sha256"]==dep["deployed_hex_sha256"]==hashlib.sha256(rom).hexdigest(),
          "Different four-slot firmware")
    check(bad["vivado_version"]==good["vivado_version"] and good["vivado_version"].startswith("Vivado v2019.1") and
          {k:v for k,v in bad["sources"].items() if k.endswith((".sv",".v",".tcl"))}==
          {k:v for k,v in good["sources"].items() if k.endswith((".sv",".v",".tcl"))},"Different hardware or elaborator")
    for name,n,suffix in (("otpu_tech_ram.sv",5,"tech/generic"),("otpu_tmem.sv",1,"mem")):
        key="vendor/openTPU/rtl/"+suffix+"/"+name
        original=(ROOT/key).read_bytes();staged=z.read("fixed/"+name)
        check(hashlib.sha256(original).hexdigest()==good["sources"][key] and original.count(b"parameter string STYLE")==n and
              original.replace(b"parameter string STYLE",b"parameter STYLE")==staged and
              hashlib.sha256(staged).hexdigest()==good["frontend_sha256"][name],"The 2019.1 export changed RAM semantics")
    for group,case in (("first",bad),("fixed",good)):
        check(hashlib.sha256(z.read(group+"/vivado.log")).hexdigest()==case["log_sha256"],"Elaboration log changed")
    first=z.read("first/vivado.log").decode(errors="replace");log=z.read("fixed/vivado.log").decode(errors="replace")
    check("ERROR: [Synth 8-27] string type not supported" in first and "otpu_tmem.sv:1099" in first and
          "RKV_DAG_SERVICE_COMPLETED elaborate" in log.splitlines() and "0 Critical Warnings and 0 Errors encountered." in log,
          "Missing cancelled elaboration or successful full-service hierarchy")
    hierarchy=dict(line.split(" ",1) for line in z.read("fixed/hierarchy.txt").decode().splitlines())
    check(hierarchy.get("otpu_mxu")=="guard/service/engine/npu/compute/u_mxu" and hierarchy.get("picorv32")=="processor/cpu" and
          set(hierarchy)=={"picorv32","rkv_dag_guard","rkv_dag_events","rkv_batch_port","otpu_slice","otpu_mxu","otpu_native_dram","rkv_workflow_pmu"},
          "Incomplete production hierarchy")
    messages=re.search(r"(\d+) Infos, (\d+) Warnings, 0 Critical Warnings and 0 Errors encountered",log)
    check(messages is not None,"Missing Vivado diagnostic counts")
    return dict(tool=good["vivado_version"],firmware_sha256=good["firmware_sha256"],hierarchy=hierarchy,
                warnings=int(messages[2]),critical_warnings=0,errors=0,core_period_ns=20,fast_period_ns=10)


def elaboration(a):
    with ZipFile(a.output/"elaboration-raw.zip","x") as z:
        for name,path,status in (("first",a.first,"failed"),("fixed",a.fixed,"elaborated")):
            receipt(z,name,path,status)
            add(z,name+"/vivado.log",(path/"vivado.log").read_bytes())
        for f in ("hierarchy.txt","service.xdc","otpu_tech_ram.sv","otpu_tmem.sv"):add(z,"fixed/"+f,(a.fixed/f).read_bytes())
    with ZipFile(a.output/"elaboration-raw.zip") as z:result=inspect_elaboration(z)
    save(a.output/"elaboration.json",dict(status="elaborated",scope="production RTL at the board's native boundary",
         raw_sha256=sha(a.output/"elaboration-raw.zip"),result=result))
    return result


def verify_elaboration(out):
    r=read(out/"elaboration.json");check(sha(out/"elaboration-raw.zip")==r["raw_sha256"],"Changed service elaboration evidence")
    with ZipFile(out/"elaboration-raw.zip") as z:result=inspect_elaboration(z)
    check(r["result"]==result,"Changed service elaboration");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True);c=s.add_parser("collect")
    for k in ("kit","delta","build","ports","preflight","reset","retry","retry-input","events","matrix","output"):c.add_argument("--"+k,type=Path,required=True)
    e=s.add_parser("elaboration")
    for k in ("output","first","fixed"):e.add_argument("--"+k,type=Path,required=True)
    for k in ("verify","verify-elaboration"):s.add_parser(k).add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    print({"collect":lambda:collect(a),"verify":lambda:verify(a.output),"elaboration":lambda:elaboration(a),
           "verify-elaboration":lambda:verify_elaboration(a.output)}[a.action]())
