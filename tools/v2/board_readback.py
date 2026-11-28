"""Run the station's actual numerical checker on real full-W1 native DDR snapshots."""
import argparse
import hashlib
import inspect
import json
from pathlib import Path
from zipfile import ZipFile
from board_accept import check_point,checkpoints
from board_kit import verify
from common import ROOT,read,save,sha
from w1_report import log_events
from w1_rtl import check


class SnapshotMemory:
    def __init__(self,directory,geometry,cmd):
        tag=cmd["tag"];self.files={};self.bytes=0
        for s,spans in enumerate(geometry["slots"]):
            file=directory/f"kv-{tag}-{s}.bin";offset=0
            for at,n in spans:
                self.files[(at,n)]=(file,offset);offset+=n
            check(file.stat().st_size==offset,"Truncated native slot")
        if cmd.get("emit"):self.files[cmd["logits_addr"],151936*4]=(directory/f"logits-{tag}.bin",0)

    def memory_read(self,at,n):
        check((at,n) in self.files,"Station requested a different physical span")
        file,offset=self.files[at,n]
        with file.open("rb") as stream:stream.seek(offset);data=stream.read(n)
        check(len(data)==n,"Short native readback");self.bytes+=n;return data


def run(kit,normal,cancel):
    verify(kit);spec=read(kit/"expected.json");manifest=read(kit/"manifest.json")
    result={}
    for label,folder in (("normal",normal),("cancel",cancel)):
        facts=read(folder/"summary.json");log=folder/"simulation.log"
        check(facts["status"]=="passed" and facts["mode"]=="restore" and facts["inject_cancel"]==(label=="cancel") and
              facts["native_image_sha256"]==manifest["native_image_sha256"] and sha(log)==facts["log_sha256"],"Wrong native run")
        cmds=checkpoints(spec,label=="cancel");raw=log_events(log)
        available={row[0]:row for event,row in raw if event=="W1_CQ"}
        snapshots={row[0] for event,row in raw if event=="W1_CHECK"}
        check(set(cmds)==snapshots,"Driver and native device disagree on inspection points")
        points=[];total=0
        for tag,c in cmds.items():
            q=available[tag];op={"compute":1,"restore":2,"scrub":3}[c["op"]]
            meta=op|(q[3]<<2)|(q[1]<<4)|(q[4]<<5)|(1<<6);check(q[2]==c["gen"],"Wrong generation")
            memory=SnapshotMemory(folder/"runtime",spec["geometry"],c)
            points.append(check_point(memory,spec,c,meta,q[5]));total+=memory.bytes
        result[label]=dict(checkpoints=points,readback_bytes=total,source_summary_sha256=sha(folder/"summary.json"),
                           recording_firmware_sha256=facts["deployed_hex_sha256"],native_log_sha256=sha(log))
    return dict(status="passed",scope="station readback code against full RTL physical byte snapshots",
                kit_sha256=sha(kit/"manifest.json"),checker_sha256=sha(Path(__file__).with_name("board_accept.py")),
                checker_function_sha256=hashlib.sha256(inspect.getsource(check_point).encode()).hexdigest(),runs=result)


def verify_archived(file):
    r=read(file);total=0
    check(r["checker_function_sha256"]==hashlib.sha256(inspect.getsource(check_point).encode()).hexdigest(),
          "Published snapshots were evaluated by a different station numerical checker")
    expected=read(ROOT/"evidence/v2/vu440-preflight/summary.json")["result"]
    for label,archive,member in (("normal","w1-prefill","qd16"),("cancel","w1-runtime","cancel")):
        data=r["runs"][label]
        with ZipFile(ROOT/"evidence/v2"/archive/"raw.zip") as z:job=json.loads(z.read(f"runs/{member}/summary.json"))
        check(job["original_summary_sha256"]==data["source_summary_sha256"] and job["log_sha256"]==data["native_log_sha256"]
              and job["native_image_sha256"]==expected["native_image_sha256"],"Wrong original device recording")
        points=[c for c in job["commands"] if "slot_sha256" in c];emits=0
        for c,seen in zip(points,data["checkpoints"],strict=True):
            check((c["tag"],c["slot"],c["gen"],c["status"],c["slot_sha256"])==
                  (seen["tag"],seen["slot"],seen["generation"],seen["status"],seen["slot_sha256"]),"Different slot or receipt")
            if "token" in c:
                emits+=1;check((c["logits_sha256"],c["token"])==(seen["logits_sha256"],seen["token"]),"Changed logits")
        check(emits==6 and data["readback_bytes"]==len(points)*2*30277632+emits*151936*4,"Changed physical read volume")
        total+=len(points)
    return dict(status="passed",checkpoints=total,readback_bytes=sum(v["readback_bytes"] for v in r["runs"].values()))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("kit","normal","cancel","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--file",type=Path,required=True);a=p.parse_args()
    if a.action=="verify":print(verify_archived(a.file))
    else:
        out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
        r=run(a.kit,a.normal,a.cancel);save(out/"summary.json",r);print(verify_archived(out/"summary.json"))
