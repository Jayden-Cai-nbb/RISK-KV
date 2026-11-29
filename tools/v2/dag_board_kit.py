"""Relocate the released W1 model into the four-slot cold DAG image using a small offline patch."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
from zipfile import ZipFile

from common import ROOT,read,save,sha
from n0_rtl import swap_words
from w1_rtl import check

SCHEMA="rkv-v2-dag-board-kit-1"
DELTA="rkv-v2-cold-dag-overlay-1"
ABI=0x52444732
EVIDENCE=ROOT/"evidence/v2/cold-dag"
CHUNK=1<<20
BLOCK=4096
ENTRY=struct.Struct("<II")


def reference():
    f=EVIDENCE/"raw.zip";check(sha(f)==read(EVIDENCE/"summary.json")["raw_sha256"],"Changed four-context reference")
    with ZipFile(f) as z:
        dep=json.loads(z.read("deploy/summary.json"));oracle=json.loads(z.read("deploy/oracle.json"))
        events=z.read("deploy/events.txt");rom=z.read("deploy/firmware.hex");gold=json.loads(z.read("reference/cold.json"))
        programs=json.loads(z.read("deploy/programs.json"))
    check(hashlib.sha256(rom).hexdigest()==dep["deployed_hex_sha256"] and len(rom.splitlines())==16384 and
          hashlib.sha256(events).hexdigest()==dep["inputs"]["events.txt"] and oracle["complete"],"Wrong DAG payload")
    geometry=list(map(lambda x:int(x,16),events.splitlines()[0].split()))
    check(len(geometry)==7 and geometry[1]<=1<<31 and len(programs)==len(oracle["catalog"])==35,"Wrong physical arena")
    return dep,oracle,events,rom,gold,programs,geometry


def segments(base,layout):
    old=read(base/"expected.json")["geometry"]
    s=old["scratch_end"];n=old["layers"];size=old["layer_bytes"];q=old["stride"]
    first=layout["slots"][0][0][0];stride=layout["slots"][0][1][0]-first
    head=s+n*stride
    check(n==28 and len(layout["slots"])==4 and first==old["first"] and stride-q==2*size and layout["head"][0]==head and
          layout["image_bytes"]-old["image_bytes"]==n*(stride-q) and
          all((a,m)==(first+l*stride+slot*size,size) for slot,parts in enumerate(layout["slots"]) for l,(a,m) in enumerate(parts)),
          "Different Qwen parameter or KV geometry")
    spec=[(0,0,s)]
    spec.extend((s+l*stride,s+l*q,first-s) for l in range(n))
    spec.append((head,s+n*q,old["image_bytes"]-(s+n*q)))
    return spec


def proposed(image,ranges,at,count):
    # Ranges are (target, source, length). New KV, expanded scratch and code are initially zero.
    out=bytearray(count)
    for dest,src,n in ranges:
        lo=max(at,dest);hi=min(at+count,dest+n)
        if lo<hi:
            image.seek(src+lo-dest);part=image.read(hi-lo)
            check(len(part)==hi-lo,"Short stable model");out[lo-at:hi-at]=part
    return out


def patches(file,limit):
    end=0
    with file.open("rb") as src:
        for header in iter(lambda:src.read(ENTRY.size),b""):
            check(len(header)==ENTRY.size,"Short DAG patch header")
            at,n=ENTRY.unpack(header)
            check(0<n<=BLOCK and at>=end and at+n<=limit and at//BLOCK==(at+n-1)//BLOCK,"Malformed or overlapping DAG patch")
            buf=src.read(n);check(len(buf)==n,"Short patch data");end=at+n
            yield at,buf


def stable(base):
    from board_kit import verify
    verify(base)
    prior=read(ROOT/"evidence/v2/vu440-preflight/delivery.json")
    check(sha(base/"manifest.json")==prior["kit_sha256"],"Select the released two-slot W1 payload")
    return prior


def prepare(a,out):
    base=a.base.resolve();prior=stable(base);dep=a.input.resolve()
    ref,oracle,events,rom,gold,programs,geo=reference()
    layout=read(a.layout);ranges=segments(base,layout);src=dep/"dram_0.bin"
    check(sha(src)==ref["inputs"]["dram_0.bin"] and src.stat().st_size==geo[1] and
          (dep/"firmware.hex").read_bytes()==rom and (dep/"events.txt").read_bytes()==events and read(dep/"oracle.json")==oracle,
          "Different complete DAG than the independent cold run")
    changed=0;count=0;le_hash=hashlib.sha256()
    with (base/"ddr-le.bin").open("rb") as source,src.open("rb") as target,(out/"relocation.bin").open("xb") as delta:
        for at in range(0,geo[1],CHUNK):
            size=min(CHUNK,geo[1]-at);expected=proposed(source,ranges,at,size)
            actual=swap_words(target.read(size)).tobytes();le_hash.update(actual)
            for off in range(0,size,BLOCK):
                a0=expected[off:off+BLOCK];b=actual[off:off+BLOCK]
                if a0==b:continue
                # Preserve only the bounding bytes of this changed 4-KiB block.
                lo=next(i for i,(x,y) in enumerate(zip(a0,b)) if x!=y)
                stop=len(b)-next(i for i,(x,y) in enumerate(zip(reversed(a0),reversed(b))) if x!=y)
                delta.write(ENTRY.pack(at+off+lo,stop-lo));delta.write(b[lo:stop]);changed+=stop-lo;count+=1
    save(out/"layout.json",layout)
    info=dict(schema=DELTA,base_manifest_sha256=prior["kit_sha256"],native_image_sha256=ref["inputs"]["dram_0.bin"],
              ddr_le_sha256=le_hash.hexdigest(),image_bytes=geo[1],patch_bytes=changed,records=count,
              files={n:sha(out/n) for n in ("relocation.bin","layout.json")})
    save(out/"manifest.json",info);print("Relocated cold DAG",changed,"patch bytes in",count,"ranges")


def verify_delta(base,delta):
    prior=stable(base);d=read(delta/"manifest.json");ref,_,_,_,_,_,geo=reference()
    check(d["schema"]==DELTA and d["base_manifest_sha256"]==prior["kit_sha256"] and d["native_image_sha256"]==ref["inputs"]["dram_0.bin"]
          and d["image_bytes"]==geo[1] and set(d["files"])=={"relocation.bin","layout.json"} and
          all(sha(delta/n)==h for n,h in d["files"].items()),"Wrong base or delta")
    return d


def apply(a,out):
    base=a.base.resolve();delta=a.delta.resolve();d=verify_delta(base,delta);ref,oracle,events,rom,gold,programs,geo=reference()
    layout=read(delta/"layout.json");ranges=segments(base,layout);changes=patches(delta/"relocation.bin",geo[1])
    item=next(changes,None);records=total=0
    with (base/"ddr-le.bin").open("rb") as source,(out/"ddr-le.bin").open("xb") as dst:
        for at in range(0,geo[1],CHUNK):
            size=min(CHUNK,geo[1]-at);block=proposed(source,ranges,at,size)
            while item is not None and item[0]<at+size:
                where,b=item;check(at<=where and where+len(b)<=at+size,"Patch crossed assembly block")
                block[where-at:where-at+len(b)]=b;total+=len(b);records+=1;item=next(changes,None)
            dst.write(block)
    check(item is None and (records,total)==(d["records"],d["patch_bytes"]) and sha(out/"ddr-le.bin")==d["ddr_le_sha256"],"Cold image did not reconstruct")
    shutil.copyfile(base/"MODEL-LICENSE",out/"MODEL-LICENSE");shutil.copyfile(delta/"layout.json",out/"layout.json")
    (out/"firmware.hex").write_bytes(rom);(out/"events.txt").write_bytes(events);save(out/"oracle.json",oracle);save(out/"expected.json",gold)
    names=("ddr-le.bin","firmware.hex","events.txt","oracle.json","expected.json","MODEL-LICENSE","layout.json")
    save(out/"manifest.json",dict(schema=SCHEMA,abi=ABI,logical_bytes=1<<31,ddr_image_bytes=geo[1],
         native_image_sha256=ref["inputs"]["dram_0.bin"],base_manifest_sha256=d["base_manifest_sha256"],delta_sha256=sha(delta/"manifest.json"),
         files={n:sha(out/n) for n in names}))
    print(verify(out))


def verify(kit):
    m=read(kit/"manifest.json");dep,oracle,events,rom,gold,programs,geo=reference()
    names={"ddr-le.bin","firmware.hex","events.txt","oracle.json","expected.json","MODEL-LICENSE","layout.json"}
    check(m["schema"]==SCHEMA and m["abi"]==ABI and m["logical_bytes"]==1<<31 and m["ddr_image_bytes"]==geo[1] and
          set(m["files"])==names and all(sha(kit/n)==h for n,h in m["files"].items()) and (kit/"ddr-le.bin").stat().st_size==geo[1] and
          (kit/"firmware.hex").read_bytes()==rom and (kit/"events.txt").read_bytes()==events and read(kit/"oracle.json")==oracle and
          read(kit/"expected.json")==gold and m["files"]["MODEL-LICENSE"]==sha(ROOT/"models/Qwen3-0.6B-hf/LICENSE"),"Changed DAG station payload")
    layout=read(kit/"layout.json");check(layout["logits"]==geo[2] and layout["area"]["tin"]==geo[3] and layout["area"]["tout"]==geo[4] and
        len(layout["slots"])==4 and all(len(s)==28 for s in layout["slots"]),"Incorrect four-context runtime geometry")
    h=hashlib.sha256()
    with (kit/"ddr-le.bin").open("rb") as image:
        for buf in iter(lambda:image.read(8<<20),b""):h.update(swap_words(buf))
        check(h.hexdigest()==dep["inputs"]["dram_0.bin"]==m["native_image_sha256"],"Wrong native byte order or model")
        for s,ranges in enumerate(layout["slots"]):
            for l,(at,n) in enumerate(ranges):
                check(n==1081344 and at==geo[5]+l*geo[6]+s*n,"Incorrect physical KV slot")
                image.seek(at);check(image.read(n)==bytes(n),"Dirty initial KV image")
        for mask,at,n,*_ in oracle["catalog"]:
            check(at%128==0 and geo[0]<=at<at+n*32<=geo[1] and n<=4096,"Kernel outside immutable device arena")
            image.seek(at);check(hashlib.sha256(image.read(32*n)).hexdigest()==programs[str(at)],"Different parameterized program")
    return dict(status="verified",contexts=4,programs=len(programs),tool_events=len(oracle["events"]),model_tasks=len(gold["model_inputs"]),
                generated_tokens=len(gold["observations"]),rom_bytes=65536,ddr_bytes=geo[1],hardware_actions=[])


def restore_input(kit,out):
    verify(kit);out.mkdir(parents=True,exist_ok=False)
    for n in ("firmware.hex","events.txt","oracle.json"):shutil.copyfile(kit/n,out/n)
    with (kit/"ddr-le.bin").open("rb") as src,(out/"dram_0.bin").open("xb") as dst:
        for block in iter(lambda:src.read(8<<20),b""):dst.write(swap_words(block))
    names=("dram_0.bin","firmware.hex","events.txt","oracle.json");hashes={n:sha(out/n) for n in names}
    check(hashes["dram_0.bin"]==read(kit/"manifest.json")["native_image_sha256"],"Wrong restored simulation image")
    save(out/"summary.json",dict(status="passed",scope="restored qualified four-slot deployment",inputs=hashes,
         deployed_hex_sha256=hashes["firmware.hex"],kit_manifest_sha256=sha(kit/"manifest.json")))
    return hashes


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    for n,keys in (("prepare",("base","input","layout","output")),("apply",("base","delta","output")),
                   ("verify",("kit",)),("restore",("kit","output"))):
        cmd=s.add_parser(n)
        for k in keys:cmd.add_argument("--"+k,type=Path,required=True)
    args=p.parse_args()
    if args.action=="verify":print(verify(args.kit))
    elif args.action=="restore":print(restore_input(args.kit,args.output))
    else:
        out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
        {"prepare":prepare,"apply":apply}[args.action](args,out)
