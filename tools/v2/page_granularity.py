"""Compare actual page-size RTL runs and compose a field-separated, uncached KV capacity/traffic estimate."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile
from common import read,save,sha
from rtl_report import add,receipt
from w1_rtl import check


def analyze(z):
    result={};parts={}
    for p in (16,256):
        label=str(p);r=json.loads(z.read(label+"/summary.json"));f=json.loads(z.read(label+"/fixture.json"))
        check(f["page_tokens"]==p and f["inputs"]["traffic.txt"]==r["trace_sha256"],"Different trace or frame size")
        jobs={job["label"]:job for job in r["jobs"]};check(len(jobs)==14,"Missing valid-length comparison")
        for name,job in jobs.items():
            log=z.read(f"{p}/{name}.log").decode().splitlines()
            raw,=[list(map(int,l.split()[1:])) for l in log if l.startswith("PAGE_TOTAL")]
            fields=[list(map(int,l.split()[1:])) for l in log if l.startswith("PAGE_FIELD")]
            check(fields==job["fields"] and raw[:4]==[2176,job["cycles"],job["physical_reads"],job["cache_hits"]]
                  and 64*sum(v[2] for v in fields)==job["physical_bytes"],"Unpaired physical transactions")
        maps=z.read(label+"/maps.txt").decode().splitlines();frames={int(l.split()[2]) for l in maps[2:]}
        slots=len(maps)-2;capacity=len(frames)*224*p*264
        baseline=jobs["native-linear-uncached-valid"];measured=jobs["native-mapped-shared-uncached"]
        parts[p]=dict(identity=(r["trace_sha256"],f["checkpoint_sha256"]),frames=frames,fields=measured["fields"])
        result[label]=dict(live_frames=len(frames),logical_mappings=slots,allocated_bytes=capacity,physical_read_bytes=measured["physical_bytes"],
                     cycles=measured["cycles"],contiguous_valid_bytes=baseline["physical_bytes"],contiguous_valid_cycles=baseline["cycles"],
                     vt_read_bytes=64*measured["fields"][2][2])
    check(parts[16]["identity"]==parts[256]["identity"] and result["16"]["contiguous_valid_bytes"]==result["256"]["contiguous_valid_bytes"],
          "The granularity experiment changed logical inputs or valid lengths")
    # All retained field starts align to physical 64 B sectors at these sizes.
    # Cache and timing are deliberately excluded from this composition.
    dense_bytes=len(parts[16]["frames"])*224*16*(128+8)
    vt_bytes=len(parts[256]["frames"])*224*256*128
    total=64*(sum(parts[16]["fields"][i][2] for i in (0,1,3))+parts[256]["fields"][2][2])
    result["mixed_estimate"]=dict(dense_tokens=16,vt_tokens=256,allocated_bytes=dense_bytes+vt_bytes,
                                  dense_bytes=dense_bytes,vt_bytes=vt_bytes,uncached_physical_read_bytes=total)
    return result


def verify(path):
    r=read(path/"granularity.json");check(sha(path/"granularity-raw.zip")==r["raw_sha256"],"Changed granularity evidence")
    with ZipFile(path/"granularity-raw.zip") as z:check(analyze(z)==r["results"],"Wrong mixed estimate")
    return r["results"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("small","large","small-map","large-map","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve()
        with ZipFile(out/"granularity-raw.zip","x") as z:
            for p,job,fixture in ((16,a.small,a.small_map),(256,a.large,a.large_map)):
                r=receipt(z,str(p),job);m=read(fixture/"summary.json")
                check(r["fixtures"]["shared"]==sha(fixture/"summary.json") and sha(fixture/"maps.txt")==m["inputs"]["maps.txt"],
                      "Changed physical map")
                add(z,f"{p}/fixture.json",json.dumps({k:m[k] for k in ("inputs","checkpoint_sha256","page_tokens")}).encode())
                add(z,f"{p}/maps.txt",(fixture/"maps.txt").read_bytes())
                for item in r["jobs"]:
                    name=item["label"];lines=(job/(name+".log")).read_text().splitlines()
                    add(z,f"{p}/{name}.log","\n".join(l for l in lines if l.startswith("PAGE_")).encode())
        with ZipFile(out/"granularity-raw.zip") as z:results=analyze(z)
        save(out/"granularity.json",dict(status="passed",results=results,raw_sha256=sha(out/"granularity-raw.zip"),
             scope="uniform sizes measured in RTL; separate K/KS/VS and VT granularity composed for uncached traffic"));print(results)
    else:print(verify(a.evidence))
