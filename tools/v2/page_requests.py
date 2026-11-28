"""Capture aligned logical sectors touched by real native ISA Attention at the four-context checkpoint."""
import argparse
from collections import Counter
from pathlib import Path
from common import ROOT,manifest,save,sha
from w1_rtl import check


class Capture:
    def __init__(self,out):
        self.out=out;self.step=-1;self.requests=[];self.count=Counter()

    def attach(self,pages):
        import numpy as np
        issue=pages.issue
        def observed(key,region,address,value=None):
            if self.step==1 and value is None and region[2]==0:
                beats=address.reshape(-1)//64
                beats=beats[np.r_[True,beats[1:]!=beats[:-1]]]
                for b in beats:
                    local=int(b)*64-region[0];head,offset=divmod(local,pages.record)
                    if head!=0:continue
                    kind=0 if offset<65536 else 1 if offset<67584 else 2 if offset<133120 else 3
                    label=(region[3],kind)
                    if self.count[label]>=(256,32,256,32)[kind]:continue
                    self.count[label]+=1;self.requests.append((region[3],head,offset,kind))
            return issue(key,region,address,value)
        pages.issue=observed

    def finish(self,pages,spans):
        import numpy as np
        check(self.requests and len({s for s,_,_,_ in self.requests})==4,"Projection trace missed a context")
        images=[pages.slot_image(s) for s in range(4)]
        memory={};traffic=[];mapped=set();vis=pages.length
        for s,h,offset,kind in self.requests:
            raw=bytes(images[s][h*pages.record+offset:h*pages.record+offset+64])
            linear=(1<<30)+s*32*1024*1024+h*pages.record+offset
            memory[linear]=raw
            region=pages.region(spans[s][0][0],spans[s][0][0]+1)
            frame,index,_,valid=pages._indices(region,np.arange(spans[s][0][0]+offset+h*pages.record,
                                                                  spans[s][0][0]+offset+h*pages.record+64))
            addresses=frame*pages.page_bytes+index
            for at in np.unique((addresses[valid]//64)*64):
                at=int(at);mapped.add(at);page,word=divmod(at,pages.page_bytes)
                memory[at]=pages.data[page,word:word+64].tobytes()
            traffic.append(f"{s} {h} {offset:x} {kind} {int.from_bytes(raw,'little'):0128x}")
        check(all(len(data)==64 for data in memory.values()),"Bad physical cache line")
        (self.out/"traffic.txt").write_text("\n".join([str(len(traffic)),*traffic])+"\n",encoding="ascii",newline="\n")
        (self.out/"memory.txt").write_text("\n".join([str(len(memory)),*(f"{a:x} {int.from_bytes(b,'little'):0128x}"
                                            for a,b in sorted(memory.items()))])+"\n",encoding="ascii",newline="\n")
        maps=[f"{s} {i} {int(f)}" for s in range(4) for i,f in enumerate(pages.maps[s]) if f>=0]
        (self.out/"maps.txt").write_text("\n".join([" ".join(map(str,vis)),str(len(maps)),*maps])+"\n",encoding="ascii",newline="\n")
        self.stats=dict(logical_requests=len(traffic),unique_mapped_sectors=len(mapped),fields={
            n:sum(v for (s,k),v in self.count.items() if k==i) for i,n in enumerate(("K","KS","VT","VS"))})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--isa",type=Path,required=True)
    p.add_argument("--share",action=argparse.BooleanOptionalAction,default=True);p.add_argument("--page-tokens",type=int,choices=(4,16,64,256),default=16)
    p.add_argument("--output",type=Path,required=True);a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    from paged_trial import trial
    observer=Capture(out);info=manifest([Path(__file__),ROOT/"tools/v2/paged_kv.py",ROOT/"tools/v2/paged_trial.py"])
    try:
        info["status"]="running";save(out/"summary.json",info)
        run=trial(a,out,observer);info.update(status="passed",page_tokens=a.page_tokens,share=a.share,checkpoint_sha256=run["checkpoint_sha256"],
            source_observations=run["observations"],**observer.stats,inputs={f:sha(out/f) for f in ("traffic.txt","memory.txt","maps.txt")})
        print(observer.stats)
    except BaseException as exc:info.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",info)
