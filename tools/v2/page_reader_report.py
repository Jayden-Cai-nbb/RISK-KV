"""Reconstruct every observed logical sector from archived physical frames and audit the RTL traffic."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile
from common import read,save,sha
from rtl_report import add,receipt
from w1_rtl import check

P=16;DIM=128;CAP=512;REC=CAP*(2*DIM+8);PAGE_REC=P*(2*DIM+8)


def physical(s,g,off,mapped,limits,table):
    if not mapped:return (1<<30)+(s<<25)+g*REC+off
    if off<65536:
        pos,sub=divmod(off,128);local=(pos%P)*128+sub
    elif off<67584:
        pos,sub=divmod(off-65536,4);local=P*128+(pos%P)*4+sub
    elif off<133120:
        tile,in_tile=divmod(off-67584,256*128);lane,p=divmod(in_tile,256);pos=tile*256+p
        local=P*132+lane*P+pos%P
    else:
        pos,sub=divmod(off-133120,4);local=P*260+(pos%P)*4+sub
    if pos>=limits[s]:return None
    return (table[s,pos//P]*224+g)*PAGE_REC+local


def audit(z):
    direct=json.loads(z.read("direct/summary.json"))["jobs"];extent=json.loads(z.read("extent/summary.json"))["jobs"]
    check(len(direct)==len(extent)==12,"Missing page comparisons")
    for a,b in zip(direct,extent,strict=True):
        check({k:v for k,v in a.items() if k!="mappings"}=={k:v for k,v in b.items() if k!="mappings"} and
              a["mappings"][0]==a["mappings"][1]==b["mappings"][0],"Extent lookup changed the data path")
    count,*trace=z.read("traffic.txt").decode().splitlines()
    rows=[(int(s),int(g),int(off,16),int(kind),int(bits,16).to_bytes(64,"little")) for s,g,off,kind,bits in (l.split() for l in trace)]
    check(len(rows)==int(count)==2176,"Unexpected operand trace")
    groups=[[r for r in rows if r[0]==s] for s in range(4)]
    rr=[q[i] for i in range(max(map(len,groups))) for q in groups if i<len(q)]
    out={}
    for mode in ("private","shared"):
        meta,jsonmaps=z.read(mode+"/memory.txt").decode().splitlines(),z.read(mode+"/maps.txt").decode().splitlines()
        memory={int(a,16):int(v,16).to_bytes(64,"little") for a,v in (l.split() for l in meta[1:])}
        limits=list(map(int,jsonmaps[0].split()));table={(s,p):f for s,p,f in (map(int,l.split()) for l in jsonmaps[2:])}
        check(len(memory)==int(meta[0]) and len(table)==int(jsonmaps[1])==36,"Truncated frame fixture")
        for v in direct:
            label=v["label"];mapped="-mapped-" in label;cached=label.endswith("cache8")
            if (mapped and mode not in label) or (not mapped and mode=="shared"):continue
            cache=[None]*8;evict=0;hits=0;field_reads=[0]*4;logical=[0]*4
            for s,g,off,kind,want in (rows if v["order"]=="native" else rr):
                prev=None;data=bytearray(64);logical[kind]+=1
                for i in range(64):
                    at=physical(s,g,off+i,mapped,limits,table)
                    if at is None:continue
                    blk=at&~63;data[i]=memory[blk][at%64]
                    if blk!=prev:
                        if cached and blk in cache:hits+=1
                        else:
                            field_reads[kind]+=1
                            if cached:cache[evict]=blk;evict=(evict+1)%8
                        prev=blk
                check(data==want,"Physical page contents do not reproduce the original native operand")
            check(hits==v["cache_hits"] and field_reads==[f[2] for f in v["fields"]] and
                  logical==[f[1] for f in v["fields"]] and 64*sum(field_reads)==v["physical_bytes"],"Different physical request counts")
            for kind in ("direct","extent"):
                lines=z.read(kind+"/"+label+".log").decode().splitlines()
                e,=[list(map(int,l.split()[1:])) for l in lines if l.startswith("PAGE_RETIRED")]
                totals,=[list(map(int,l.split()[1:])) for l in lines if l.startswith("PAGE_TOTAL")]
                check(e==[sum(field_reads)+1]*2 and totals[:4]==[2176,v["cycles"],sum(field_reads),hits],"Lost delayed physical read")
            out[label]=dict(cycles=v["cycles"],bytes=v["physical_bytes"],cache_hits=hits)
    return out


def verify(folder):
    r=read(folder/"summary.json");check(sha(folder/"raw.zip")==r["raw_sha256"],"Changed page reader archive")
    with ZipFile(folder/"raw.zip") as z:check(audit(z)==r["comparisons"],"Wrong stored reader comparison")
    return r["comparisons"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("private","shared","direct","extent","direct-build","extent-build","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
        with ZipFile(out/"raw.zip","x") as z:
            for label,run,build in (("direct",a.direct,a.direct_build),("extent",a.extent,a.extent_build)):
                info=receipt(z,label,run);compiled=receipt(z,label+"-build",build)
                check(info["build_sha256"]==sha(build/"summary.json") and compiled["extents"]==(label=="extent") and
                      info["fixtures"]=={k:sha(getattr(a,k)/"summary.json") for k in ("private","shared")},"Unpaired page build or map")
                for job in info["jobs"]:
                    name=job["label"];lines=(run/(name+".log")).read_text().splitlines()
                    add(z,label+"/"+name+".log",("\n".join(l for l in lines if l.startswith("PAGE_"))+"\n").encode())
            for label,folder in (("private",a.private),("shared",a.shared)):
                f=receipt(z,"source-"+label,folder)
                check(all(sha(folder/n)==h for n,h in f["inputs"].items()),"Changed actual ISA traffic")
                for n in ("maps.txt","memory.txt"):add(z,label+"/"+n,(folder/n).read_bytes())
            check(sha(a.private/"traffic.txt")==sha(a.shared/"traffic.txt"),"Different logical reads")
            add(z,"traffic.txt",(a.private/"traffic.txt").read_bytes())
        with ZipFile(out/"raw.zip") as z:results=audit(z)
        save(out/"summary.json",dict(status="passed",scope="RTL reader on real ISA-derived K/KS/VT/VS sectors; single child memory port",
            logical_sectors=2176,comparisons=results,raw_sha256=sha(out/"raw.zip")));print(results)
    else:print(verify(a.evidence))
