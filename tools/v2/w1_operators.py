"""Attribute the issued W1 INT8 MM shapes to immutable weights and the two KV slots."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZipFile

from common import MODEL, ROOT, read, save, sha
from w1_rtl import check
from w1_tile_report import NATIVE, matrix_issues


def regions():
    baseline=ROOT/"evidence/v2/w1-prefill"
    check(sha(baseline/"raw.zip")==read(baseline/"summary.json")["artifacts"]["raw.zip"],"Changed address map")
    with ZipFile(baseline/"raw.zip") as z:
        data=z.read("weights/weights.txt")
        check(hashlib.sha256(data).hexdigest()==json.loads(z.read("weights/summary.json"))["map_sha256"],"Wrong weight map")
    with ZipFile(NATIVE) as z:
        layout=json.loads(z.read("fixture/layout.json"))
    rows=[tuple(int(x,16) for x in line.split()) for line in data.splitlines()[1:]]
    weights=[(at,size) for at,size,kind in rows if kind==1]
    start=layout["scratch_end"];stride=layout["stride"];layers=layout["layers"]
    first=[(at,size) for at,size in weights if start<=at<start+stride]
    c=read(MODEL/"config.json");h=c["hidden_size"];ff=c["intermediate_size"]
    q=c["num_attention_heads"]*c["head_dim"];kv=c["num_key_value_heads"]*c["head_dim"]
    check([n for _,n in first[:6]]==[q*h,kv*h,kv*h,h*q,ff*h,ff*h] and sum(n for _,n in first[6:])==ff*h,
          "Projection sizes differ from the deployed Qwen layout")
    head=(start+layers*stride,h*c["vocab_size"])
    check(weights==[(at+l*stride,n) for l in range(layers) for at,n in first]+[head],
          "Layer ranges or output head differ from the physical weight map")
    names=("q","k","v","o","gate","up")
    ranges=[(at,at+n,names[i] if i<6 else "down",None) for i,(at,n) in enumerate(first)]
    ranges.append((head[0],head[0]+head[1],"lm_head",None))
    head_bytes=layout["layer_bytes"]//layout["kv_heads"]
    cap=layout["capacity"];dim=layout["head_dim"]
    check(head_bytes==cap*(2*dim+8),"Unexpected KV planes")
    for slot,parts in enumerate(layout["slots"]):
        for layer,(base,n) in enumerate(parts):
            check((base,n)==(parts[0][0]+layer*stride,layout["layer_bytes"]),"Nonuniform KV layout")
        for i in range(layout["kv_heads"]):
            key=parts[0][0]+i*head_bytes;value=key+cap*(dim+4)
            ranges.extend(((key,key+cap*dim,"qk",slot),(value,value+cap*dim,"pv",slot)))
    ranges.sort()
    check(all(a[1]<=b[0] for a,b in zip(ranges,ranges[1:])),"Overlapping MM operands")
    return ranges,stride


def kernel(code,slot,ranges,starts,stride):
    # Each layer loop increases register 1 by one archived layer stride.
    words=list(struct.iter_unpack("<8I",code))
    loop=next(i for i,w in enumerate(words) if w[0]&255==4)
    end=loop+words[loop][1]
    def changes_base(w):
        return (w[0]&255) in (2,3,6) and ((w[0]>>20)&15)==1
    setup=[w for w in words[:loop] if changes_base(w)]
    check(words[end][:2]==(0x100103,stride) and setup and setup[-1][:2]==(0x100002,0) and
          not any(changes_base(w) for w in words[loop+1:end]),
          "Unsupported address-register updates inside layer loop")
    result=defaultdict(Counter)
    for w,repeat,n,k,m in matrix_issues(code):
        at=w[1];index=bisect_right(starts,at)-1
        check(index>=0,"MM operand below region table")
        begin,end,op,owner=ranges[index]
        check(begin<=at and at+(n-1)*w[5]+128*k<=end and owner in (None,slot) and
              (w[0]>>8)&15==int(repeat==28) and ((repeat==1)==(op=="lm_head")),"MM outside its layer, slot or weight extent")
        acc=result[op]
        acc["mm_instructions"]+=1
        acc["int8_macs"]+=n*k*128*m
        acc["mxu_advances"]+=n*k*((m+3)//4)
        acc["streamed_operand_bytes"]+=n*k*128
    return result


def profile(folder,detail=None):
    summary=read(folder/"summary.json")
    check(all(sha(folder/n)==h for n,h in summary["artifacts"].items()) and sha(NATIVE)==summary["original_programs_sha256"],"Changed W1 pair")
    ranges,stride=regions();starts=[r[0] for r in ranges];cache={}
    total=defaultdict(Counter)
    with (folder/"commands.csv").open(encoding="utf8",newline="") as f,ZipFile(folder/"raw.zip") as wide,ZipFile(NATIVE) as old:
        for c in csv.DictReader(f):
            stage=c["op"]
            if stage not in ("prefill","decode"):continue
            h=c["program"];slot=int(c["slot"]);key=(h,slot)
            if key not in cache:
                member="wide/"+h+".bin"
                code=wide.read(member) if member in wide.namelist() else old.read("fixture/programs/"+h+".bin")
                check(hashlib.sha256(code).hexdigest()==h,"Changed kernel")
                cache[key]=kernel(code,slot,ranges,starts,stride)
            observed=Counter()
            for op,one in cache[key].items():
                # The head is outside the repeating transformer body.
                for layer in ([-1] if op=="lm_head" else range(28)):
                    total[c["run"],stage,op].update(one)
                    observed.update(one)
                    if op not in ("qk","pv"):observed["weight_payload"]+=one["streamed_operand_bytes"]
                    if detail is not None:
                        detail.writerow([c["run"],c["tag"],stage,layer,op,one["mm_instructions"],one["int8_macs"],
                                         one["mxu_advances"],one["streamed_operand_bytes"]])
            check(observed["int8_macs"]==int(c["issued_int8_macs"]) and observed["mxu_advances"]==int(c["mxu_advances"]) and
                  observed["weight_payload"]==128*int(c["mxu_matrix_chunks"]) and
                  observed["streamed_operand_bytes"]-observed["weight_payload"]==128*int(c["mxu_other_chunks"]),
                  "Operator accounting differs from the executed tile")
    def arithmetic(run):
        return {(stage,op):(v["int8_macs"],v["mxu_advances"]) for (arm,stage,op),v in total.items() if arm==run}
    check(arithmetic("tile4")==arithmetic("tile8") and bool(arithmetic("tile4")),"Paired per-operator arithmetic changed")
    return dict(scope="issued INT8 MM operands; per-tile sums checked against RTL MXU advances, weight and KV chunks",
                w1_summary_sha256=sha(folder/"summary.json"),rows=[dict(run=r,stage=s,operator=op,**counts)
                for (r,s,op),counts in sorted(total.items())])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--evidence",type=Path,required=True)
    p.add_argument("--detail",type=Path,help="Optional per-command, per-layer CSV; layer -1 is the output head")
    opts=p.add_mutually_exclusive_group(required=True)
    opts.add_argument("--output",type=Path)
    opts.add_argument("--verify",type=Path)
    args=p.parse_args()
    if args.detail:
        with args.detail.open("x",encoding="utf8",newline="") as stream:
            writer=csv.writer(stream);writer.writerow(["run","tag","stage","layer","operator","mm_instructions","int8_macs","mxu_advances","streamed_operand_bytes"])
            result=profile(args.evidence,writer)
    else:result=profile(args.evidence)
    if args.output:
        check(not args.output.exists(),"Keep existing operator data")
        save(args.output,result)
    else:check(result==read(args.verify),"Changed per-operator result")
    print(len(result["rows"]),"operator groups")
