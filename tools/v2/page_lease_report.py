"""Verify frame ownership, extent overlaps, delayed retirement and matched VU440 cost."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile

from common import ROOT,read,save,sha
from rtl_report import add,numeric_log,receipt
from w1_prefill import routed_pair
from w1_rtl import check


def audit(z,out):
    entry=lambda k:json.loads(z.read(k+"/summary.json"))
    early=read(out/"stores.json")
    check(early["raw_sha256"]==sha(out/"stores-raw.zip"),"Changed original physical writeback data")
    with ZipFile(out/"stores-raw.zip") as ref:
        prior=json.loads(ref.read("shared/rtl/summary.json"))
        gold=json.loads(ref.read("shared/software/summary.json"))
    writer=entry("writer");run=entry("replay");fault=entry("fault");protocol=entry("protocol")
    check(writer["lease_check"] and run["build_sha256"]==fault["build_sha256"]==writer["original_summary_sha256"] and
          run["trace_sha256"]==prior["trace_sha256"] and run["gold_sha256"]==gold["original_summary_sha256"] and
          run["map_sha256"]==prior["map_sha256"] and run["counts"]==prior["counts"] and run["frame_hashes"]==gold["frame_hashes"],
          "Different field accesses, page contents or service timing with the owner check")
    keys=("virtual_writes","cycles","validation_reads","verification_reads","physical_writes","strobed_bytes")
    words=z.read("replay/events.log").decode().split()
    check(words[0]=="PAGED_WRITE_PASS" and dict(zip(keys,map(int,words[1:]),strict=True))==run["counts"],"Physical counters differ")
    check(z.read("fault/events.log").decode().split()==["PAGED_WRITE_FAULT_PASS","127","1","4"] and fault["fault_window"]==[127,1,4],
          "Premature retirement in actual private-tail write")
    markers=z.read("protocol/events.log").decode().splitlines()
    check(protocol["lease_check"] and markers==["NATIVE_FAST_READ_PASS 1 1 4","NATIVE_PAGE_LEASE_PASS 3 4 127 0",
          "NATIVE_KV_PAGER_PASS 1 1 1 4 127"] and z.read("extent/events.log").decode().split()==["EXTENT_LEASE_PASS","7","3"],
          "Incorrect mapped reference ownership, release or extent intersection")
    for f in ("rtl/v2/rkv_paged_reader.sv","rtl/v2/rkv_native_kv_pager.sv"):
        check(hashlib.sha256(z.read(f)).hexdigest()==protocol["rtl_sources"][f] and
              entry("ooc/on")["sources"][f]==protocol["rtl_sources"][f],"Different synthesized and tested owner logic")
    check(protocol["rtl_sources"]["rtl/v2/rkv_paged_reader.sv"]==writer["rtl_sources"]["rtl/v2/rkv_paged_reader.sv"]==
          protocol["extent"]["rtl_sources"]["rtl/v2/rkv_paged_reader.sv"],"Different physical page table")
    pair=routed_pair(z,(("off","pager16fast"),("on","pager16lease")))
    for label,bit in (("off","0"),("on","1")):
        bind=z.read("ooc/"+label+"/bind.log").decode().splitlines()
        line,=[s for s in bind if "Parameter LEASE_CHECK bound to:" in s]
        check(int(line.split("b")[-1].strip(),2)==int(bit),"Incorrect elaborated lease setting")
    first=z.read("first/vivado.log").decode(errors="replace")
    check(entry("first")["status"]=="failed" and "couldn't read file" in first and "realtime" in first and
          "Vivado Synthesis failed" in first,"Lost the first host-tool failure")
    return dict(max_observed_references=3,rejected_page_installs=4,held_write_cycles=127,references_after_final_release=0,
                extent_accepted=7,extent_rejected=3,counts=run["counts"],frame_hashes=run["frame_hashes"],ooc=pair)


def collect(a):
    out=a.output
    with ZipFile(out/"leases-raw.zip","x") as z:
        for k,f in (("writer",a.build),("replay",a.run),("fault",a.fault),("protocol",a.protocol)):receipt(z,k,f)
        for name,folder,prefix in (("replay",a.run,"PAGED_WRITE_PASS "),("fault",a.fault,"PAGED_WRITE_FAULT_PASS "),
                                  ("protocol",a.protocol,"NATIVE_")):
            numeric_log(z,name+"/events.log",folder/"simulation.log",(prefix,))
        numeric_log(z,"extent/events.log",a.protocol/"extent/events.log",("EXTENT_LEASE_PASS ",))
        for f in ("rtl/v2/rkv_paged_reader.sv","rtl/v2/rkv_native_kv_pager.sv"):add(z,f,(ROOT/f).read_bytes())
        for label,folder in (("off",a.off),("on",a.on)):
            prefix="ooc/"+label+"/";r=receipt(z,prefix[:-1],folder,"routed")
            check(sha(folder/"routed.dcp")==r["checkpoint_sha256"],"Changed routed physical checkpoint")
            for f in (*r["reports"],"metrics.tsv"):add(z,prefix+f,(folder/f).read_bytes())
            lines=(folder/"vivado.log").read_text(errors="replace").splitlines()
            start=next(i for i,l in enumerate(lines) if "synthesizing module 'rkv_native_kv_pager'" in l)
            end=next(i for i in range(start+1,len(lines)) if "synthesizing module " in lines[i])
            add(z,prefix+"bind.log",("\n".join(lines[start:end])+"\n").encode())
        receipt(z,"first",a.first,"failed");add(z,"first/vivado.log",(a.first/"vivado.log").read_bytes())
    with ZipFile(out/"leases-raw.zip") as z:result=audit(z,out)
    save(out/"leases.json",dict(status="passed",scope="checked physical frame installations, actual stored data and a routed bridge",
                                raw_sha256=sha(out/"leases-raw.zip"),result=result))
    return result


def verify(out):
    rec=read(out/"leases.json");check(rec["raw_sha256"]==sha(out/"leases-raw.zip"),"Changed ownership evidence")
    with ZipFile(out/"leases-raw.zip") as z:result=audit(z,out)
    check(rec["result"]==result,"Different physical frame lease or route");return result


def formal_result(z,out):
    from page_lease_formal import observation
    r=json.loads(z.read("proof/summary.json"))
    with ZipFile(out/"leases-raw.zip") as hw:reader=hw.read("rtl/v2/rkv_paged_reader.sv")
    check(r["status"]=="passed" and r["page_tokens"]==16 and r["sources"]["rtl/v2/rkv_paged_reader.sv"]==hashlib.sha256(reader).hexdigest()
          and z.read("rkv_paged_reader.sv").decode()==observation(reader.decode()),"Formal taps differ from the physically tested table")
    for key,member in (("tb/v2/formal_page_lease.sv","harness.sv"),("tools/v2/page_lease_formal.py","driver.py")):
        check(hashlib.sha256(z.read(member)).hexdigest()==r["sources"][key],"Changed formal harness or driver")
    original=z.read("sv2v-raw.v").decode().splitlines();used=z.read("model.v");changes=0
    check(hashlib.sha256(used).hexdigest()==r["model_sha256"],"Changed solver input circuit")
    for a,b in zip(original,used.decode().splitlines(),strict=True):
        if a==b:continue
        m=re.fullmatch(r"(\s*)always @\(([^()]+)\)(.*)",a)
        check(m and "_sv2v_0" in m[2] and "posedge" not in m[2] and "negedge" not in m[2] and
              b==m[1]+"always @*"+m[3],"Export changed more than a combinational sensitivity list")
        changes+=1
    check(changes==r["combinational_lists"],"Wrong count of converted combinational processes")
    for name,mode,marker in (("exclusive",1,"Induction step proven: SUCCESS!"),("sharing",1,"SAT solving finished - model found"),
                             ("external_lease_only",0,"SAT solving finished - model found")):
        files=r["cases"][name]
        for kind,h in files.items():
            ext="ys" if kind=="script" else kind
            check(hashlib.sha256(z.read(name+"."+ext)).hexdigest()==h,"Changed solver certificate "+name)
        script=z.read(name+".ys").decode();log=z.read(name+".log").decode()
        check(f"chparam -set CHECKED {mode} -set P 16 formal_page_lease" in script and marker in log,"Missing formal result")
        option={"exclusive":"-tempinduct -maxsteps 4 -prove safe 1 -verify","sharing":"-set-at 7 three_readers 1",
                "external_lease_only":"-set-at 7 safe 0"}[name]
        check(option in script and (name=="exclusive" or len(z.read(name+".vcd"))>100),"Missing induction or reachable state")
    check("Insufficient number of array indices for floors" in z.read("first-export.log").decode(),"Missing original frontend failure")
    return dict(contexts=4,virtual_pages_per_context=32,page_tokens=16,property="distinct live aliases cannot carry a write lease",
                method="temporal induction",shared_reference_witness=True,unchecked_counterexample=True,tool_versions=r["versions"])


def formal(a):
    out=a.output;proof=a.proof
    with ZipFile(out/"leases-formal.zip","x") as z:
        r=receipt(z,"proof",proof)
        for f in ("rkv_paged_reader.sv","sv2v-raw.v","model.v"):add(z,f,(proof/f).read_bytes())
        for name,keys in r["cases"].items():
            for kind in keys:
                f=name+"."+("ys" if kind=="script" else kind);add(z,f,(proof/f).read_bytes())
        for key,name in (("tb/v2/formal_page_lease.sv","harness.sv"),("tools/v2/page_lease_formal.py","driver.py")):
            add(z,name,(ROOT/key).read_bytes())
        add(z,"first-export.log",(a.first/"exclusive.log").read_bytes())
    with ZipFile(out/"leases-formal.zip") as z:result=formal_result(z,out)
    save(out/"leases-formal.json",dict(status="proved",raw_sha256=sha(out/"leases-formal.zip"),result=result))
    return result


def verify_formal(out):
    rec=read(out/"leases-formal.json");check(rec["raw_sha256"]==sha(out/"leases-formal.zip"),"Changed page ownership proof")
    with ZipFile(out/"leases-formal.zip") as z:r=formal_result(z,out)
    check(r==rec["result"],"Changed ownership conclusion");return r


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest="action",required=True)
    c=subs.add_parser("collect")
    for k in ("build","run","fault","protocol","off","on","first"):c.add_argument("--"+k,type=Path,required=True)
    f=subs.add_parser("formal")
    for k in ("proof","first"):f.add_argument("--"+k,type=Path,required=True)
    for cmd in (c,f,subs.add_parser("verify"),subs.add_parser("verify-formal")):cmd.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    if a.action in ("formal","verify-formal"):print(formal(a) if a.action=="formal" else verify_formal(a.output))
    else:
        r=collect(a) if a.action=="collect" else verify(a.output)
        print(r["counts"],r["ooc"]["delta"])
