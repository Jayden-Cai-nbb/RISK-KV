"""Qualify real native writebacks against private append leases and generate physical KV frames."""
import argparse
from collections import Counter,defaultdict
import hashlib
from pathlib import Path

from common import ROOT,manifest,read,save,sha
from w1_rtl import check

POOL_BASE=0x60000000


class WordImage:
    def __init__(self,path):
        import numpy as np
        self.words=np.memmap(path,mode="r",dtype=">u4")
    def __getitem__(self,key):
        import numpy as np
        check(key.start%4==key.stop%4==0 and key.step is None,"Expected an aligned KV plane")
        return self.words[key.start//4:key.stop//4].astype("<u4").view(np.uint8)


def seeds(a):
    from paged_trial import seed_pages
    capture=a.isa.resolve();r=read(capture/"summary.json");layout=read(capture/"layout.json")
    check(r["status"]=="passed" and sha(capture/"checkpoint.bin")==r["checkpoint_sha256"] and
          sha(capture/"requests.json")==r["input_sha256"],"Changed four-context seed")
    pages,seq,shared,_=seed_pages(layout,read(capture/"requests.json"),WordImage(capture/"checkpoint.bin"),a.page_tokens,a.share)
    return pages,seq,shared,layout,r


def prepare(a,out,result):
    import numpy as np
    pages,seq,shared,layout,trial=seeds(a)
    # Reserve both future appends before the device runs. The controller receives
    # the currently authorized one-token suffix at each distinct command boundary.
    warm=pages.length.copy()
    for s in range(4):
        seq+=1;pages.begin(s,2,seq)
    frames=np.nonzero(pages.refs)[0]
    limit=(int(max(frames))+1)*pages.page_bytes
    check(POOL_BASE>=layout["area"]["end"] and POOL_BASE+limit<=1<<31,"Physical pool overlaps model or exceeds DDR")
    (out/"frames.bin").write_bytes(pages.data[:int(max(frames))+1].view("<u4").astype(">u4").tobytes())
    maps=[[s,p,int(f),int(pages.refs[f]==1)] for s in range(4) for p,f in enumerate(pages.maps[s]) if f>=0]
    first=layout["slots"][0][0][0];stride=layout["slots"][0][1][0]-first;slot_bytes=layout["slots"][0][0][1]
    check(all((addr,n)==(first+l*stride+s*slot_bytes,slot_bytes) for s,ps in enumerate(layout["slots"])
              for l,(addr,n) in enumerate(ps)),"Nonuniform virtual layout")
    cfg=dict(page_tokens=pages.p,frame_bytes=pages.page_bytes,pool_base=POOL_BASE,pool_image_bytes=limit,
        allocated_frames=len(frames),active_bytes=len(frames)*pages.page_bytes,mappings=maps,initial_lengths=warm,
        share=a.share,shared_prefixes=shared,first_kv=first,layer_stride=stride,slot_bytes=slot_bytes)
    save(out/"map.json",cfg)
    lines=[f"{POOL_BASE:x} {limit:x} {first:x} {stride:x} {slot_bytes:x}"," ".join(map(str,warm)),str(len(maps))]
    (out/"map.txt").write_text("\n".join([*lines,*(" ".join(map(str,row)) for row in maps)])+"\n",encoding="ascii",newline="\n")
    result.update(checkpoint_sha256=trial["checkpoint_sha256"],page_tokens=pages.p,share=a.share,active_bytes=cfg["active_bytes"],
                  files={k:sha(out/k) for k in ("map.txt","map.json","frames.bin")})


def replay_writes(a,out,r):
    import numpy as np
    pages,seq,shared,layout,capture=seeds(a)
    observed=a.trace.resolve();native=read(observed/"summary.json");work=capture["arms"]["batch"]["launches"]
    check(native["status"]=="passed" and native["arm"]=="batch" and sha(observed/"kv-writes.txt")==native["kv_writes_sha256"],
          "Incomplete actual NPU write trace")
    good={(x["step"],x["slot"]):x for x in capture["arms"]["reference"]["observations"]}
    traffic=defaultdict(list)
    with (observed/"kv-writes.txt").open() as src:
        for line in src:
            t,addr,strobes,data=line.split();at=int(addr,16);reg=pages.region(at,at+64)
            check(reg is not None and at%64==0,"Native request outside KV or unaligned")
            traffic[int(t),reg].append((at,int(strobes,16),int(data,16).to_bytes(64,"little")))
    totals=Counter();by_field=defaultdict(Counter);checkpoints=[];frame_hashes=[]
    for tag,cmd in enumerate(work,1):
        leases=[]
        for slot in cmd["slots"]:
            seq+=1;leases.append(pages.begin(slot,1,seq))
        for region in pages.regions:
            writes=traffic.pop((tag,region),[])
            if not writes:continue
            slot=region[3];check(slot in cmd["slots"],"Foreign context wrote KV")
            addr=np.array([x[0] for x in writes],dtype=np.int64)[:,None]+np.arange(64)
            masks=np.array([x[1] for x in writes],dtype="<u8").view(np.uint8).reshape(-1,8)
            strobe=np.unpackbits(masks,axis=1,bitorder="little").astype(bool)
            values=np.frombuffer(b"".join(x[2] for x in writes),np.uint8).reshape(-1,64)
            frame,offset,pos,valid=pages._indices(region,addr)
            allowed=valid & (pos>=pages.length[slot])
            check(not np.any(allowed & (pages.refs[np.maximum(frame,0)]!=1)),"Append still points to shared storage")
            collateral=strobe & ~allowed
            old=np.zeros(addr.shape,np.uint8);old[valid]=pages.data[frame[valid],offset[valid]]
            bad=collateral & (values!=old)
            if np.any(bad):
                i,j=np.argwhere(bad)[0]
                save(out/"first-mismatch.json",dict(tag=tag,slot=slot,address=int(addr[i,j]),position=int(pos[i,j]),
                     stored=int(values[i,j]),previous=int(old[i,j]),valid=bool(valid[i,j]),write_record=writes[i][:2]))
                raise ValueError("A protected byte actually changed")
            apply=allowed & strobe
            indices=frame[apply]*pages.page_bytes+offset[apply];data=values[apply]
            # Preserve the last accepted value if the native writeback revisits a byte.
            _,rev=np.unique(indices[::-1],return_index=True);take=len(indices)-1-rev
            pages.data.reshape(-1)[indices[take]]=data[take]
            off=(addr[:,0]-region[0])%pages.record
            names=np.select([off<65536,off<67584,off<133120],["K","KS","VT"],default="VS")
            for field in ("K","KS","VT","VS"):
                group=names==field
                row=dict(beats=int(group.sum()),strobed=int(strobe[group].sum()),append=int(apply[group].sum()),
                         published_collateral=int((collateral[group]&valid[group]).sum()),padding_collateral=int((collateral[group]&~valid[group]).sum()),
                         full_strobe_beats=int(np.all(strobe[group],axis=1).sum()))
                totals.update(row);by_field[field].update(row)
        for lease in leases:pages.retire(lease)
        used=np.nonzero(pages.refs)[0];frame_hashes.append(hashlib.sha256(pages.data[:int(max(used))+1]).hexdigest())
        for s in cmd["slots"]:
            h=hashlib.sha256(pages.slot_image(s)).hexdigest()
            check(h==good[tag-1,s]["slot_sha256"],"Replaying actual hardware stores changed complete KV")
            checkpoints.append(dict(tag=tag,slot=s,slot_sha256=h))
    check(not traffic and totals["strobed"]==sum(totals[k] for k in ("append","published_collateral","padding_collateral")),
          "Unaccounted native writebacks")
    r.update(trace_sha256=native["kv_writes_sha256"],checkpoint_sha256=capture["checkpoint_sha256"],share=a.share,
             page_tokens=a.page_tokens,shared_prefixes=shared,counts=dict(totals),fields={k:dict(v) for k,v in by_field.items()},
             numerical=checkpoints,frame_hashes=frame_hashes)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("action",choices=("prepare","writes"))
    for n in ("isa","output"):p.add_argument("--"+n,type=Path,required=True)
    p.add_argument("--trace",type=Path);p.add_argument("--page-tokens",type=int,choices=(4,16,64,256),default=16)
    p.add_argument("--share",action=argparse.BooleanOptionalAction,default=True)
    a=p.parse_args()
    if a.action=="writes" and not a.trace:p.error("writes requires a native write trace")
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    r=manifest([Path(__file__),ROOT/"tools/v2/paged_trial.py",ROOT/"tools/v2/paged_kv.py"]);r.update(status="running",action=a.action)
    try:save(out/"summary.json",r);{"prepare":prepare,"writes":replay_writes}[a.action](a,out,r);r["status"]="passed";print(r.get("counts",r.get("active_bytes")))
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
