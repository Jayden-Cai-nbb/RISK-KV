"""Losslessly encode physical writeback values relative to the known initial four-slot image."""
from collections import Counter,defaultdict
from contextlib import nullcontext
import hashlib
from pathlib import Path
import struct

from n0_rtl import swap_words
from w1_rtl import check

ROW=struct.Struct("<IIQQ")
MAGIC=b"RKVNWR1\0"
REC=135168


def location(cfg,addr):
    layer,within=divmod(addr-cfg["first_kv"],cfg["layer_stride"])
    s,offset=divmod(within,cfg["slot_bytes"])
    check(0<=layer<28 and s<4 and addr%64==0,"Unaligned or unmapped native KV write")
    return s,layer,offset


class Shadow:
    def __init__(self,checkpoint,cfg):
        self.cfg=cfg
        self.blocks={}
        with Path(checkpoint).open("rb") as src:
            for l in range(28):
                for s in range(4):
                    src.seek(cfg["first_kv"]+l*cfg["layer_stride"]+s*cfg["slot_bytes"])
                    buf=src.read(cfg["slot_bytes"]);check(len(buf)==cfg["slot_bytes"],"Short warm image")
                    self.blocks[s,l]=bytearray(swap_words(buf))
    def beat(self,addr):
        s,l,off=location(self.cfg,addr)
        return memoryview(self.blocks[s,l])[off:off+64]


def enable(mask):
    while mask:
        low=mask&-mask
        yield low.bit_length()-1
        mask^=low


def apply(beat,data,strobes):
    if strobes==(1<<64)-1:beat[:]=data
    else:
        for i in enable(strobes):beat[i]=data[i]


def encode(text,checkpoint,cfg):
    shadow=Shadow(checkpoint,cfg);out=bytearray(MAGIC)
    with Path(text).open() as src:
        for line in src:
            tag,addr,mask,value=line.split();t=int(tag);a=int(addr,16);m=int(mask,16)
            data=int(value,16).to_bytes(64,"little");beat=shadow.beat(a)
            changes=[i for i,(x,y) in enumerate(zip(beat,data,strict=True)) if x!=y]
            diff=sum(1<<i for i in changes)
            out.extend(ROW.pack(t,a,m,diff));out.extend(data[i] for i in changes)
            apply(beat,data,m)
    return bytes(out)


def records(buf):
    check(buf.startswith(MAGIC),"Wrong native writeback format");pos=len(MAGIC)
    while pos<len(buf):
        check(pos+ROW.size<=len(buf),"Short native transaction")
        tag,addr,mask,diff=ROW.unpack_from(buf,pos);pos+=ROW.size;end=pos+diff.bit_count()
        check(end<=len(buf),"Truncated native data delta")
        yield tag,addr,mask,diff,buf[pos:end]
        pos=end


def restore(buf,checkpoint,cfg,output=None):
    shadow=Shadow(checkpoint,cfg);digest=hashlib.sha256()
    with (Path(output).open("xb") if output else nullcontext(None)) as out:
        for t,a,m,diff,values in records(buf):
            beat=shadow.beat(a);data=bytearray(beat)
            for i,x in zip(enable(diff),values,strict=True):data[i]=x
            apply(beat,data,m)
            line=f"{t} {a:x} {m:016x} {int.from_bytes(data,'little'):0128x}\n".encode()
            digest.update(line)
            if out:out.write(line)
    return digest.hexdigest()


def classify(buf,cfg,launches):
    result=defaultdict(Counter);origins=cfg["initial_lengths"];masks={}
    for tag,addr,mask,diff,_ in records(buf):
        s,l,off=location(cfg,addr);cmd=launches[tag-1]
        check(s in cmd["slots"] and 1<=tag<=len(launches),"Inactive native writer")
        field=off%REC;pos=cmd["positions"][cmd["slots"].index(s)]
        key=(field,pos)
        if key not in masks:
            if field<65536:name,start,width="K",0,128
            elif field<67584:name,start,width="KS",65536,4
            elif field<133120:name,start,width="VT",67584,1
            else:name,start,width="VS",133120,4
            at=field-start
            indices=[((at+j)//32768)*256+(at+j)%256 if name=="VT" else (at+j)//width for j in range(64)]
            masks[key]=(name,sum(1<<i for i,p in enumerate(indices) if p<pos),sum(1<<i for i,p in enumerate(indices) if p==pos))
        kind,old,append=masks[key]
        check(pos>=origins[s] and not diff&mask&~append,"A hardware write changed a published or future byte")
        result[kind].update(beats=1,strobed=mask.bit_count(),append=(mask&append).bit_count(),
            published_collateral=(mask&old).bit_count(),padding_collateral=(mask&~(old|append)).bit_count(),
            full_strobe_beats=int(mask==(1<<64)-1))
    return {k:dict(v) for k,v in result.items()}
