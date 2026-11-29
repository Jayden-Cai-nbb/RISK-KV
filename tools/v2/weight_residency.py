"""Replay the executed W1 matrix address stream at SRAM tile granularity, with a cold cache."""
import argparse
from bisect import bisect_right
from collections import OrderedDict,defaultdict
import csv
import hashlib
from pathlib import Path
from zipfile import ZipFile
from common import ROOT,read,save,sha
from w1_operators import regions
from w1_rtl import check
from w1_tile_report import matrix_issues,NATIVE


def matrix_stream(body,ranges,starts,stride):
    inside=[];outside=[]
    for w,repeat,n,k,m in matrix_issues(body):
        region=ranges[bisect_right(starts,w[1])-1];lo,end,name,slot=region
        if slot is not None:continue
        size=k*128;step=w[5]
        check(lo<=w[1] and w[1]+(n-1)*step+size<=end and (repeat==1)==(name=="lm_head"),"Unqualified matrix operand")
        spans=inside if repeat==28 else outside
        if step==size:spans.append((w[1],n*size,lo,end))
        else:spans.extend((w[1]+i*step,size,lo,end) for i in range(n))
    for l in range(28):
        for at,n,lo,end in inside:yield at+l*stride,n,lo+l*stride,end+l*stride
    yield from outside


def visits(rows,wide,old,tile):
    layout,stride=regions();starts=[r[0] for r in layout];cache={}
    for c in rows:
        h=c["program"]
        if not h:continue
        if h not in cache:
            f="wide/"+h+".bin";code=wide.read(f) if f in wide.namelist() else old.read("fixture/programs/"+h+".bin")
            check(hashlib.sha256(code).hexdigest()==h,"Unrecognized native program")
            spans=[]
            for at,length,lo,end in matrix_stream(code,layout,starts,stride):
                while length:
                    # Each SRAM tile is wholly inside a pinned immutable matrix extent.
                    first=lo+(at-lo)//tile*tile;cap=min(tile,end-first);n=min(length,first+cap-at)
                    spans.append((first,cap,n));at+=n;length-=n
            cache[h]=spans
        spans=cache[h]
        check(sum(n for _,_,n in spans)==128*int(c["mxu_matrix_chunks"]),"Program stream and measured RTL weight chunks differ")
        touched=defaultdict(int)
        for at,cap,n in spans:touched[at]+=n
        check(all(touched[at]==cap for at,cap,n in spans),"A weight tile was repeatedly or partially streamed within one command")
        yield int(c["tag"]),spans


def evaluate(stream,tile,cap):
    slots=cap//tile;pinned={};lru=OrderedDict();total=pin_saved=lru_saved=lru_cross=0;loads=0
    for tag,spans in stream:
        for at,size,n in spans:
            total+=n
            if at in pinned:pin_saved+=n
            elif len(pinned)<slots:
                pinned[at]=size;pin_saved+=n-size
            if not slots:continue
            if at in lru:
                origin=lru.pop(at);lru_saved+=n;lru_cross+=n if origin!=tag else 0
            else:
                if len(lru)==slots:lru.popitem(last=False)
                origin=tag;lru_saved+=n-size;loads+=size
            lru[at]=origin
    return dict(sram_bytes=cap,tile_bytes=tile,demand_bytes=total,pinned_saved_bytes=pin_saved,
                lru_saved_bytes=lru_saved,lru_cross_command_hit_bytes=lru_cross,lru_filled_bytes=loads)


def analyze():
    ref=ROOT/"evidence/v2/w1-prefill-wide";meta=read(ref/"summary.json")
    check(all(sha(ref/n)==h for n,h in meta["artifacts"].items()) and sha(NATIVE)==meta["original_programs_sha256"],"Changed measured W1")
    with (ref/"commands.csv").open(encoding="utf8",newline="") as f:rows=list(csv.DictReader(f))
    results={}
    with ZipFile(ref/"raw.zip") as wide,ZipFile(NATIVE) as old:
        for arm in ("tile4","tile8"):
            measured=meta["runs"][arm]
            arm_rows=[r for r in rows if r["run"]==arm]
            points=[]
            for tile in (128<<10,512<<10):
                streams=list(visits(arm_rows,wide,old,tile))
                for budget in (128<<10,512<<10,2<<20,8<<20):
                    if budget<tile:continue
                    x=evaluate(streams,tile,budget)
                    x["pinned_fraction_of_native_reads"]=x["pinned_saved_bytes"]/measured["native_read_bytes"]
                    check(x["demand_bytes"]==sum(s["mxu_matrix_operand_bytes"] for s in measured["stages"].values()),
                          "Wrong matrix traffic integral")
                    points.append(x)
            results[arm]=points
    return dict(scope="instruction-order, cold matrix-only SRAM DSE; every command checked against actual MXU payload",
                w1_sha256=sha(ref/"summary.json"),runs=results)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--output",type=Path);g.add_argument("--verify",type=Path);a=p.parse_args()
    result=analyze()
    if a.output:check(not a.output.exists(),"Keep prior DSE");save(a.output,result)
    else:check(result==read(a.verify),"Changed SRAM DSE")
    print({arm:rows[3] for arm,rows in result["runs"].items()})
