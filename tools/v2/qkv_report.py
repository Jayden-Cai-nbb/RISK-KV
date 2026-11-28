"""Verify fixed W1 projection numerics and recompute native queue comparisons from raw RTL events."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from common import read, save, sha
from qkv_study import CASES,FIELDS,VARIANTS
from rtl_report import add,receipt,write_csv
from w1_rtl import check


def analyze(z):
    fixture=json.loads(z.read("fixture/summary.json"));orig=json.loads(z.read("original/summary.json"))
    study=json.loads(z.read("study/summary.json"));rows=study["results"]
    gold=hashlib.sha256(z.read("fixture/gold.f32le")).hexdigest()
    check(len(rows)==len(CASES)*len(VARIANTS)==52 and gold==fixture["input_hashes"]["gold.f32le"] and
          fixture["mxu_advances"]==32768 and fixture["int8_macs"]==16777216,"Changed workload")
    seen=set();out={}
    for row in rows:
        k=(row["memory"],row["variant"]);seen.add(k)
        check(tuple(row[x] for x in ("latency","stall0","stall1","extra_latency1"))==CASES[k[0]] and
              tuple(row[x] for x in ("qa","qb","apf","credit","fork","reorder"))==VARIANTS[k[1]],"Different treatment")
        raw=z.read("/".join(k)+".log").decode().splitlines()
        record,=[l.split()[1:] for l in raw if l.startswith("QKV_RESULT ")]
        hist=[list(map(int,l.split()[2:])) for l in raw if l.startswith("QKV_OCC ")]
        check(tuple(map(int,record))==tuple(row[x] for x in FIELDS) and len(hist)==2 and
              all(len(h)==65 and sum(h)==row["run"] for h in hist) and row["numeric_sha256"]==gold and
              row["advances"]==32768 and 0<=row["peer_no_command"]<=row["one_full"]<=row["b_denied"],
              "Counter or numeric mismatch")
    check(len(seen)==52 and orig["results"]==[next(r for r in rows if r["memory"]=="nominal" and r["variant"]=="d16")],
          "Untouched QD16 differs from the staged control")
    check(z.read("original/events.log")==z.read("nominal/d16.log"),"Original per-channel occupancy changed")
    check(z.read("fork/events.log").decode().split()==["B_FORK_PASS","2048","1502","1503","3531"],"Bad fork ordering")
    for mode in CASES:
        group=[r for r in rows if r["memory"]==mode];base=next(r for r in group if r["variant"]=="d16")
        cycles=min(r["cycles"] for r in group)
        out[mode]=dict(baseline=base["cycles"],min_cycles=cycles,best=[r["variant"] for r in group if r["cycles"]==cycles],
                       baseline_one_full=base["one_full"],baseline_peer_no_native_command=base["peer_no_command"])
    return rows,out


def verify(directory):
    r=read(directory/"summary.json")
    check(r["archive_sha256"]==sha(directory/"raw.zip") and sha(directory/"cases.csv")==r["csv_sha256"],"Changed QKV archive")
    with ZipFile(directory/"raw.zip") as z:rows,data=analyze(z)
    with (directory/"cases.csv").open(newline="") as f:table=list(csv.DictReader(f))
    check(data==r["comparisons"] and table==[{k:str(v) for k,v in row.items()} for row in rows],"Changed QKV summary or table")
    return data


def collect(a):
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    def events(p):
        return ("\n".join(s for s in p.read_text().splitlines() if s.startswith(("QKV_RESULT ","QKV_OCC ")))+"\n").encode()
    with ZipFile(out/"raw.zip","x") as z:
        f=receipt(z,"fixture",a.input);orig=receipt(z,"original",a.original);st=receipt(z,"study",a.study)
        b=receipt(z,"build",a.build);ob=receipt(z,"original-build",a.original_build)
        check(ob["frozen"] and not b.get("frozen",False) and st["input_sha256"]==orig["input_sha256"]==sha(a.input/"summary.json")
              and st["build_sha256"]==sha(a.build/"summary.json") and orig["build_sha256"]==sha(a.original_build/"summary.json"),
              "Wrong source or timing setup")
        add(z,"fixture/gold.f32le",(a.input/"gold.f32le").read_bytes())
        for row in st["results"]:
            mode,name=row["memory"],row["variant"];at=a.study/(mode+"-"+name)
            check(sha(at/"result.f32le")==row["numeric_sha256"],"Changed projection")
            add(z,f"{mode}/{name}.log",events(at/"simulation.log"))
        add(z,"original/events.log",events(a.original/"nominal-d16/simulation.log"))
        verdict,=[l for l in (a.protocol/"simulation.log").read_text().splitlines() if l.startswith("B_FORK_PASS")]
        add(z,"fork/events.log",verdict.encode())
    with ZipFile(out/"raw.zip") as z:rows,data=analyze(z)
    write_csv(out/"cases.csv",rows)
    save(out/"summary.json",dict(status="passed",scope="W1 first four-token Q/K/V; native RTL diagnostic, one seed",
         comparisons=data,archive_sha256=sha(out/"raw.zip"),csv_sha256=sha(out/"cases.csv")));print(data)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("input","original","study","build","original-build","protocol","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":collect(a)
    else:print(verify(a.evidence))
