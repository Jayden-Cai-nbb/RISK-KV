"""Verify fixed W1 projection numerics and recompute native queue comparisons from raw RTL events."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from common import ROOT,read,save,sha
from qkv_study import CASES,FIELDS,VARIANTS
from rtl_report import add,numeric_log,receipt,write_csv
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


def scale_result(z,out):
    prior=read(out/"summary.json")
    check(prior["archive_sha256"]==sha(out/"raw.zip"),"Changed historical QKV control")
    with ZipFile(out/"raw.zip") as original:old_rows,_=analyze(original)
    baseline={(r["memory"],r["variant"]):r for r in old_rows}
    b=json.loads(z.read("build/summary.json"));f=json.loads(z.read("input/summary.json"))
    for member,key in (("slice.sv","generated/otpu_slice.sv"),("queue.sv","rtl/v2/rkv_scale_queue.sv"),("observer.sv","tb/v2/tb_qkv_path.sv")):
        check(hashlib.sha256(z.read(member)).hexdigest()==b["rtl_sources"][key],"Different scale queue implementation")
    fields=("scale_capacity","max_scale_queued","scale_enqueues","scale_dequeues","issuer_a_only_blocked","issuer_a_b_blocked","scale_bus_backpressure")
    points={}
    for slots in (1,4):
        arm=str(slots);r=json.loads(z.read(arm+"/summary.json"))
        check(r["scale_slots"]==slots and b["scale_queue"] and r["input_sha256"]==f["original_summary_sha256"] and
              r["build_sha256"]==b["original_summary_sha256"] and r["seed"]==7440 and r["cases"]==2,"Unmatched scale experiment")
        points[arm]={}
        for row in r["results"]:
            mem=row["memory"];ref=baseline[mem,"d16"]
            lines=[l.split() for l in z.read(f"{arm}/{mem}.log").decode().splitlines()]
            observed,=[dict(zip(FIELDS,map(int,l[1:]),strict=True)) for l in lines if l[0]=="QKV_RESULT"]
            port,=[dict(zip(fields,map(int,l[1:]),strict=True)) for l in lines if l[0]=="QKV_SCALE"]
            check(all(row[k]==v for k,v in {**observed,**port}.items()) and row["variant"]=="d16" and
                  all(row[k]==ref[k] for k in ("qa","qb","apf","reorder","fork","stall0","stall1","latency","extra_latency1","numeric_sha256")) and
                  row["numeric_sha256"]==f["input_hashes"]["gold.f32le"]==hashlib.sha256(z.read("gold.f32le")).hexdigest(),
                  "Wrong scale issue, native memory conditions or numerical payload")
            check(row["advances"]==f["mxu_advances"] and row["scale_enqueues"]==row["scale_dequeues"]>0 and
                  (slots!=1 or all(row[k]==ref[k] for k in FIELDS)),"One-entry queue differs from the frozen port or lost a request")
            points[arm][mem]=dict(cycles=row["cycles"],scale_return_stall=row["scale_wait"],weight_stall=row["chunk_wait"],
                                  reads=row["read_beats"],writes=row["write_beats"],**port)
        check(set(points[arm])=={"nominal","asymmetric"},"Wrong scale queue memory sweep")
    return dict(cases=points,issued_int8_macs=f["int8_macs"],baseline_summary_sha256=sha(out/"summary.json"),
                cycles_saved={k:points["1"][k]["cycles"]-points["4"][k]["cycles"] for k in points["1"]})


def scale(a):
    out=a.evidence
    with ZipFile(out/"scale-raw.zip","x") as z:
        receipt(z,"input",a.input);receipt(z,"build",a.build)
        for member,path in (("slice.sv",a.build/"generated/otpu_slice.sv"),("queue.sv",ROOT/"rtl/v2/rkv_scale_queue.sv"),
                            ("observer.sv",ROOT/"tb/v2/tb_qkv_path.sv"),("gold.f32le",a.input/"gold.f32le")):
            add(z,member,path.read_bytes())
        for slots,folder in ((1,a.one),(4,a.four)):
            r=receipt(z,str(slots),folder)
            for row in r["results"]:
                mem=row["memory"];trial=folder/(mem+"-d16")
                check(sha(trial/"result.f32le")==row["numeric_sha256"],"Changed projection output")
                numeric_log(z,f"{slots}/{mem}.log",trial/"simulation.log",("QKV_",))
    with ZipFile(out/"scale-raw.zip") as z:result=scale_result(z,out)
    save(out/"scale.json",dict(status="passed",raw_sha256=sha(out/"scale-raw.zip"),result=result))
    return result


def verify_scale(out):
    r=read(out/"scale.json");check(r["raw_sha256"]==sha(out/"scale-raw.zip"),"Changed separate-scale-queue evidence")
    with ZipFile(out/"scale-raw.zip") as z:result=scale_result(z,out)
    check(result==r["result"],"Changed scale queue attribution");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("input","original","study","build","original-build","protocol","output"):c.add_argument("--"+n,type=Path,required=True)
    extra=s.add_parser("scale");vr=s.add_parser("verify-scale")
    for k in ("input","build","one","four"):extra.add_argument("--"+k,type=Path,required=True)
    for sub in (v,extra,vr):sub.add_argument("--evidence",type=Path,required=True)
    a=p.parse_args()
    if a.action=="collect":collect(a)
    elif a.action=="verify":print(verify(a.evidence))
    else:print((scale(a) if a.action=="scale" else verify_scale(a.evidence))["cycles_saved"])
