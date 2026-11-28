"""Software KV page tables over native K/KS/VT/VS, with private tails and matched retirement."""
from bisect import bisect_right
from collections import Counter
import numpy as np


class KVPages:
    """One page descriptor maps the same token interval in all layer/head planes."""

    def __init__(self,spans,page_tokens,capacity=512,heads=8,dim=128):
        if page_tokens<=0 or 256%page_tokens or capacity%256:raise ValueError("page size must divide one VT tile")
        self.spans=spans;self.p=page_tokens;self.cap=capacity;self.heads=heads;self.dim=dim
        self.group_heads=len(spans[0])*heads
        self.record=capacity*(2*dim+8);self.page_record=page_tokens*(2*dim+8)
        self.page_bytes=self.group_heads*self.page_record
        self.regions=sorted((a,a+n,l,s) for s,parts in enumerate(spans) for l,(a,n) in enumerate(parts))
        if any(n!=heads*self.record for parts in spans for _,n in parts):raise ValueError("inconsistent KV planes")
        self.starts=[r[0] for r in self.regions]
        self.maps=np.full((len(spans),capacity//page_tokens),-1,dtype=np.int32)
        count=self.maps.size+1
        self.data=np.zeros((count,self.page_bytes),dtype=np.uint8)
        self.refs=np.zeros(count,np.int32);self.pins=np.zeros(count,np.int32)
        self.free=list(reversed(range(count)))
        self.generation=[0]*len(spans);self.length=[0]*len(spans);self.visible=self.length.copy()
        self.live=set();self.pending={};self.cancelled=set();self.last_id=0
        self.next_io=0;self.storage={};self.debt=Counter()
        self.metrics=Counter()

    def region(self,lo,hi):
        i=bisect_right(self.starts,lo)-1
        if i>=0 and self.regions[i][0]<=lo<self.regions[i][1]:
            if hi>self.regions[i][1]:raise ValueError("request crosses KV slot boundary")
            return self.regions[i]
        if i+1<len(self.regions) and self.starts[i+1]<hi:raise ValueError("mixed protected and ordinary memory")
        return None

    def _slot(self,s):
        if isinstance(s,(bool,np.bool_)) or not isinstance(s,(int,np.integer)) or not 0<=s<len(self.spans):
            raise ValueError("invalid context slot")

    def _key_slot(self,key):
        if not isinstance(key,tuple) or len(key)!=3:raise ValueError("malformed context identity")
        self._slot(key[0])
        return key[0]

    def _alloc(self):
        if not self.free:raise MemoryError("KV physical pool exhausted")
        page=self.free.pop()
        if self.refs[page] or self.pins[page]:raise RuntimeError("in-use physical page")
        self.refs[page]=1
        self.metrics["peak_pages"]=max(self.metrics["peak_pages"],len(self.refs)-len(self.free))
        return page

    def _release(self,page):
        if self.refs[page]==0 and self.pins[page]==0:
            self.data[page].fill(0);self.free.append(int(page));self.metrics["scrub_bytes"]+=self.page_bytes

    def _planes(self,records,n):
        d=self.dim
        return (records[:,:n*d].reshape(-1,n,d),records[:,n*d:n*(d+4)].reshape(-1,n,4),
                records[:,n*(d+4):n*(2*d+4)].reshape(-1,n//256,d,256) if n>256 else
                records[:,n*(d+4):n*(2*d+4)].reshape(-1,1,d,n),
                records[:,n*(2*d+4):].reshape(-1,n,4))

    def _copy_prefix(self,new,old,n):
        for i,(target,src) in enumerate(zip(self._planes(self.data[new].reshape(self.group_heads,-1),self.p),
                                             self._planes(self.data[old].reshape(self.group_heads,-1),self.p),strict=True)):
            if i==2:target[:,:,:,:n]=src[:,:,:,:n]
            else:target[:,:n,:]=src[:,:n,:]
        self.metrics["cow_copy_bytes"]+=self.group_heads*n*(2*self.dim+8)

    def open(self,s):
        self._slot(s)
        if s in self.live or s in self.pending:raise ValueError("slot is still owned")
        self.generation[s]+=1;self.live.add(s)
        return self.generation[s]

    def share(self,dst,src,n):
        self._slot(dst);self._slot(src)
        if (dst==src or not {dst,src}<=self.live or src in self.pending or dst in self.pending or
                self.length[dst]!=0 or not 0<=n<=self.length[src]):raise ValueError("unpublished or invalid prefix")
        for index in range((n+self.p-1)//self.p):
            page=self.maps[src,index]
            if page<0:raise RuntimeError("unmapped committed source")
            self.maps[dst,index]=page;self.refs[page]+=1
        self.length[dst]=self.visible[dst]=n
        self.metrics["logical_shared_bytes"]+=n*self.group_heads*(2*self.dim+8)

    def begin(self,s,n,seq):
        self._slot(s)
        start=self.length[s];stop=start+n
        if s not in self.live or s in self.pending or seq<=self.last_id or n<=0 or stop>self.cap:raise ValueError("invalid append")
        indices=list(range(start//self.p,(stop+self.p-1)//self.p))
        required=sum(self.maps[s,i]<0 or self.refs[self.maps[s,i]]>1 for i in indices)
        if required>len(self.free):raise MemoryError("insufficient physical pages for atomically reserving the append")
        for i in indices:
            old=self.maps[s,i]
            if old<0:self.maps[s,i]=self._alloc()
            elif self.refs[old]>1:
                new=self._alloc();self._copy_prefix(new,old,max(0,start-i*self.p))
                self.maps[s,i]=new;self.refs[old]-=1
        pages=tuple(int(p) for p in self.maps[s,:(stop+self.p-1)//self.p])
        self.pins[list(pages)]+=1
        key=(s,self.generation[s],seq)
        self.last_id=seq;self.pending[s]=(key,pages);self.visible[s]=stop
        return key

    def cancel(self,key):
        s=self._key_slot(key)
        if self.pending.get(s,(None,))[0]!=key or key in self.cancelled:raise ValueError("stale cancel")
        self.cancelled.add(key)

    def retire(self,key):
        s=self._key_slot(key)
        if self.pending.get(s,(None,))[0]!=key:raise ValueError("stale retirement")
        if self.debt[key]:raise ValueError("outstanding physical storage")
        _,pages=self.pending.pop(s);self.pins[list(pages)]-=1
        self.debt.pop(key,None)
        if key in self.cancelled:
            self.cancelled.remove(key);self.close(s)
        else:self.length[s]=self.visible[s]

    def close(self,s):
        self._slot(s)
        if s in self.pending or s not in self.live:raise ValueError("cannot reuse a pinned or closed context")
        for p in self.maps[s]:
            if p>=0:self.refs[p]-=1;self._release(p)
        self.maps[s].fill(-1);self.length[s]=self.visible[s]=0;self.live.remove(s)

    def _indices(self,region,address):
        origin,_,layer,s=region
        rel=address-origin;head=layer*self.heads+rel//self.record;o=rel%self.record
        c,d,p=self.cap,self.dim,self.p
        pos=np.empty_like(o);local=np.empty_like(o)
        for field,lo,hi,width in ((0,0,c*d,d),(1,c*d,c*(d+4),4),(2,c*(d+4),c*(2*d+4),d),(3,c*(2*d+4),c*(2*d+8),4)):
            mask=(o>=lo)&(o<hi)
            if not mask.any():continue
            v=o[mask]-lo
            if field==2:
                t=(v//(d*256))*256+v%256
                local[mask]=p*(d+4)+(v//256%d)*p+t%p
            else:
                t=v//width
                base=(0,p*d,0,p*(2*d+4))[field]
                local[mask]=base+(t%p)*width+v%width
            pos[mask]=t
        page=self.maps[s,pos//p];valid=pos<self.visible[s]
        if s not in self.live or np.any(valid & (page<0)):raise ValueError("unmapped live position")
        return page,head*self.page_record+local,pos,valid

    def issue(self,key,region,address,value=None):
        s=self._key_slot(key)
        if s!=region[3] or self.pending.get(s,(None,))[0]!=key or key in self.cancelled:raise ValueError("stale storage issue")
        if not address.size or self.region(int(address.min()),int(address.max())+1)!=region:raise ValueError("address outside the pinned slot")
        page,offset,pos,valid=self._indices(region,address)
        if value is not None:
            if not valid.all() or np.any(pos<self.length[s]) or np.any(self.refs[page]!=1):
                raise ValueError("write outside private pending suffix")
            value=np.broadcast_to(np.asarray(value,dtype=np.uint8),address.shape).copy()
        self.next_io+=1;ticket=(key,self.next_io)
        self.storage[ticket]=(page,offset,valid,value);self.debt[key]+=1
        return ticket

    def complete(self,ticket):
        if ticket not in self.storage:raise ValueError("stale physical response")
        page,offset,valid,value=self.storage.pop(ticket)
        self.debt[ticket[0]]-=1
        if value is not None:
            self.data[page,offset]=value;self.metrics["write_bytes"]+=int(offset.size);return
        result=np.zeros(offset.shape,dtype=np.uint8)
        result[valid]=self.data[page[valid],offset[valid]]
        if valid.any():
            self.metrics["read_bytes"]+=int(valid.sum())
            self.metrics["shared_read_bytes"]+=int(np.count_nonzero(self.refs[page[valid]]>1))
            self.metrics["page_spans_read"]+=len(np.unique(page[valid]))
        return result

    def access(self,region,address,value=None):
        s=region[3]
        if s not in self.pending:raise ValueError("unowned KV traffic")
        return self.complete(self.issue(self.pending[s][0],region,address,value))

    def seed(self,base,s,start,n):
        # Fill only the private suffix from the independently prefetched checkpoint.
        # Source VT is laid out in 256-position tiles; physical pages use a page-local transpose.
        for layer,(at,size) in enumerate(self.spans[s]):
            src=self._planes(base[at:at+size].reshape(self.heads,-1),self.cap)
            for t in range(start,n):
                page=self.maps[s,t//self.p]
                dst=self._planes(self.data[page].reshape(self.group_heads,-1)[layer*self.heads:(layer+1)*self.heads],self.p)
                for i in (0,1,3):dst[i][:,t%self.p,:]=src[i][:,t,:]
                dst[2][:,0,:,t%self.p]=src[2][:,t//256,:,t%256]

    def slot_image(self,s):
        self._slot(s)
        result=bytearray()
        for l,(_,size) in enumerate(self.spans[s]):
            block=np.zeros(size,np.uint8);dest=self._planes(block.reshape(self.heads,-1),self.cap)
            for i,page in enumerate(self.maps[s]):
                lo=i*self.p;n=min(self.p,self.length[s]-lo)
                if n<=0:break
                src=self._planes(self.data[page].reshape(self.group_heads,-1)[l*self.heads:(l+1)*self.heads],self.p)
                for j in (0,1,3):dest[j][:,lo:lo+n,:]=src[j][:,:n,:]
                dest[2][:,lo//256,:,lo%256:lo%256+n]=src[2][:,0,:,:n]
            result.extend(block)
        return result


class MappedMemory:
    """ISA byte/word array facade. Ordinary weights and activations retain their original numpy views."""

    def __init__(self,base,pages,width=1):
        self.base=base;self.pages=pages;self.width=width;self.words=base.view(np.uint32)

    def view(self,dtype):
        if np.dtype(dtype)!=np.uint32:raise ValueError("unsupported ISA word type")
        return MappedMemory(self.base,self.pages,4)

    def _selection(self,key):
        if isinstance(key,slice):
            a,b,step=key.indices(len(self.base)//self.width)
            if step!=1:raise ValueError("unsupported strided virtual slice")
            if b<=a:return None,None
            reg=self.pages.region(a*self.width,b*self.width)
            if reg is None:return None,None
            idx=np.arange(a,b,dtype=np.int64)
        else:
            idx=np.asarray(key,dtype=np.int64)
            if not idx.size:return None,None
            reg=self.pages.region(int(idx.min())*self.width,(int(idx.max())+1)*self.width)
            if reg is None:return None,None
        if self.width==4:idx=idx[...,None]*4+np.arange(4)
        return reg,idx

    def __getitem__(self,key):
        reg,idx=self._selection(key)
        if reg is None:return (self.words if self.width==4 else self.base)[key]
        data=self.pages.access(reg,idx)
        return data.view("<u4").reshape(data.shape[:-1]) if self.width==4 else data

    def __setitem__(self,key,value):
        reg,idx=self._selection(key)
        if reg is None:
            (self.words if self.width==4 else self.base)[key]=value
        else:
            if self.width==4:
                value=np.broadcast_to(np.asarray(value,dtype="<u4"),idx.shape[:-1]).copy().reshape(-1).view(np.uint8).reshape(idx.shape)
            self.pages.access(reg,idx,value)

    def matrix_rows(self,sa,n,k,b,stride):
        reg=self.pages.region(sa,sa+(n-1)*stride+k*b)
        if reg is None:return np.lib.stride_tricks.as_strided(self.base[sa:],(n,k,b),(stride,b,1))
        addresses=sa+np.arange(n)[:,None,None]*stride+np.arange(k)[None,:,None]*b+np.arange(b)
        return self.pages.access(reg,addresses)
