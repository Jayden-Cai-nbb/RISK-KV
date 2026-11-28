"""Audit the same-image W1 tile pair down to executed MM shapes, native events and original checkpoints."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import struct
from types import SimpleNamespace
from zipfile import ZipFile
from common import ROOT,read,save,sha
from rtl_report import add,receipt,write_csv
from w1_prefill import STAGES,check_matrix_stream,differences,events,reference_logits,summarize,unchanged_baseline
from w1_report import collect_run,log_events,workflow_timeline
from w1_rtl import NPU_FIELDS,check

BASE=ROOT/"evidence/v2/w1-restore-ablation"
NATIVE=ROOT/"evidence/v2/w1-runtime/raw.zip"


def forecast_full():
    """Extrapolate the first-eight experiment before reading either wide full-workflow result."""
    old=ROOT/"evidence/v2/w1-prefill";pilot=ROOT/"evidence/v2/prefill-tile/summary.json"
    r=read(old/"summary.json")["runs"]["qd16"];measured=read(pilot)["runs"]
    with (old/"commands.csv").open(encoding="utf8",newline="") as f:
        rows=[x for x in csv.DictReader(f) if x["run"]=="qd16"]
    def eligible(c):return c["op"]=="prefill" and c["count"]=="4" and not c["token"]
    gaps=eligible_cycles=pairs=0;i=0
    while i+1<len(rows):
        a,b=rows[i:i+2]
        if eligible(a) and eligible(b) and (a["call"],a["slot"],a["generation"],int(a["position"])+4)==(
                b["call"],b["slot"],b["generation"],int(b["position"])):
            eligible_cycles+=int(a["available"])-int(a["accepted"])+int(b["available"])-int(b["accepted"])
            gaps+=int(b["accepted"])-int(a["available"]);pairs+=1;i+=1
        i+=1
    check(pairs==30,"Changed tile eligibility")
    a,b=measured["tile4"],measured["tile8"]
    base=r["jct"]["device_cycles"]
    saved=a["prefill_service_cycles"]-b["prefill_service_cycles"]
    return dict(scope="same-W1 prospective tile extrapolation; calibration is its first eight tokens",
        hypotheses=dict(constant_saving_per_merge=base-gaps-pairs*saved,
                        constant_service_ratio=base-gaps-eligible_cycles*saved/a["prefill_service_cycles"]),
        predicted_native_read_bytes=r["native_read_bytes"]-pairs*(a["prefill_read_bytes"]-b["prefill_read_bytes"]),
        predicted_prefill_matrix_operand_bytes=r["stages"]["prefill"]["mxu_matrix_operand_bytes"]-
            pairs*(a["prefill_weight_payload"]-b["prefill_weight_payload"]),
        baseline_device_cycles=base,merged_pairs=pairs,removed_gaps=gaps,eligible_service_cycles=eligible_cycles,
        pilot_sha256=sha(pilot),baseline_sha256=sha(old/"summary.json"))


def forecast_error(measurement):
    path=ROOT/"evidence/v2/prefill-tile/full-w1-forecast.json"
    pred=read(path);check(pred==forecast_full(),"Frozen W1 projection or its training input changed")
    actual=measurement["jct"]["device_cycles"]
    return dict(forecast_sha256=sha(path),observed_device_cycles=actual,
        error_percent={k:100*(v-actual)/actual for k,v in pred["hypotheses"].items()},
        native_read_error_bytes=pred["predicted_native_read_bytes"]-measurement["native_read_bytes"],
        prefill_matrix_payload_error_bytes=pred["predicted_prefill_matrix_operand_bytes"]-
            measurement["stages"]["prefill"]["mxu_matrix_operand_bytes"])


def matrix_issues(code):
    words=list(struct.iter_unpack("<8I",code));loops=[i for i,w in enumerate(words) if w[0]&255==4]
    check(len(loops)==1 and words[-1][0]&255==1 and words[-1][0]>>24==0,"Unrecognized control flow")
    start=loops[0];inst=words[start];repeat=inst[2];end=start+inst[1]
    check(((inst[0]>>8)&15)==0 and repeat==28 and start<end<len(words)-1,"Register-dependent or malformed layer loop")
    for i,w in enumerate(words):
        op=w[0]&255
        check(op in (1,2,3,4,5,6,16,17,32,33,34,48,64),"Unsupported event-dependent kernel")
        if op!=32:continue
        n=w[4]&65535;k=(w[4]>>16)&255;m=(w[6]>>16)&255
        check(n and k and m and (w[0]>>28)&3==0,"Non-INT8 MM")
        yield w,repeat if start<i<=end else 1,n,k,m


def matrix_work(code):
    macs=adv=0
    for _,count,n,k,m in matrix_issues(code):
        macs+=count*n*k*128*m
        adv+=count*n*k*((m+3)//4)
    return macs,adv


def work(rows,program):
    signatures=[];macs=0
    for r in rows:
        if r["op"] in ("prefill","decode"):
            m,a=program(r["program"]);check(a==r["mxu_advances"],"Static issued MXU work differs from actual RTL advances")
            macs+=m;r["issued_int8_macs"]=m
            signatures.extend((r["call"],r["slot"],r["generation"],r["op"],r["position"]+i) for i in range(r["count"]))
        else:
            signatures.append((r["call"],r["slot"],r["generation"],r["op"],r["position"],r["count"]));r["issued_int8_macs"]=0
    return signatures,macs


def stage_traffic(stages,rows):
    for name,s in stages.items():
        commands=[c for c in rows if c["op"]==name]
        macs=sum(c["issued_int8_macs"] for c in commands)
        writes=64*sum(c["native_write_beats"] for c in commands)
        total=s["native_read_bytes"]+writes
        s.update(issued_int8_macs=macs,native_write_beat_bytes=writes,
                 macs_per_native_byte=macs/total if total else 0,
                 macs_per_service_cycle=macs/s["cycles"] if s["cycles"] else 0)


def collect(a):
    from tile_report import verify_width_proof
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);union=a.fixture;prepared=read(union/"summary.json")
    check("inductive_lifecycle" in verify_width_proof(a.wide_proof),"Wide owner lacks its retirement proof")
    old=read(BASE/"summary.json");check(sha(BASE/"raw.zip")==old["artifacts"]["raw.zip"],"Wrong W1 baseline")
    with ZipFile(BASE/"raw.zip") as z:
        original=json.loads(z.read("runs/7440-auto/summary.json"));old_events=events(z.read("runs/7440-auto/events.log"))
        known=reference_logits(z,original)
    independent={r["id"]:r for r in read(ROOT/"evidence/v2/first-round/measurements.json")["prefix_trial"]["cold"]}
    token_text={v:k for k,v in read(a.tokenizer)["model"]["vocab"].items() if k.isascii()}
    result={};all_rows=[];signatures=[];snapshots=[];ram=[];programs={}
    def cost(h):
        if h not in programs:
            body=(union/"programs"/(h+".bin")).read_bytes();check(hashlib.sha256(body).hexdigest()==h,"Bad native program")
            programs[h]=matrix_work(body)
        return programs[h]
    with ZipFile(out/"raw.zip","x") as z:
        b=receipt(z,"rtl",a.build);fw=receipt(z,"firmware",a.firmware);mapping=receipt(z,"weights",a.regions)
        comp=receipt(z,"compiler",a.compiler);receipt(z,"union",union)
        paired=read(union/"paired-plan.json")
        check(prepared["status"]=="passed" and b["max_prefill_rows"]==8 and b["native_queue_depth"]==16 and
              sha(a.build/"obj/Vtb_w1_runtime")==b["executable_sha256"] and comp["plan_sha256"]==sha(union/"paired-plan.json") and
              comp["verified_eight_row_binaries"]==len(paired["merged"])==30 and sha(union/"dram_0.bin")==prepared["shared_image_sha256"],
              "Wrong image, elaborated limit or compiler receipt")
        for f in ("paired-plan.json","arena.json"):add(z,"union/"+f,(union/f).read_bytes())
        for h in sorted({t["program"] for t in paired["merged"]}):add(z,"wide/"+h+".bin",(union/"programs"/(h+".bin")).read_bytes())
        for name,d in (("tile4",a.tile4),("tile8",a.tile8)):
            folder=union/name;fi=receipt(z,"fixture/"+name,folder);job=read(d/"summary.json")
            check(fi["shared_image_sha256"]==job["native_image_sha256"]==prepared["shared_image_sha256"] and
                  job["seed"]==7440 and job["stall_percent"]==10 and job["restore_path"]=="auto" and not job["inject_cancel"] and
                  job["weight_map_sha256"]==mapping["map_sha256"] and sha(a.tokenizer)==fi["model"]["files"]["tokenizer.json"],"Unmatched W1")
            for f in ("commands.json","calls.json"):add(z,"fixture/"+name+"/"+f,(folder/"restore"/f).read_bytes())
            info,rows=collect_run(SimpleNamespace(build=a.build,fixture=folder),z,d,fi,fw,b,independent,token_text,
                                 run_id=name,reference_logits=known)
            raw=log_events(d/"simulation.log");tmem,=[l for l in (d/"simulation.log").read_text().splitlines() if l.startswith("TMEMSTAT ")]
            add(z,"runs/"+name+"/tmem.log",tmem.encode())
            if name=="tile4":unchanged_baseline(raw,old_events)
            stages=summarize(raw,job,rows,tmem);check_matrix_stream(rows,mapping,fi["model"]["files"]["config.json"])
            signature,macs=work(rows,cost);signatures.append(signature)
            stage_traffic(stages,rows)
            snapshots.append([(c.get("logits_sha256"),c.get("valid_kv_sha256"),c["slot_sha256"]) for c in job["commands"] if "slot_sha256" in c])
            ram.append((d/"runtime/firmware.hex").read_bytes().splitlines()[:0x8000//4])
            result[name]=dict(**info,stages=stages,issued_int8_macs=macs,firmware=job["firmware_profile"])
            all_rows+=rows
        check(signatures[0]==signatures[1] and snapshots[0]==snapshots[1] and len(snapshots[0])==9 and ram[0]==ram[1] and
              result["tile4"]["issued_int8_macs"]==result["tile8"]["issued_int8_macs"],"Changed mathematical work, firmware or state")
    write_csv(out/"commands.csv",all_rows)
    summary=dict(status="passed",scope="paired full W1 RTL; same hardware, model, image, plain firmware and exact restoration",
        shared_image_sha256=prepared["shared_image_sha256"],firmware_sha256=fw["firmware_sha256"],runs=result,
        paired=differences(result["tile4"],result["tile8"]),forecast_error=forecast_error(result["tile8"]),
        original_programs_sha256=sha(NATIVE),wide_proof_sha256=sha(a.wide_proof),
        artifacts={n:sha(out/n) for n in ("commands.csv","raw.zip")})
    save(out/"summary.json",summary);print(summary["paired"])


def verify(out):
    r=read(out/"summary.json");check(all(sha(out/n)==h for n,h in r["artifacts"].items()) and sha(NATIVE)==r["original_programs_sha256"] and
        sha(ROOT/"evidence/v2/prefill-tile/wide-formal.zip")==r["wide_proof_sha256"],"Changed tile evidence")
    with (out/"commands.csv").open(encoding="utf8",newline="") as f:csvrows=list(csv.DictReader(f))
    signatures=[];states=[]
    def checkpoint_values(job):
        return [(c["op"],c["call"],c["slot"],c["gen"],c["position"],c["count"],c.get("token"),
                 c.get("logits_sha256"),c.get("valid_kv_sha256"),tuple(c["slot_sha256"]))
                for c in job["commands"] if "slot_sha256" in c]
    with ZipFile(BASE/"raw.zip") as ref:
        gold=checkpoint_values(json.loads(ref.read("runs/7440-auto/summary.json")))
        baseline_events=events(ref.read("runs/7440-auto/events.log"))
    with ZipFile(out/"raw.zip") as z,ZipFile(NATIVE) as old:
        costs={}
        def cost(h):
            if h not in costs:
                path="wide/"+h+".bin";buf=z.read(path) if path in z.namelist() else old.read("fixture/programs/"+h+".bin")
                check(hashlib.sha256(buf).hexdigest()==h,"Changed archived program");costs[h]=matrix_work(buf)
            return costs[h]
        for name in ("tile4","tile8"):
            prefix=f"runs/{name}/";job=json.loads(z.read(prefix+"summary.json"));plan=json.loads(z.read(f"fixture/{name}/commands.json"))
            raw=events(z.read(prefix+"events.log"));record=r["runs"][name]
            if name=="tile4":unchanged_baseline(raw,baseline_events)
            check(job["firmware_sha256"]==r["firmware_sha256"] and job["native_image_sha256"]==r["shared_image_sha256"]
                  and checkpoint_values(job)==gold,"Changed executable firmware, native image or independent numerical checkpoint")
            rows=[]
            for p,c,row in zip(plan,job["commands"],[x for x in csvrows if x["run"]==name],strict=True):
                stage=(("decode" if p.get("decode") else "prefill") if p["op"]=="compute" else p["op"])
                d=dict(tag=c["tag"],op=stage,call=c["call"],slot=c["slot"],generation=c["gen"],position=c["position"],
                       count=c["count"],program=c.get("program"),token=c.get("token"),accepted=c["accepted"],available=c["available"],
                       consumed=c["consumed"],native_read_beats=c["native_read_beats"],native_write_beats=c["native_write_beats"])
                check(d["tag"]==int(row["tag"])==p["tag"] and d["count"]==int(row["count"])==p["count"] and
                      (d["program"] or "")==row["program"] and d["op"]==row["op"],"Wrong CSV schedule")
                rows.append(d)
            stages=summarize(raw,job,rows,z.read(prefix+"tmem.log").decode())
            sig,macs=work(rows,cost);signatures.append(sig)
            stage_traffic(stages,rows)
            for c,row in zip(rows,[x for x in csvrows if x["run"]==name],strict=True):
                check(all(c[k]==int(row[k]) for k in (*NPU_FIELDS,"issued_int8_macs")),"Wrong raw compute measurements")
            pmu,=[v for k,v in raw if k=="W1_PMU"];first=next(v[-1] for k,v in raw if k=="W1_ACCEPT")
            cq=[v for k,v in raw if k=="W1_CQ"][-1]
            calls=json.loads(z.read(f"fixture/{name}/calls.json"))
            check(workflow_timeline(raw,calls,rows,job)==record["calls"],"Changed actual dependencies or workflow timeline")
            check(cq[6]-first==pmu[0]==record["jct"]["device_cycles"] and stages==record["stages"] and
                  stages["prefill"]["rows"]==250 and stages["decode"]["rows"]==3 and record["restored_tokens"]==63 and
                  record["token_ids"]==[24,151645]*3 and record["issued_int8_macs"]==macs and
                  record["firmware"]==job["firmware_profile"] and hashlib.sha256(z.read(prefix+"firmware.hex")).hexdigest()==record["deployed_hex_sha256"],
                  "Incorrect workload or counters")
            states.append([c["slot_sha256"] for c in job["commands"] if "slot_sha256" in c])
    check(len(csvrows)==114 and states[0]==states[1] and signatures[0]==signatures[1] and
          r["runs"]["tile4"]["issued_int8_macs"]==r["runs"]["tile8"]["issued_int8_macs"] and
          r["paired"]==differences(r["runs"]["tile4"],r["runs"]["tile8"]) and r["forecast_error"]==forecast_error(r["runs"]["tile8"]),
          "Changed paired workload or forecast evaluation")
    return r["paired"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify");p0=s.add_parser("forecast")
    for n in ("build","fixture","firmware","regions","compiler","tokenizer","tile4","tile8","output"):c.add_argument("--"+n,type=Path,required=True)
    c.add_argument("--wide-proof",type=Path,default=ROOT/"evidence/v2/prefill-tile/wide-formal.zip")
    v.add_argument("--evidence",type=Path,required=True);p0.add_argument("--output",type=Path,required=True);a=p.parse_args()
    if a.action=="forecast":
        check(not a.output.exists(),"Keep the frozen forecast")
        r=forecast_full();save(a.output,r);print(r)
    elif a.action=="collect":collect(a)
    else:print(verify(a.evidence))
