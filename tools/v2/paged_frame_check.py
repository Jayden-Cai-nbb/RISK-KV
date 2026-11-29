"""Reconstruct the canonical, zero-padded KV slot from physical page bytes."""
import hashlib
from collections import defaultdict

from common import read,sha
from n0_rtl import swap_words
from paged_writeback import validate_map
from w1_rtl import check


class FrameTrial:
    def __init__(self,folder,gold,seed):
        d=read(folder/"summary.json");g=read(gold/"summary.json")
        check(d["status"]==g["status"]=="passed" and d["checkpoint_sha256"]==g["checkpoint_sha256"]==seed and
              (d["page_tokens"],d["share"])==(g["page_tokens"],g["share"]) and all(sha(folder/n)==h for n,h in d["files"].items()),
              "Changed physical map or native golden state")
        self.cfg=read(folder/"map.json");validate_map(self.cfg)
        self.previous=swap_words((folder/"frames.bin").read_bytes()).tobytes()
        self.written=defaultdict(set)
        for s,p,f,private in self.cfg["mappings"]:
            if private:self.written[s,p].add(f)
        self.rounds=[0]*4;self.gold=g["frame_hashes"];self.hashes=[]

    def accept(self,file,slots):
        data=file.read_bytes();width=self.cfg["frame_bytes"]
        check(len(data)==self.cfg["pool_image_bytes"],"Truncated physical frames")
        mutable=set()
        for s in slots:
            pos=self.cfg["initial_lengths"][s]+self.rounds[s];mutable.update(self.written[s,pos//self.cfg["page_tokens"]])
            self.rounds[s]+=1
        for f in range(len(data)//width):
            if f not in mutable:
                check(data[f*width:(f+1)*width]==self.previous[f*width:(f+1)*width],"A shared or inactive physical frame changed")
        digest=hashlib.sha256(data).hexdigest()
        if min(self.rounds)==max(self.rounds):check(digest==self.gold[self.rounds[0]-1],"Physical KV pool differs from native store replay")
        self.previous=data;self.hashes.append(digest)

    def slot(self,s,pos):
        return slot_image(self.previous,self.cfg,s,pos)


def slot_image(data,cfg,slot,length):
    p=cfg["page_tokens"];rec=512*264;pd=p*264;frame_bytes=cfg["frame_bytes"]
    table={pg:f for s,pg,f,private in cfg["mappings"] if s==slot}
    src=memoryview(data);out=bytearray(224*rec);dst=memoryview(out)
    for page in range((length+p-1)//p):
        t=page*p;n=min(p,length-t);frame=table[page]*frame_bytes
        for group in range(224):
            base=frame+group*pd;logical=group*rec
            for a,b,stride in ((0,0,128),(128*p,65536,4),(260*p,133120,4)):
                start=logical+b+t*stride
                dst[start:start+n*stride]=src[base+a:base+a+n*stride]
            start=logical+67584+(t//256)*32768+t%256;at=base+132*p
            for lane in range(128):
                dst[start+lane*256:start+lane*256+n]=src[at+lane*p:at+lane*p+n]
    return out
