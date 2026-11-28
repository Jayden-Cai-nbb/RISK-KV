"""Recompute occupied KV bytes from the real requests and check the archived paged ISA runs."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from common import ROOT, read, save, sha
from rtl_report import receipt
from w1_rtl import check

REFERENCE=ROOT/"evidence/v2/four-worker-batch/raw.zip"
CASES=("private16","share4","share16","share64","share256")


def measured(z):
    with ZipFile(REFERENCE) as old:
        requests=json.loads(old.read("isa/requests.json"))
        isa=json.loads(old.read("isa/summary.json"))
    golden=isa["arms"]["reference"]["observations"]
    geometry=28*8*(2*128+8);counts=[]
    for name in CASES:
        r=json.loads(z.read(name+"/summary.json"));p=r["page_tokens"]
        check(r["status"]=="passed" and r["checkpoint_sha256"]==isa["checkpoint_sha256"] and
              r["observations"]==golden and r["delayed_writes_retired_after_cancel"]==1 and
              r["stale_or_premature_requests_rejected"]==6 and name==("share" if r["sharing"] else "private")+str(p),
              "Unqualified numerical, mapping or retirement evidence")
        roots=[w["tokens"][:-1] for w in requests];prefix=[]
        for s,ids in enumerate(roots):
            hits=[next((i for i,(x,y) in enumerate(zip(ids,src)) if x!=y),min(len(ids),len(src))) for src in roots[:s]]
            prefix.append(max(hits,default=0) if r["sharing"] else 0)
        length=[next(o["position"] for o in reversed(golden) if o["slot"]==s) for s in range(4)]
        refs=sum((n+p-1)//p for n in length)
        physical=refs-sum(n//p for n in prefix)
        cow=geometry*sum(n%p for n in prefix)
        access=r["access"]
        check(prefix==[a["tokens"] for a in r["shared_prefixes"]] and physical==r["occupied_pages"] and
              r["logical_page_references"]==refs and geometry*p*physical==r["physical_kv_bytes"] and
              geometry*p*refs==r["mapped_logical_bytes"] and r["seed"].get("cow_copy_bytes",0)==cow and
              access["write_bytes"]==geometry*len(golden) and 0<=access.get("shared_read_bytes",0)<=access["read_bytes"],
              "Page capacity, copy volume or byte counters differ from the native geometry")
        unique_tokens=sum(length)-sum(prefix)
        counts.append(dict(case=name,page_tokens=p,live_pages=physical,physical_bytes=r["physical_kv_bytes"],
            allocated_minus_unique_payload_bytes=r["physical_kv_bytes"]-geometry*unique_tokens,cow_bytes=cow,
            kv_read_bytes=access["read_bytes"],shared_read_bytes=access.get("shared_read_bytes",0),
            kv_write_bytes=access["write_bytes"],distinct_pages_per_access_sum=access["page_spans_read"]))
    check(len({row["kv_read_bytes"] for row in counts})==1,"Different valid KV workload")
    return counts


def verify(out):
    r=read(out/"summary.json")
    check(sha(out/"raw.zip")==r["raw_sha256"] and sha(REFERENCE)==r["reference_sha256"],"Changed page archive")
    with ZipFile(out/"raw.zip") as z:check(measured(z)==r["cases"],"Changed page results")
    return r["cases"]


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest="action",required=True)
    c=sub.add_parser("collect");v=sub.add_parser("verify")
    for name in (*CASES,"output"):c.add_argument("--"+name,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=parser.parse_args()
    if a.action=="collect":
        out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
        with ZipFile(out/"raw.zip","x") as z:
            for name in CASES:receipt(z,name,getattr(a,name))
        with ZipFile(out/"raw.zip") as z:rows=measured(z)
        save(out/"summary.json",dict(status="passed",scope="ISA page allocation and attention reads from four real W1/W2 Workers",
                                     reference_sha256=sha(REFERENCE),raw_sha256=sha(out/"raw.zip"),cases=rows))
    else:print(verify(a.evidence))
