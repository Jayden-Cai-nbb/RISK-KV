"""Verify routed area and timing for the matched byte alignment change and final reader layouts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile
from common import ROOT,read,save,sha
from rtl_report import add,receipt
from w1_rtl import check

SOURCE="rtl/v2/rkv_paged_reader.sv"


def audit(z):
    rows={};settings=set()
    for key in ("initial","aligned","page","extent"):
        prefix=key+"/";r=json.loads(z.read(prefix+"summary.json"));m=r["metrics"]
        settings.add((m["part"],m["tool"],m["period_ns"],r["sources"]["platform/v2/core50.xdc"]))
        check(r["status"]=="routed" and all(hashlib.sha256(z.read(prefix+f)).hexdigest()==h for f,h in r["reports"].items()),
              "Changed placement and routing evidence")
        route=z.read(prefix+"route.rpt").decode()
        def nets(text):
            match=re.search(text+r"\.+\s*:\s*(\d+)\s*:",route);check(match is not None,"Missing routed-net count")
            return int(match[1])
        check(nets("routable nets")==nets("fully routed nets")>0 and nets("nets with routing errors")==0,"Incomplete physical route")
        source=z.read("sources/"+r["sources"][SOURCE]+".sv");check(hashlib.sha256(source).hexdigest()==r["sources"][SOURCE],"Unknown routed source")
        rows[key]=m
    check(len(settings)==1 and rows["initial"]["variant"]==rows["aligned"]["variant"]==rows["page"]["variant"]=="page16" and
          rows["extent"]["variant"]=="extent16","Different tool, constraints or design")
    for label in ("direct","extent"):
        before=json.loads(z.read(f"sim/{label}-before.json"));after=json.loads(z.read(f"sim/{label}-after.json"))
        check(before==after and len(before)==12,"Alignment optimization changed measured cycles or physical reads")
    return dict(runs=rows,alignment_luts_saved=rows["initial"]["luts"]-rows["aligned"]["luts"],
                alignment_registers_saved=rows["initial"]["registers"]-rows["aligned"]["registers"],
                alignment_setup_gain_ns=round(float(rows["aligned"]["reg_setup_ns"])-float(rows["initial"]["reg_setup_ns"]),3))


def verify(out):
    d=read(out/"area.json");check(sha(out/"area-raw.zip")==d["raw_sha256"],"Changed reader route archive")
    with ZipFile(out/"area-raw.zip") as z:check(audit(z)==d["result"],"Changed reader costs")
    return d["result"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("initial","aligned","page","extent","direct-before","direct-after","extent-before","extent-after","output"):
        c.add_argument("--"+n,type=Path,required=True)
    c.add_argument("--initial-revision",required=True);v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve();old=subprocess.check_output(["git","-C",str(ROOT),"show",a.initial_revision+":"+SOURCE])
        with ZipFile(out/"area-raw.zip","x") as z:
            emitted=set()
            for n in ("initial","aligned","page","extent"):
                folder=getattr(a,n);r=receipt(z,n,folder,status="routed")
                source=old if n=="initial" else (folder/"reader-source.sv").read_bytes() if n=="aligned" else (ROOT/SOURCE).read_bytes()
                h=hashlib.sha256(source).hexdigest();check(h==r["sources"][SOURCE],"RTL snapshot changed before collection")
                if h not in emitted:add(z,"sources/"+h+".sv",source);emitted.add(h)
                for f in (*r["reports"],"metrics.tsv"):add(z,n+"/"+f,(folder/f).read_bytes())
            for k in ("direct","extent"):
                for t in ("before","after"):
                    folder=getattr(a,k+"_"+t);r=read(folder/"summary.json")
                    check(r["status"]=="passed","Missing equivalence run")
                    add(z,f"sim/{k}-{t}.json",json.dumps(r["jobs"],sort_keys=True).encode())
        with ZipFile(out/"area-raw.zip") as z:result=audit(z)
        save(out/"area.json",dict(status="passed",scope="standalone VU440 reader, 20 ns, zero external I/O delays",
             raw_sha256=sha(out/"area-raw.zip"),result=result));print(result)
    else:print(verify(a.evidence))
