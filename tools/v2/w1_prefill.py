"""Bind physical weight reads to the frozen W1 allocation and audit a single paired prefill change."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

from common import MODEL, PROFILE, ROOT, manifest, read, revision, save, sha
from rtl_report import add, receipt, write_csv
from w1_report import collect_run, log_events, workflow_timeline
from w1_rtl import NPU_FIELDS, check

STAGES=("open","prefill","decode","restore","scrub")
READS=("matrix_read_beats","scale_read_beats","static_read_beats","other_read_beats")
TIMELINE=("W1_START","W1_TOOL","W1_ACCEPT","W1_CQ","W1_ACK","W1_CHECK","W1_TOKEN",
          "W1_MESSAGE_WRITE","W1_MESSAGE_READ","W1_PROFILE","W1_FIRMWARE","W1_PMU","W1_FINISH")
REFERENCE=ROOT/"evidence/v2/w1-restore-ablation"


def region_sizes(regions,geometry):
    check(all(n>0 and not ((a|n)&63) and 0<=a<a+n<=geometry["image_bytes"] and k in (1,2,3)
              for a,n,k in regions),"Invalid model parameter extent")
    check(all(a+n<=b for (a,n,_),(b,_,_) in zip(regions,regions[1:])),"Overlapping model parameters")
    for ranges in geometry["slots"]:
        for start,size in ranges:
            check(all(a+n<=start or start+size<=a for a,n,_ in regions),"Weights overlap private KV")
    return {name:sum(n for _,n,k in regions if k==i) for i,name in enumerate(("matrix","scale","gain_or_embedding"),1)}


def weight_map(args):
    # Image constructs addresses only. No weights are loaded or inference repeated.
    sys.path.insert(0,str(ROOT/"vendor/openTPU"))
    from opentpu import quant
    from opentpu.isasim import Config
    from opentpu.llm.qwen3 import Spec
    fixture=read(args.fixture/"summary.json")
    geometry=read(args.fixture/"layout.json")
    for name in ("config.json","generation_config.json"):
        check(sha(args.model/name)==fixture["model"]["files"][name],"Wrong model configuration: "+name)
    check(sha(args.fixture/"layout.json")==fixture["inputs"]["layout.json"],"Changed allocation")
    spec=Spec.from_hf(args.model)
    cfg=Config(**read(PROFILE)["architecture"])
    image=spec.image(cfg,geometry["capacity"],2,4,wformat="int8",head_format="int8",lookup=True,embed_host=False)
    check((image.nbytes,image.layer0,image.io["gf"],image.io["logits"],image.lookup["gen"]["out"])==
          tuple(geometry[k] for k in ("image_bytes","scratch_end","gf","logits","feedback")),
          "Image allocator differs from the deployed W1")
    regions=[]
    def add(base,size,kind):
        regions.append((base,size,kind))
    def matrix(base,pair,rows,cols,fmt):
        add(base+pair[0],rows*quant.row_bytes(cols,fmt,cfg.D),1)
        add(base+pair[1],rows*quant.scale_bytes(cols,fmt,cfg.D),2)

    add(image.io["gf"],4*spec.hidden,3)
    for layer,formats in enumerate(image.lf):
        first,stride,it,offset=image.loc[layer]
        base=first+stride*it+offset
        block=image.bofs[formats]
        for slot in (0,1):
            start,size=geometry["slots"][slot][layer]
            check(start==base+block["kvs"][slot][0]["k"] and size==image.kv_bytes//spec.layers,
                  "Weight map does not describe the deployed KV allocation")
        for name in ("g_in","g_post","qn","kn"):
            add(base+block[name],4*(spec.hidden if name in ("g_in","g_post") else spec.head_dim),3)
        fmt=image.mats_formats(formats)
        for name,(rows,cols) in image.mats.items():
            matrix(base,block[name],rows,cols,fmt[name])
        for pair in block["wd"]:
            matrix(base,pair,image.h_loc,image.dchunks[fmt["wd"]],fmt["wd"])
    matrix(0,image.head,image.v_loc,spec.hidden,image.head_format)
    add(image.lookup["embed"],4*spec.vocab*spec.hidden,3)
    regions.sort()
    allocated=region_sizes(regions,geometry)
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    path=out/"weights.txt"
    path.write_text(str(len(regions))+"\n"+"".join(f"{a:x} {n:x} {k}\n" for a,n,k in regions),encoding="ascii",newline="\n")
    result=manifest([Path(__file__).resolve(),PROFILE,ROOT/"vendor/openTPU/opentpu/llm/qwen3.py",
                     ROOT/"vendor/openTPU/opentpu/quant.py"])
    result.update(status="passed",fixture_sha256=sha(args.fixture/"summary.json"),layout_sha256=sha(args.fixture/"layout.json"),
                  map_sha256=sha(path),regions=len(regions),allocated_bytes=allocated)
    save(out/"summary.json",result)
    print("Mapped",len(regions),"regions",result["allocated_bytes"])


def events(data):
    return [(w[0],list(map(int,w[1:]))) for line in data.decode().splitlines() if (w:=line.split())]


def reference_logits(archive,job):
    # The compact archive can reference these bytes after the live collector
    # has independently hashed every newly observed vector and checked argmax.
    hashes={c["logits_sha256"] for c in job["commands"] if "token" in c}
    for h in hashes:
        data=archive.read(f"numeric/logits/{h}.f32le")
        check(len(data)==151936*4 and hashlib.sha256(data).hexdigest()==h,"Invalid reference logits")
    return hashes


def unchanged_baseline(raw,original):
    for label in TIMELINE:
        check([v for k,v in raw if k==label]==[v for k,v in original if k==label],
              "Passive observer changed the frozen baseline: "+label)


def summarize(raw,info,cmds,tmem):
    records=[v for k,v in raw if k=="W1_NPU"]
    stages={k:dict(commands=0,rows=0,cycles=0,native_read_beats=0,**dict.fromkeys(NPU_FIELDS,0)) for k in STAGES}
    for c,v in zip(cmds,records,strict=True):
        m=dict(zip(NPU_FIELDS,v[1:],strict=True))
        check(v[0]==c["tag"] and m==info["npu_profiles"][str(c["tag"])] and min(m.values())>=0,"Changed NPU sample")
        duration=c["available"]-c["accepted"]
        check(sum(m[k] for k in READS)==c["native_read_beats"],"Classified reads do not conserve retired beats")
        check(m["mxu_demand"]==sum(m[k] for k in ("mxu_advances","mxu_chunk_wait","mxu_scale_wait","mxu_drain_wait"))
              and m["mxu_demand"]<=m["run_cycles"]<=duration,"Invalid compute/wait partition")
        check(m["bq_asymmetric_wait"]<=m["bq_full_wait"]<=m["issue_b_wait"]<=m["run_cycles"] and
              m["native_stall_cycles"]<=m["native_stall_channel_cycles"]<=2*m["native_stall_cycles"],
              "Invalid native backpressure counts")
        compute=c["op"] in ("prefill","decode")
        check((m["run_cycles"]>0)==compute and (m["mxu_advances"]>0)==compute,"Activity outside the NPU running window")
        c.update(m)
        s=stages[c["op"]]
        s["commands"]+=1
        s["rows"]+=c["count"] if compute else 0
        s["cycles"]+=duration
        s["native_read_beats"]+=c["native_read_beats"]
        for k in NPU_FIELDS:
            s[k]+=m[k]
    match=re.search(r"TMEMSTAT sid=0 cyc=(\d+) lose=(\d+),",tmem)
    check(match and [int(v) for v in match.groups()]==
          [sum(s[k] for s in stages.values()) for k in ("run_cycles","tmem_mxu_deny")],
          "Independent openTPU run/TMEM counters disagree")
    for s in stages.values():
        s["matrix_read_bytes"]=64*s["matrix_read_beats"]
        s["scale_read_bytes"]=64*s["scale_read_beats"]
        s["gain_and_embedding_read_bytes"]=64*s["static_read_beats"]
        s["parameter_read_bytes"]=64*(s["matrix_read_beats"]+s["scale_read_beats"]+s["static_read_beats"])
        s["native_read_bytes"]=64*s["native_read_beats"]
        s["mxu_matrix_operand_bytes"]=128*s["mxu_matrix_chunks"]
        s["mxu_operand_wait_cycles"]=s["mxu_chunk_wait"]+s["mxu_scale_wait"]
        s["other_npu_cycles"]=s["run_cycles"]-s["mxu_demand"]
    return stages


def check_matrix_stream(commands,mapping,config_hash):
    check(sha(MODEL/"config.json")==config_hash,"Wrong independent Qwen dimensions")
    spec=read(MODEL/"config.json")
    head=spec["vocab_size"]*spec["hidden_size"]  # one byte per packed INT8 head parameter
    total=mapping["allocated_bytes"]["matrix"]
    for c in commands:
        if c["op"] in ("prefill","decode"):
            # Each admitted tile streams the projection matrices once.
            # The LM head executes only when the command emits a token.
            useful=total if c["token"] is not None else total-head
            check(128*c["mxu_matrix_chunks"]==useful and 64*c["matrix_read_beats"]>=useful,
                  "Observed matrix stream differs from the frozen single-pass program")


def work_signature(commands):
    fields=("tag","call","op","slot","generation","status","position","count","token","program",
            "logits_sha256","valid_kv_sha256","mxu_advances","mxu_matrix_chunks","mxu_other_chunks")
    return [tuple(c[k] for k in fields) for c in commands]


def checkpoint_signature(info):
    keys=("tag","op","call","slot","gen","position","count","program","status","state_after","committed_after",
          "token","logits_sha256","valid_kv_sha256","slot_sha256")
    return [tuple(c.get(k) for k in keys) for c in info["commands"]]


def differences(a,b):
    saving=a["jct"]["device_cycles"]-b["jct"]["device_cycles"]
    pre=a["stages"]["prefill"]["cycles"]-b["stages"]["prefill"]["cycles"]
    other=sum(a["stages"][k]["cycles"]-b["stages"][k]["cycles"] for k in STAGES if k!="prefill")
    gaps=a["firmware_and_handoff_cycles"]-b["firmware_and_handoff_cycles"]
    check(pre+other+gaps==saving,"JCT delta differs from the continuous timeline")
    return dict(jct_saved_cycles=saving,jct_saved_percent=100*saving/a["jct"]["device_cycles"],
                prefill_saved_cycles=pre,prefill_saved_percent=100*pre/a["stages"]["prefill"]["cycles"],
                other_command_saved_cycles=other,handoff_saved_cycles=gaps)


def queue_receipt(directory,build,depth,z,label):
    check(build.get("native_queue_depth",16)==depth and
          ("+define+RKV_W1_NATIVE_Q32" in build["compile_command"])==(depth==32),
          "Incorrect native build selection")
    # Each channel has a pair of read-ahead address spaces of 2*QD entries.
    header=directory/"obj/Vtb_w1_runtime___024root.h"
    lines=[l.strip() for l in header.read_text().splitlines() if "__DOT__memory__DOT__adapter__DOT__g_mem" in l
           and l.endswith(("__DOT__qam;","__DOT__qbm;"))]
    check(len(lines)==4 and all(re.search(rf",\s*{2*depth}>\s+\w+;",l) for l in lines),
          "Elaborated A/B queue storage differs from the requested depth")
    add(z,"build/"+label+"/queues.txt",("\n".join(lines)+"\n").encode())


def routed_pair(archive,variants=(("qd16","native16"),("qd32","native32"))):
    pair={}
    receipts=[]
    for label,variant in variants:
        path=f"ooc/{label}/"
        info=json.loads(archive.read(path+"summary.json"))
        metrics=info["metrics"]
        check(info["status"]=="routed" and info["variant"]==metrics["variant"]==variant,"Invalid routed variant")
        for name,h in info["reports"].items():
            check(hashlib.sha256(archive.read(path+name)).hexdigest()==h,"Changed routed report")
        route=archive.read(path+"route.rpt").decode()
        def nets(label):
            match=re.search(label+r"\.+\s*:\s*(\d+)\s*:",route)
            check(match is not None,"Missing route status "+label)
            return int(match[1])
        check(nets("routable nets")==nets("fully routed nets")>0 and nets("nets with routing errors")==0,"Incomplete route")
        receipts.append((info["sources"],info.get("ram_frontend_sha256"),metrics["part"],metrics["tool"],metrics["period_ns"]))
        pair[label]=metrics
    check(receipts[0]==receipts[1],"Different OOC sources, timing constraint or tool")
    a,b=(pair[label] for label,_ in variants)
    pair["delta"]={field:b[field]-a[field] for field in ("luts","registers","bram_tiles","dsps")}
    return pair


def collect(args):
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    prior=read(REFERENCE/"summary.json")
    check(sha(REFERENCE/"raw.zip")==prior["artifacts"]["raw.zip"],"Changed published W1 reference")
    with ZipFile(REFERENCE/"raw.zip") as ref:
        original=events(ref.read("runs/7440-auto/events.log"))
        old_sources=json.loads(ref.read("rtl/summary.json"))["rtl_sources"]
        original_job=json.loads(ref.read("runs/7440-auto/summary.json"))
        known_logits=reference_logits(ref,original_job)
    results={};rows=[];signatures=[];sources=[];conditions=[]
    gold={r["id"]:r for r in read(ROOT/"evidence/v2/first-round/measurements.json")["prefix_trial"]["cold"]}
    with ZipFile(out/"raw.zip","x",compression=ZIP_DEFLATED) as z:
        fixture=receipt(z,"fixture",args.fixture);fw=receipt(z,"firmware",args.firmware)
        mapping=receipt(z,"weights",args.regions)
        check(mapping["fixture_sha256"]==sha(args.fixture/"summary.json") and
              mapping["map_sha256"]==sha(args.regions/"weights.txt") and sha(args.fixture/"dram_0.bin")==prior["packed_image_sha256"]
              and fw["firmware_sha256"]==sha(args.firmware/"firmware.bin")==prior["firmware_sha256"] and
              sha(args.tokenizer)==fixture["model"]["files"]["tokenizer.json"],"Changed W1 input or map")
        add(z,"weights/weights.txt",(args.regions/"weights.txt").read_bytes())
        tokens={v:k for k,v in read(args.tokenizer)["model"]["vocab"].items() if k.isascii()}
        for label,depth,run,build_dir in (("qd16",16,args.baseline,args.base_build),("qd32",32,args.candidate,args.opt_build)):
            built=receipt(z,"build/"+label,build_dir);info=read(run/"summary.json")
            check(sha(build_dir/"obj/Vtb_w1_runtime")==built["executable_sha256"] and
                  (info["seed"],info["stall_percent"],info["mode"],info["restore_path"],info["inject_cancel"])==
                  (7440,10,"restore","auto",False) and info["weight_map_sha256"]==mapping["map_sha256"] and
                  info["deployed_hex_sha256"]==prior["deployed_hex_sha256"],"Unpaired executable, firmware, mapping or workload")
            queue_receipt(build_dir,built,depth,z,label)
            sources.append(built["rtl_sources"])
            options=list(built["compile_command"])
            options[options.index("--Mdir")+1]="<objects>"
            options=[x for x in options if x!="+define+RKV_W1_NATIVE_Q32" and not x.endswith((".v",".sv",".cpp"))]
            timings=[x for x in info["simulation_command"][1:] if not x.startswith(("+dir=","+firmware=","+weight_map="))]
            conditions.append((built["verilator"],built["cxx"],options,timings))
            data,commands=collect_run(SimpleNamespace(build=build_dir,fixture=args.fixture),z,run,fixture,fw,built,gold,tokens,
                                      run_id=label,reference_logits=known_logits)
            raw=log_events(run/"simulation.log")
            if label=="qd16":
                unchanged_baseline(raw,original)
            diagnostic,=[l for l in (run/"simulation.log").read_text().splitlines() if l.startswith("TMEMSTAT ")]
            add(z,"runs/"+label+"/tmem.log",(diagnostic+"\n").encode())
            stages=summarize(raw,info,commands,diagnostic)
            check_matrix_stream(commands,mapping,fixture["model"]["files"]["config.json"])
            check(data["commands"]==72 and stages["prefill"]["commands"]==63 and stages["prefill"]["rows"]==250 and
                  stages["decode"]["rows"]==3 and data["restored_tokens"]==63,"Changed model work")
            check(checkpoint_signature(info)==checkpoint_signature(original_job),"Changed program, generation or slot image")
            results[label]=dict(**data,stages=stages,native_queue_depth=depth,
                                build_sha256=info["build_sha256"],executable_sha256=built["executable_sha256"])
            signatures.append(work_signature(commands));rows.extend(commands)
        adapter="vendor/openTPU/rtl/mem/otpu_native_dram.sv"
        check(set(sources[0])==set(sources[1]) and all(sources[0][k]==sources[1][k] for k in sources[0] if k!=adapter),
              "RTL outside the depth selection changed")
        # The first instrumented baseline was already executing when the opt-in
        # branch was added. Its default preprocessing must reproduce upstream byte-for-byte.
        current=(ROOT/adapter).read_bytes()
        option=(rb"(?m)^\x60ifdef RKV_W1_NATIVE_Q32\n[ \t]*parameter int QD = 32,[ \t]*//[^\n]*\n"
                rb"\x60else\n([ \t]*parameter int QD = 16,[ \t]*//[^\n]*\n)\x60endif\n")
        legacy,changes=re.subn(option,rb"\1",current)
        check(changes==1 and sha(ROOT/adapter)==sources[1][adapter] and hashlib.sha256(legacy).hexdigest()==old_sources[adapter] and
              sources[0][adapter] in (sources[1][adapter],old_sources[adapter]),"Unreviewed change to native logic")
        add(z,"build/native-queue-option.txt",re.search(option,current).group())
        check(conditions[0]==conditions[1],"Toolchain, compilation flags or memory-model timing differs")
        check(signatures[0]==signatures[1],"Program, context, actual matrix work or numeric results differ")
        for depth,folder in ((16,args.ooc16),(32,args.ooc32)):
            label=f"ooc/qd{depth}"
            routed=receipt(z,label,folder,status="routed")
            check(routed["sources"][adapter]==sources[1][adapter],"Timing and workload adapter versions differ")
            for name in (*routed["reports"],"metrics.tsv"):
                add(z,label+"/"+name,(folder/name).read_bytes())
    with ZipFile(out/"raw.zip") as z:
        resources=routed_pair(z)
    write_csv(out/"commands.csv",rows)
    result=dict(status="passed",level="L2 continuous W1",source_commit=revision(),clock_hz=50_000_000,seed=7440,
                stall_percent=10,runs=results,paired=differences(results["qd16"],results["qd32"]),
                fixture_sha256=sha(args.fixture/"summary.json"),firmware_sha256=fw["firmware_sha256"],
                native_image_sha256=prior["packed_image_sha256"],deployed_hex_sha256=prior["deployed_hex_sha256"],
                trace_sha256=fixture["trace_sha256"],weight_map_sha256=mapping["map_sha256"],simulation_flags=conditions[0][3],
                baseline_reference_sha256=sha(REFERENCE/"raw.zip"),collector_sha256=sha(Path(__file__)),
                ooc=resources,artifacts={f:sha(out/f) for f in ("commands.csv","raw.zip")})
    save(out/"summary.json",result);print("Verified complete W1 pair",result["paired"])


def verify(directory):
    report=read(directory/"summary.json")
    check(report["status"]=="passed" and all(sha(directory/f)==h for f,h in report["artifacts"].items()),
          "Changed published prefill artifact")
    check(sha(REFERENCE/"raw.zip")==report["baseline_reference_sha256"],"Wrong reference")
    with ZipFile(REFERENCE/"raw.zip") as old:
        original=events(old.read("runs/7440-auto/events.log"))
        old_job=json.loads(old.read("runs/7440-auto/summary.json"))
        known_logits=reference_logits(old,old_job)
    with ZipFile(ROOT/"evidence/v2/w1-runtime/raw.zip") as old:
        calls=json.loads(old.read("fixture/restore/calls.json"))
        plan=json.loads(old.read("fixture/restore/commands.json"))
        geometry=json.loads(old.read("fixture/layout.json"))
    with (directory/"commands.csv").open(encoding="utf-8",newline="") as stream:
        table=list(csv.DictReader(stream))
    signatures=[]
    with ZipFile(directory/"raw.zip") as z:
        check(routed_pair(z)==report["ooc"],"Wrong OOC resource comparison")
        weights=z.read("weights/weights.txt")
        mapping=json.loads(z.read("weights/summary.json"))
        count,*ranges=weights.decode("ascii").splitlines()
        regions=[(int(a,16),int(n,16),int(k)) for a,n,k in (line.split() for line in ranges)]
        check(z.testzip() is None and hashlib.sha256(weights).hexdigest()==report["weight_map_sha256"]==mapping["map_sha256"]
              and len(regions)==int(count)==mapping["regions"] and region_sizes(regions,geometry)==mapping["allocated_bytes"],
              "Invalid weight map or raw bundle")
        for label,depth in (("qd16",16),("qd32",32)):
            r=report["runs"][label]
            info=json.loads(z.read(f"runs/{label}/summary.json"))
            build=json.loads(z.read(f"build/{label}/summary.json"))
            declarations=z.read(f"build/{label}/queues.txt").decode().splitlines()
            check(build.get("native_queue_depth",16)==depth and len(declarations)==4 and
                  all(re.search(rf",\s*{2*depth}>\s+\w+;",line) for line in declarations) and
                  build["executable_sha256"]==info["executable_sha256"]==r["executable_sha256"],"Wrong elaborated queue")
            raw=events(z.read(f"runs/{label}/events.log"))
            if depth==16:
                unchanged_baseline(raw,original)
            check(checkpoint_signature(info)==checkpoint_signature(old_job) and
                  hashlib.sha256(z.read(f"runs/{label}/firmware.hex")).hexdigest()==report["deployed_hex_sha256"] and
                  r["native_queue_depth"]==depth and info["weight_map_sha256"]==report["weight_map_sha256"] and
                  (info["seed"],info["stall_percent"],info["mode"],info["restore_path"],info["inject_cancel"])==
                  (7440,10,"restore","auto",False),
                  "Changed numerical state, firmware or profiling configuration")
            commands=[]
            recorded=[row for row in table if row["run"]==label]
            for row,cmd,planned in zip(recorded,info["commands"],plan,strict=True):
                c={k:int(row[k]) for k in ("tag","call","slot","generation","status","position","count","accepted",
                                           "available","consumed","native_read_beats","native_write_beats")}
                c.update(op=row["op"],token=int(row["token"]) if row["token"] else None,program=row["program"] or None,
                         logits_sha256=row["logits_sha256"] or None,valid_kv_sha256=row["valid_kv_sha256"] or None)
                stage=("decode" if planned.get("decode") else "prefill") if planned["op"]=="compute" else planned["op"]
                check(c["op"]==stage and all(c[k]==cmd.get(k) for k in ("tag","call","slot","status","position","count","accepted","available",
                      "consumed","native_read_beats","native_write_beats","token","program","logits_sha256","valid_kv_sha256"))
                      and c["generation"]==cmd["gen"],"CSV differs from archived command")
                if c["token"] is not None:
                    check(c["logits_sha256"] in known_logits,"Changed logits")
                commands.append(c)
            stages=summarize(raw,info,commands,z.read(f"runs/{label}/tmem.log").decode())
            check_matrix_stream(commands,mapping,info["model"]["files"]["config.json"])
            check(stages==r["stages"] and len(commands)==72 and stages["prefill"]["commands"]==63 and
                  stages["prefill"]["rows"]==250 and stages["decode"]["rows"]==3,"Changed stage measurements")
            for c,row in zip(commands,recorded,strict=True):
                check(all(c[k]==int(row[k]) for k in NPU_FIELDS),"CSV differs from raw NPU counters")
            first,= [v[0] for k,v in raw if k=="W1_START"]
            accepts=[v for k,v in raw if k=="W1_ACCEPT"];cqs=[v for k,v in raw if k=="W1_CQ"];acks=[v for k,v in raw if k=="W1_ACK"]
            for c,a,q,k in zip(commands,accepts,cqs,acks,strict=True):
                opcode={"open":0,"prefill":1,"decode":1,"restore":2,"scrub":3}[c["op"]]
                check(c["tag"]==a[0]==q[0]==k[0] and a[1:4]==[opcode,c["slot"],c["generation"]] and
                      a[5:7]==[c["position"],c["count"]] and q[3]==c["status"]==0 and [a[-1],q[6],k[1],q[7],q[8]]==
                      [c[f] for f in ("accepted","available","consumed","native_read_beats","native_write_beats")],
                      "Device edges differ from the command record")
            last=commands[-1]
            observed=[last["available"]-accepts[0][-1],last["available"]-first,last["consumed"]-accepts[0][-1],raw[-1][1][0]-first]
            keys=("device_cycles","with_tool_release_cycles","first_to_consume_cycles","start_to_firmware_finish_cycles")
            check(raw[-1][0]=="W1_FINISH" and [v for k,v in raw if k=="W1_PMU"]==[observed] and
                  observed==[r["jct"][k] for k in keys] and workflow_timeline(raw,calls,commands,info)==r["calls"] and
                  r["token_ids"]==[24,151645]*3 and r["answer"]=="9","Invalid complete W1 timeline")
            check(sum(s["cycles"] for s in stages.values())+r["firmware_and_handoff_cycles"]==observed[0] and
                  sum(s["native_read_bytes"] for s in stages.values())==r["native_read_bytes"] and
                  64*sum(c["native_write_beats"] for c in commands)==r["native_write_beat_bytes"] and
                  all(stages[k]["cycles"]==r["stage_cycles"][k] for k in STAGES),
                  "Invalid stage decomposition")
            signatures.append(work_signature(commands))
    check(len(table)==144 and signatures[0]==signatures[1] and
          report["paired"]==differences(report["runs"]["qd16"],report["runs"]["qd32"]),"Changed paired work or JCT")
    return dict(status="passed",complete_workflows=2,commands=len(table),seed=report["seed"])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    m=sub.add_parser("map")
    m.add_argument("--model",type=Path,default=MODEL)
    m.add_argument("--fixture",type=Path,required=True)
    m.add_argument("--output",type=Path,required=True)
    c=sub.add_parser("collect")
    for name in ("baseline","candidate","base-build","opt-build","fixture","firmware","regions","tokenizer","ooc16","ooc32","output"):
        c.add_argument("--"+name,type=Path,required=True)
    v=sub.add_parser("verify")
    v.add_argument("--evidence",type=Path,required=True)
    args=p.parse_args()
    if args.action=="verify":
        print(verify(args.evidence))
    else:
        {"map":weight_map,"collect":collect}[args.action](args)


if __name__=="__main__":
    main()
