"""Exercise the synthesizable paged KV reader on a bounded trace of real native attention sectors."""
import argparse
from pathlib import Path
import subprocess
from common import ROOT,manifest,read,save,sha
from n0_rtl import compile_sim
from w1_rtl import check

TOP="tb_paged_reader"
FILES=[ROOT/"rtl/v2/rkv_paged_reader.sv",ROOT/"tb/v2/tb_paged_reader.sv"]


def run(a,out,r):
    build=a.build.resolve();b=read(build/"summary.json");exe=build/"obj"/("V"+TOP)
    check(b["status"]=="passed" and b["rtl_sources"]=={p.relative_to(ROOT).as_posix():sha(p) for p in FILES}
          and sha(exe)==b["executable_sha256"],"Wrong page reader")
    jobs=[];previous=None
    for layout,folder in (("private",a.private.resolve()),("shared",a.shared.resolve())):
        fixture=read(folder/"summary.json")
        check(fixture["status"]=="passed" and fixture["share"]==(layout=="shared") and fixture["page_tokens"]==b["page_tokens"] and
              all(sha(folder/f)==h for f,h in fixture["inputs"].items()),"Changed real page layout")
        key=(fixture["checkpoint_sha256"],fixture["source_observations"],fixture["inputs"]["traffic.txt"])
        if previous is not None:check(previous==key,"Physical layouts differ in workload or numerical data")
        previous=key
        count,*rows=(folder/"traffic.txt").read_text().splitlines()
        groups=[[s for s in rows if int(s.split(" ",1)[0])==i] for i in range(4)]
        rr=[group[j] for j in range(max(map(len,groups))) for group in groups if j<len(group)]
        check(len(rr)==len(rows)==int(count) and all([s for s in rr if int(s.split(" ",1)[0])==i]==groups[i]
              for i in range(4)),"Changed intra-context request order")
        alternate=out/"round-robin.txt"
        if not alternate.exists():alternate.write_text("\n".join([count,*rr])+"\n",encoding="ascii",newline="\n")
        configs=[(0,0,0),(0,1,0),(1,0,0),(1,1,0)]
        if a.trim_linear:configs.append((0,0,1))
        for order,mapped,cache,trim in [(o,*cfg) for o in ("native","round-robin") for cfg in configs]:
            if layout=="shared" and not mapped:continue
            label=order+"-"+("mapped-"+layout if mapped else "linear")+("-cache8" if cache else "-uncached")+("-valid" if trim else "")
            traffic=alternate if order=="round-robin" else folder/"traffic.txt"
            with (out/(label+".log")).open("w") as log:
                subprocess.run([str(exe),"+dir="+str(folder),"+traffic="+str(traffic),f"+mapped={mapped}",f"+cache={cache}",f"+trim={trim}"],
                               stdout=log,stderr=subprocess.STDOUT,check=True,timeout=120)
            lines=(out/(label+".log")).read_text().splitlines()
            total,=[list(map(int,l.split()[1:])) for l in lines if l.startswith("PAGE_TOTAL ")]
            retired,=[list(map(int,l.split()[1:])) for l in lines if l.startswith("PAGE_RETIRED ")]
            fields=[list(map(int,l.split()[1:])) for l in lines if l.startswith("PAGE_FIELD ")]
            mappings,=[list(map(int,l.split()[1:])) for l in lines if l.startswith("PAGE_MAPPINGS ")]
            check(total[0]==fixture["logical_requests"]==sum(f[1] for f in fields) and total[2]==sum(f[2] for f in fields)
                  and retired==[total[2]+1]*2,"Unaccounted physical read")
            jobs.append(dict(label=label,order=order,mappings=mappings,logical_sectors=total[0],cycles=total[1],physical_reads=total[2],
                             physical_bytes=64*total[2],cache_hits=total[3],padded_tails=total[4],fields=fields))
    r.update(jobs=jobs,build_sha256=sha(build/"summary.json"),trace_sha256=previous[2],
             fixtures={n:sha(f/"summary.json") for n,f in (("private",a.private),("shared",a.shared))})
    for j in jobs:print(j["label"],j["cycles"],j["physical_bytes"],j["cache_hits"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    b=s.add_parser("build");b.add_argument("--page-tokens",type=int,choices=(4,16,64,256),default=16)
    b.add_argument("--extents",action="store_true")
    b.add_argument("--jobs",type=int,default=2);b.add_argument("--threads",type=int,default=1)
    v=s.add_parser("run")
    v.add_argument("--trim-linear",action="store_true",help="Also apply exact visible-length suppression to the contiguous baseline")
    for n in ("build","private","shared"):v.add_argument("--"+n,type=Path,required=True)
    for sub in (b,v):sub.add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);r=manifest([Path(__file__)])
    r.update(action=a.action,status="running",scope="one outstanding physical read; native operand sector trace")
    try:
        save(out/"summary.json",r)
        if a.action=="build":
            r.update(page_tokens=a.page_tokens,extents=a.extents)
            compile_sim(a,out,r,TOP,FILES,["-GP="+str(a.page_tokens),"-GEXTENTS="+str(int(a.extents))])
        else:run(a,out,r)
        r["status"]="passed"
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
