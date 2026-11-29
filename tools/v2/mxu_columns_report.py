"""Audit an eight-column MXU against the executed four-column eight-row W1 programs."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
from zipfile import ZipFile

from common import ROOT,read,save,sha
from mxu_columns import COMPUTE
from rtl_report import add,receipt,write_csv
from w1_prefill import differences,events,reference_logits,summarize,routed_pair
from w1_report import collect_run,log_events,workflow_timeline
from w1_rtl import NPU_FIELDS,check
from w1_tile_report import NATIVE,matrix_issues,stage_traffic

FULL=ROOT/"evidence/v2/w1-prefill-wide"
PILOT=ROOT/"evidence/v2/prefill-tile"


def hardware(original,new,staged):
    key=COMPUTE.relative_to(ROOT).as_posix();after=dict(new["rtl_sources"]);before=dict(original["rtl_sources"])
    known=before.pop(key);actual=after.pop("staged/"+COMPUTE.name)
    original_source=COMPUTE.read_bytes()
    check(sha(COMPUTE)==known and hashlib.sha256(staged).hexdigest()==actual and
          original_source.replace(b".MCOLS(CFG_MCOLS),",b".MCOLS(8),")==staged and before==after and
          original["verilator"]==new["verilator"] and original["cxx"]==new["cxx"] and new["mxu_columns"]==8,
          "Changed hardware outside the physical column binding")


OLD_CONTROL_REV="d2098b41b13ae5fdff5180dde331102a804e546a"
CONTROL_FILES=("tb/v2/tb_w1_runtime.sv","tb/v2/w1_rv32.sv")
CPU="rtl/v2/rkv_v2_rv32.sv"


def archive_controls(z):
    for name in CONTROL_FILES:
        old=subprocess.check_output(["git","-C",str(ROOT),"show",OLD_CONTROL_REV+":"+name])
        add(z,"control/before/"+name,old)
    for name in (*CONTROL_FILES,CPU):add(z,"control/after/"+name,(ROOT/name).read_bytes())


def full_binding(z,original,new,staged):
    # The earlier full W1 build predates the extraction of CPU/RAM into the
    # board wrapper. Check every source in both partitions and the actual PMU tap.
    controls=[]
    for side,build,names in (("before",original,CONTROL_FILES),("after",new,(*CONTROL_FILES,CPU))):
        identities=dict(build["rtl_sources"])
        for f in names:
            check(hashlib.sha256(z.read("control/"+side+"/"+f)).hexdigest()==identities.pop(f),
                  "Unexpected CPU or observer revision "+f)
        controls.append(dict(build,rtl_sources=identities))
    old_tb=z.read("control/before/"+CONTROL_FILES[0])
    check(old_tb.count(b".instructions(processor.cpu.count_instr)")==1 and
          old_tb.replace(b".instructions(processor.cpu.count_instr)",b".instructions(processor.instructions)")==z.read("control/after/"+CONTROL_FILES[0]) and
          b"wire [63:0] instructions=core.cpu.count_instr;" in z.read("control/after/"+CONTROL_FILES[1]),"Changed runtime observer")
    hardware(*controls,staged)


def control_timing(a,b):
    left,right=a["commands"],b["commands"]
    check(len(left)==len(right)==42 and left[0]["accepted"]==right[0]["accepted"],"Different first issue")
    for i,(x,y) in enumerate(zip(left,right,strict=True)):
        check(x["consumed"]-x["available"]==y["consumed"]-y["available"],"Different CQ consumption latency")
        if i:check(x["accepted"]-left[i-1]["consumed"]==y["accepted"]-right[i-1]["consumed"],"Different inter-command firmware timing")
    fa=dict(a["firmware_profile"]);fb=dict(b["firmware_profile"])
    wait=fa.pop("status_wait_cycles")-fb.pop("status_wait_cycles")
    saving=a["jct"]["device_cycles"]-b["jct"]["device_cycles"]
    services=sum((x["available"]-x["accepted"])-(y["available"]-y["accepted"]) for x,y in zip(left,right))
    check(fa==fb and wait==saving==services,"CPU activity or time outside native command service explains part of the difference")
    return dict(commands=42,matched_consume_intervals=42,matched_inter_command_intervals=41,
                first_accept=left[0]["accepted"],instructions=fa["instructions"],mmio_transfers=fa["mmio_transfers"],
                status_wait_cycles_saved=wait,command_service_cycles_saved=services)


def shapes(code,cols):
    macs=adv=0
    for _,repeat,n,k,m in matrix_issues(code):
        macs+=repeat*n*k*128*m;adv+=repeat*n*k*((m+cols-1)//cols)
    return macs,adv


def full_shape():
    counts={4:0,8:0};macs=n8=0
    with ZipFile(FULL/"raw.zip") as z,ZipFile(NATIVE) as old:
        info=json.loads(z.read("runs/tile8/summary.json"))
        for c in info["commands"]:
            if c["op"]!="compute":continue
            h=c["program"];path="wide/"+h+".bin"
            body=z.read(path) if path in z.namelist() else old.read("fixture/programs/"+h+".bin")
            check(hashlib.sha256(body).hexdigest()==h,"Changed W1 kernel")
            w,a=shapes(body,4);v,b=shapes(body,8)
            check(w==v and a==info["npu_profiles"][str(c["tag"])]["mxu_advances"],"Wrong baseline compute work")
            counts[4]+=a;counts[8]+=b;macs+=w;n8+=int(c["count"]==8)
    return macs,counts,n8


def forecast(z):
    with ZipFile(PILOT/"raw.zip") as prior:
        a=json.loads(prior.read("tile8/summary.json"));orig=json.loads(prior.read("build/summary.json"))
    b=json.loads(z.read("candidate/summary.json"));hw=json.loads(z.read("build/summary.json"))
    hardware(orig,hw,z.read("staged-compute.sv"))
    check(a["status"]==b["status"]=="passed" and all(a[k]==b[k] for k in ("fixture_sha256","golden_sha256","seed","stall_percent",
        "minimum_read_latency","write_notice_lag")),"Unmatched eight-token pilot")
    observations=[]
    for x,y in zip(a["events"],b["events"],strict=True):
        check(all(x.get(k)==y.get(k) for k in ("tag","slot","phase","position","program_sha256","instructions","kv_sha256","logits_sha256","output_id")),
              "Physical column change altered numerical work or results")
        observations.append(dict(c4_cycles=x["completion_cycle"]-x["accepted_cycle"],c8_cycles=y["completion_cycle"]-y["accepted_cycle"],
            c4_read_bytes=64*x["retired_read_beats"],c8_read_bytes=64*y["retired_read_beats"],
            c4_write_bytes=64*x["retired_write_beats"],c8_write_bytes=64*y["retired_write_beats"]))
    h=[int(x) for x in z.read("elaborated-columns.txt").decode().split()]
    check(h==list(range(8)) and len(observations)==2 and a["events"][1]["output_id"]==902,"Missing elaborated columns or common downstream witness")
    r=read(FULL/"summary.json");macs,adv,n8=full_shape();cycle=r["runs"]["tile8"]["jct"]["device_cycles"]
    saving=observations[0]["c4_cycles"]-observations[0]["c8_cycles"]
    check(macs==r["runs"]["tile8"]["issued_int8_macs"] and n8==30,"Wrong end-to-end baseline")
    return dict(scope="same-W1 prospective extrapolation from one eight-token pilot and issued native shapes",pilot=observations,
        baseline_jct=cycle,issued_int8_macs=macs,baseline_advances=adv[4],candidate_advances=adv[8],wide_tiles=n8,
        expected_jct_equal_pilot_saving=cycle-n8*saving,expected_jct_fixed_other_cycles=cycle-(adv[4]-adv[8]),
        pilot_fixture_sha256=a["fixture_sha256"],full_reference_sha256=sha(FULL/"summary.json"))


def freeze(a,out):
    out.mkdir(parents=True,exist_ok=False)
    with ZipFile(out/"pilot-raw.zip","x") as z:
        build=receipt(z,"build",a.build);run=receipt(z,"candidate",a.run)
        check(run["build_sha256"]==sha(a.build/"summary.json") and sha(a.build/"obj/Vtb_n0_rtl")==build["executable_sha256"] and
              sha(a.run/"simulation.log")==run["log_sha256"],"Unverified pilot")
        add(z,"staged-compute.sv",(a.build/"staged"/COMPUTE.name).read_bytes())
        header=(a.build/"obj/Vtb_n0_rtl___024root.h").read_text()
        columns=sorted(set(map(int,re.findall(r"u_mxu__DOT__g_col_end__BRA__(\d+)__KET__",header))))
        add(z,"elaborated-columns.txt"," ".join(map(str,columns)).encode())
        add(z,"candidate/events.log","\n".join(l for l in (a.run/"simulation.log").read_text().splitlines() if l.startswith("N0_CHECK ")).encode())
    with ZipFile(out/"pilot-raw.zip") as z:result=forecast(z)
    save(out/"forecast.json",dict(status="frozen",raw_sha256=sha(out/"pilot-raw.zip"),result=result));return result


def verify_forecast(out):
    r=read(out/"forecast.json");check(sha(out/"pilot-raw.zip")==r["raw_sha256"],"Different column pilot")
    with ZipFile(out/"pilot-raw.zip") as z:result=forecast(z)
    check(result==r["result"],"Changed column forecast");return result


def program_bytes(wide,original,key):
    path="wide/"+key+".bin"
    data=wide.read(path) if path in wide.namelist() else original.read("fixture/programs/"+key+".bin")
    check(hashlib.sha256(data).hexdigest()==key,"Wrong immutable native program")
    return data


def metric_rows(raw,job,issued,tmem,wide,old):
    stages=summarize(raw,job,issued,tmem)
    for row in issued:
        if row["op"] in ("prefill","decode"):
            macs,advance=shapes(program_bytes(wide,old,row["program"]),8)
            check(advance==row["mxu_advances"],"Eight-column issued work does not match RTL")
        else:macs=0
        row["issued_int8_macs"]=macs
    stage_traffic(stages,issued)
    return stages


def efficiency(base,candidate,area):
    metrics={}
    for width,trial in ((4,base),(8,candidate)):
        cycles=trial["jct"]["device_cycles"]
        macs=trial["issued_int8_macs"]
        advances=sum(s.get("mxu_advances",0) for s in trial["stages"].values())
        check(0<macs<=128*width*advances<=128*width*cycles,"MXU utilization exceeds its physical issue capacity")
        p=trial["stages"]["prefill"]
        parts={k:p[k] for k in ("mxu_advances","mxu_chunk_wait","mxu_scale_wait","mxu_drain_wait","other_npu_cycles")}
        parts["service_outside_npu"]=p["cycles"]-p["run_cycles"]
        check(all(v>=0 for v in parts.values()) and sum(parts.values())==p["cycles"],"Prefill cycle partition does not close")
        metrics[str(width)]=dict(macs_per_core_cycle=macs/cycles,wall_mxu_utilization=macs/(128*width*cycles),
            active_column_utilization=macs/(128*width*advances),prefill_cycle_partition=parts,
            prefill_mxu_utilization=p["issued_int8_macs"]/(128*width*p["cycles"]),
            native_read_bytes_per_core_cycle=trial["native_read_bytes"]/cycles,
            arithmetic_intensity=macs/(trial["native_read_bytes"]+trial["native_write_beat_bytes"]))
    a,b=base["jct"]["device_cycles"],candidate["jct"]["device_cycles"]
    lut4,lut8=area["cols4"]["luts"],area["cols8"]["luts"]
    # Compare 1 / (JCT * total LUTs) at a shared clock, treating all non-MXU LUTs as fixed.
    crossover=(b*lut8-a*lut4)/(a-b) if a>b else None
    parts={k:metrics["4"]["prefill_cycle_partition"][k]-metrics["8"]["prefill_cycle_partition"][k]
           for k in metrics["4"]["prefill_cycle_partition"]}
    return dict(columns=metrics,prefill_cycles_saved_by_category=parts,
                common_non_mxu_luts_for_equal_throughput_per_lut=crossover)


def full(a,out):
    frozen=verify_forecast(out)
    known_file=ROOT/"evidence/v2/w1-restore-ablation/raw.zip"
    with ZipFile(known_file) as ref:
        known=reference_logits(ref,json.loads(ref.read("runs/7440-auto/summary.json")))
    independent={r["id"]:r for r in read(ROOT/"evidence/v2/first-round/measurements.json")["prefix_trial"]["cold"]}
    words={v:k for k,v in read(a.tokenizer)["model"]["vocab"].items() if k.isascii()}
    with ZipFile(out/"full-raw.zip","x") as z,ZipFile(FULL/"raw.zip") as wide,ZipFile(NATIVE) as original:
        built=receipt(z,"full-build",a.build);staged=(a.build/"staged"/COMPUTE.name).read_bytes()
        archive_controls(z);full_binding(z,json.loads(wide.read("rtl/summary.json")),built,staged)
        add(z,"staged-compute.sv",staged)
        header=(a.build/"obj/Vtb_w1_runtime___024root.h").read_text()
        cols=sorted(set(map(int,re.findall(r"u_mxu__DOT__g_col_end__BRA__(\d+)__KET__",header))))
        check(cols==list(range(8)) and built["native_queue_depth"]==16 and built["max_prefill_rows"]==8,"Wrong full system")
        add(z,"elaborated-columns.txt",str(cols).encode())
        fw=receipt(z,"firmware",a.firmware);fi=receipt(z,"fixture",a.fixture);job=read(a.run/"summary.json")
        check(sha(a.tokenizer)==fi["model"]["files"]["tokenizer.json"] and sha(a.build/"obj/Vtb_w1_runtime")==built["executable_sha256"],
              "Wrong tokenizer or executable")
        info,rows=collect_run(SimpleNamespace(build=a.build,fixture=a.fixture),z,a.run,fi,fw,built,independent,words,run_id="cols8",reference_logits=known)
        raw=log_events(a.run/"simulation.log")
        tmem,=[l for l in (a.run/"simulation.log").read_text().splitlines() if l.startswith("TMEMSTAT ")]
        add(z,"runs/cols8/tmem.log",tmem.encode())
        stages=metric_rows(raw,job,rows,tmem,wide,original)
        info.update(stages=stages,issued_int8_macs=sum(r["issued_int8_macs"] for r in rows),firmware=job["firmware_profile"])
    write_csv(out/"commands.csv",rows)
    base=read(FULL/"summary.json")["runs"]["tile8"];actual=info["jct"]["device_cycles"]
    r=dict(status="passed",scope="paired unchanged eight-row full W1 program on four/eight physical MXU columns",
           baseline_sha256=sha(FULL/"summary.json"),forecast_sha256=sha(out/"forecast.json"),candidate=info,
           paired=differences(base,info),forecast_error_percent={k:100*(frozen[k]-actual)/actual for k in
               ("expected_jct_equal_pilot_saving","expected_jct_fixed_other_cycles")},
           artifacts={n:sha(out/n) for n in ("full-raw.zip","commands.csv")})
    with ZipFile(FULL/"raw.zip") as wide:old_job=json.loads(wide.read("runs/tile8/summary.json"))
    r.update(area_sha256=sha(out/"area.json"),efficiency=efficiency(base,info,verify_area(out)),control_timing=control_timing(old_job,job))
    save(out/"summary.json",r)
    return verify_full(out)


def verify_full(out):
    r=read(out/"summary.json");frozen=verify_forecast(out)
    check(r["baseline_sha256"]==sha(FULL/"summary.json") and r["forecast_sha256"]==sha(out/"forecast.json") and
          all(sha(out/n)==h for n,h in r["artifacts"].items()),"Changed full column measurement")
    with (out/"commands.csv").open(encoding="utf8",newline="") as f:csv_rows=list(csv.DictReader(f))
    with ZipFile(out/"full-raw.zip") as z,ZipFile(FULL/"raw.zip") as wide,ZipFile(NATIVE) as old:
        full_binding(z,json.loads(wide.read("rtl/summary.json")),json.loads(z.read("full-build/summary.json")),z.read("staged-compute.sv"))
        check(z.read("elaborated-columns.txt")==str(list(range(8))).encode(),"Wrong elaborated width")
        before=json.loads(wide.read("runs/tile8/summary.json"));job=json.loads(z.read("runs/cols8/summary.json"))
        check(all(before[k]==job[k] for k in ("native_image_sha256","firmware_sha256","deployed_hex_sha256","trace_sha256","seed",
              "stall_percent","restore_path","weight_map_sha256","read_latency","write_notice_lag","inject_cancel","tool_delays_cycles")) and
              z.read("runs/cols8/firmware.hex")==wide.read("runs/tile8/firmware.hex"),"Changed workload, program table, timing or restoration")
        check(r["control_timing"]==control_timing(before,job),"Changed full-workflow control timing")
        raw=events(z.read("runs/cols8/events.log"));old_raw=events(wide.read("runs/tile8/events.log"))
        check([v[:-1] for k,v in raw if k=="W1_ACCEPT"]==[v[:-1] for k,v in old_raw if k=="W1_ACCEPT"],"Different physical command stream")
        sig=("tag","op","slot","gen","position","count","program","status","token","logits_sha256","valid_kv_sha256","slot_sha256")
        rows=[]
        plan=json.loads(wide.read("fixture/tile8/commands.json"))
        for a,b,x,stored in zip(before["commands"],job["commands"],plan,csv_rows,strict=True):
            check(all(a.get(k)==b.get(k) for k in sig),"Different model operation or numerical checkpoint")
            stage=("decode" if x.get("decode") else "prefill") if x["op"]=="compute" else x["op"]
            d=dict(tag=b["tag"],op=stage,call=b["call"],slot=b["slot"],generation=b["gen"],position=b["position"],count=b["count"],
                   program=b.get("program"),token=b.get("token"),accepted=b["accepted"],available=b["available"],consumed=b["consumed"],
                   native_read_beats=b["native_read_beats"],native_write_beats=b["native_write_beats"])
            check(stored["op"]==stage and int(stored["tag"])==d["tag"] and int(stored["accepted"])==d["accepted"] and
                  int(stored["available"])==d["available"],"Wrong per-command timing")
            rows.append(d)
        stages=metric_rows(raw,job,rows,z.read("runs/cols8/tmem.log").decode(),wide,old)
        for d,x in zip(rows,csv_rows,strict=True):check(all(d[k]==int(x[k]) for k in (*NPU_FIELDS,"issued_int8_macs")),"Different raw counter or machine work")
        cand=r["candidate"];base=read(FULL/"summary.json")["runs"]["tile8"]
        pmu,=[v for k,v in raw if k=="W1_PMU"]
        actual=cand["jct"]["device_cycles"]
        check(len(rows)==42 and sum("slot_sha256" in b for b in job["commands"])==9 and cand["token_ids"]==[24,151645]*3 and
              rows[-1]["available"]-rows[0]["accepted"]==pmu[0]==actual and cand["stages"]==stages and
              cand["firmware"]==job["firmware_profile"] and cand["issued_int8_macs"]==sum(d["issued_int8_macs"] for d in rows)==frozen["issued_int8_macs"] and
              sum(s["mxu_advances"] for s in stages.values())==frozen["candidate_advances"] and
              workflow_timeline(raw,json.loads(wide.read("fixture/tile8/calls.json")),rows,job)==cand["calls"] and
              r["paired"]==differences(base,cand),"End-to-end counters or actual messages disagree")
        check(r["forecast_error_percent"]=={k:100*(frozen[k]-actual)/actual for k in r["forecast_error_percent"]} and
              set(r["forecast_error_percent"])=={"expected_jct_equal_pilot_saving","expected_jct_fixed_other_cycles"},"Changed forecast evaluation")
        check(r["area_sha256"]==sha(out/"area.json") and r["efficiency"]==efficiency(base,cand,verify_area(out)),
              "Changed MXU utilization, resource crossover or prefill attribution")
    return r["paired"]


def area_result(z):
    pair=routed_pair(z,(("cols4","mxu4"),("cols8","mxu8")))
    settings=[]
    for width in (4,8):
        prefix=f"ooc/cols{width}/";info=json.loads(z.read(prefix+"summary.json"));g=info["generics"]
        check(g["MCOLS"]==width and g["ROWS"]==16 and g["D"]==128 and g["E"]==4,"Different MXU geometry")
        bound={k:int(bits,2) for k,bits in re.findall(r"Parameter (\w+) bound to: \d+'s?b([01]+)",z.read(prefix+"bound.log").decode())}
        check(all(bound.get(k)==v for k,v in g.items()),"Synthesis did not bind every requested MXU generic")
        settings.append({k:v for k,v in g.items() if k!="MCOLS"})
    check(settings[0]==settings[1],"Changed MXU setting other than columns")
    return pair


def area(a,out):
    with ZipFile(out/"area-raw.zip","x") as z:
        for w,folder in ((4,a.ooc4),(8,a.ooc8)):
            prefix=f"ooc/cols{w}";info=receipt(z,prefix,folder,status="routed")
            for f in (*info["reports"],"metrics.tsv"):add(z,prefix+"/"+f,(folder/f).read_bytes())
            # The first elaborated module is the actual top. Later submodule generics can repeat its names.
            lines=(folder/"vivado.log").read_text(errors="replace").splitlines()
            start=next(i for i,l in enumerate(lines) if "synthesizing module 'otpu_mxu'" in l)
            bound=[]
            for line in lines[start+1:]:
                if "Parameter " in line and " bound to:" in line:bound.append(line)
                elif bound:break
            add(z,prefix+"/bound.log",("\n".join(bound)+"\n").encode())
    with ZipFile(out/"area-raw.zip") as z:result=area_result(z)
    save(out/"area.json",dict(status="routed",scope="actual standalone MXU with production VU440 generics and zero external I/O delays",
                              raw_sha256=sha(out/"area-raw.zip"),result=result));return result


def verify_area(out):
    r=read(out/"area.json");check(sha(out/"area-raw.zip")==r["raw_sha256"],"Changed column route archive")
    with ZipFile(out/"area-raw.zip") as z:result=area_result(z)
    check(r["result"]==result,"Changed MXU resource or timing measurements");return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    f=s.add_parser("freeze")
    for n in ("build","run","output"):f.add_argument("--"+n,type=Path,required=True)
    s.add_parser("verify-forecast").add_argument("--output",type=Path,required=True)
    c=s.add_parser("collect")
    for n in ("build","fixture","firmware","tokenizer","run","output"):c.add_argument("--"+n,type=Path,required=True)
    s.add_parser("verify").add_argument("--output",type=Path,required=True)
    o=s.add_parser("area")
    for n in ("ooc4","ooc8","output"):o.add_argument("--"+n,type=Path,required=True)
    s.add_parser("verify-area").add_argument("--output",type=Path,required=True)
    a=p.parse_args();out=a.output.resolve()
    print({"freeze":lambda:freeze(a,out),"verify-forecast":lambda:verify_forecast(out),"collect":lambda:full(a,out),"verify":lambda:verify_full(out),
           "area":lambda:area(a,out),"verify-area":lambda:verify_area(out)}[a.action]())
