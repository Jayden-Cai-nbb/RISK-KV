"""Recheck first-eight W1 tile numerics, weight work, native counters and the shared ninth-token witness."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile
from common import read,save,sha
from rtl_report import add,receipt
from w1_rtl import check


def calculate(z):
    golden=json.loads(z.read("fixture/golden.json"));arms=golden["arms"];res={}
    for name in ("tile4","tile8"):
        info=json.loads(z.read(name+"/summary.json"));plan=arms[name];rows=info["events"]
        raw=[list(map(int,l.split()[1:])) for l in z.read(name+"/events.log").decode().splitlines() if l.startswith("N0_CHECK")]
        check(len(plan)==len(rows)==len(raw) and len(plan)==(3 if name=="tile4" else 2),"Different tile plan")
        for i,(p,c,event) in enumerate(zip(plan,rows,raw,strict=True)):
            check(event[0]==i and p["program_sha256"]==c["program_sha256"] and p["kv_sha256"]==c["kv_sha256"] and
                  p["kv_sha256"]==golden["checkpoints"][str(p["position"]+len(p["input_ids"]))]["kv_sha256"] and
                  [c["accepted_cycle"],c["launch_cycle"],c["completion_cycle"],c["retired_read_beats"],
                   c["retired_write_beats"],c["strobed_write_bytes"]]==[event[j] for j in (1,3,4,6,7,8)],
                  "Changed native checkpoint or counters")
        check(sum(len(p["input_ids"]) for p in plan[:-1])==8 and len(plan[-1]["input_ids"])==1 and
              rows[-1]["logits_sha256"]==hashlib.sha256(z.read("numeric/logits.f32le")).hexdigest(),"Incorrect common witness")
        pref=rows[:-1]
        res[name]=dict(prefill_service_cycles=sum(c["completion_cycle"]-c["accepted_cycle"] for c in pref),
            prefill_first_to_last_cq=pref[-1]["completion_cycle"]-pref[0]["accepted_cycle"],
            cycles_with_witness=rows[-1]["completion_cycle"]-rows[0]["accepted_cycle"],
            prefill_read_bytes=64*sum(c["retired_read_beats"] for c in pref),
            prefill_write_bytes=64*sum(c["retired_write_beats"] for c in pref),
            prefill_weight_payload=sum(p["matrix_operand_bytes"] for p in plan[:-1]),
            prefill_int8_macs=sum(p["int8_macs"] for p in plan[:-1]),token=plan[-1]["output_id"])
    a,b=res["tile4"],res["tile8"]
    check(a["prefill_int8_macs"]==b["prefill_int8_macs"] and a["prefill_write_bytes"]==b["prefill_write_bytes"] and
          arms["tile4"][-1]["program_sha256"]==arms["tile8"][-1]["program_sha256"] and a["token"]==b["token"],
          "Changed work, write traffic or common decode")
    return res


def verify(out):
    r=read(out/"summary.json");check(sha(out/"raw.zip")==r["raw_sha256"],"Changed wide-tile archive")
    with ZipFile(out/"raw.zip") as z:check(calculate(z)==r["runs"],"Wrong wide-tile result")
    return r["runs"]


def verify_width_proof(path):
    with ZipFile(path) as z:
        info=json.loads(z.read("summary.json"))
        check(info["status"]=="passed" and info["max_prefill_rows"]==8 and
              hashlib.sha256(z.read("model.v")).hexdigest()==info["model_sha256"],"Wrong formal geometry or netlist")
        for proof in info["checks"]:
            prop=proof["property"];script=z.read(prop+".ys");log=z.read(prop+".log")
            marker=b"Induction step proven: SUCCESS!" if proof["method"]=="temporal induction" else b"SAT proof finished - no model found"
            check(hashlib.sha256(script).hexdigest()==proof["script_sha256"] and hashlib.sha256(log).hexdigest()==proof["log_sha256"]
                  and marker in log and b"chparam -set MAX_ROWS 8" in script,"Missing proof "+prop)
        for name,key in (("recovery","recovery_witness_sha256"),("wide_accept","maximum_rows_witness_sha256")):
            check(hashlib.sha256(z.read(name+".vcd")).hexdigest()==info[key] and b"SAT solving finished - model found" in z.read(name+".log"),
                  "Missing reachable lifecycle or eight-row witness")
        return [p["property"] for p in info["checks"]]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for n in ("build","fixture","tile4","tile8","output"):c.add_argument("--"+n,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
        with ZipFile(out/"raw.zip","x") as z:
            b=receipt(z,"build",a.build);fixture=receipt(z,"fixture",a.fixture)
            check(sha(a.fixture/"dram_0.bin")==fixture["native_sha256"] and sha(a.fixture/"golden.json")==fixture["golden_sha256"],
                  "Changed common native data")
            add(z,"fixture/golden.json",(a.fixture/"golden.json").read_bytes())
            for name in ("tile4","tile8"):
                run=getattr(a,name);job=receipt(z,name,run)
                check(job["build_sha256"]==sha(a.build/"summary.json") and job["golden_sha256"]==fixture["golden_sha256"] and
                      job["fixture_sha256"]==sha(a.fixture/name/"summary.json") and job["executable_sha256"]==b["executable_sha256"],
                      "Unpaired tile variants")
                n=len(job["events"])-1;lg=run/"runtime"/f"logits-{n}.bin"
                check(sha(lg)==job["events"][-1]["logits_sha256"],"Changed full logits")
                if name=="tile4":add(z,"numeric/logits.f32le",lg.read_bytes())
                text="\n".join(l for l in (run/"simulation.log").read_text().splitlines() if l.startswith(("N0_CHECK ","N0_RTL_PASS ")))
                add(z,name+"/events.log",text.encode())
                add(z,name+"/commands.txt",(a.fixture/name/"commands.txt").read_bytes())
        with ZipFile(out/"raw.zip") as z:runs=calculate(z)
        save(out/"summary.json",dict(status="passed",scope="L2 first eight W1 input tokens, common ninth-token numerical witness",
                                     runs=runs,raw_sha256=sha(out/"raw.zip")));print(runs)
    else:print(verify(a.evidence))
