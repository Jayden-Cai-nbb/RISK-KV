"""Audit actual W1 PMU, CPU and native traffic measurements before pairing restore implementations."""
import json
from pathlib import Path
from statistics import median
from zipfile import ZipFile, ZIP_DEFLATED

from common import ROOT, read, revision, save, sha
from rtl_report import add, receipt, write_csv
from w1_report import collect_run, log_events
from w1_rtl import PROFILE_FIELDS, RESTORE_PATHS, check, qualify_free_slots
from w1_traffic import BASIS, expected_traffic

PAIRS = (("flat", "strided"), ("strided", "auto"), ("flat", "auto"))
WAITS = ("status_wait_cycles", "segment_wait_cycles", "other_mmio_wait_cycles")


def cpu_cost(cycles, counters):
    wait = sum(counters[k] for k in WAITS)
    check(0 <= wait <= cycles, "MMIO wait exceeds the measured CPU window")
    return dict(cycles=cycles, nonwaiting_cycles=cycles-wait, **counters)


def costs(info, raw, commands, layout, path):
    mode = RESTORE_PATHS.index(path)
    check([v for k,v in raw if k=="W1_RESTORE_MODE"]==[[mode]] and info["rtl_restore_mode"]==mode and
          info["restore_path"]==path, "Wrong restore implementation")
    whole, = [dict(zip(PROFILE_FIELDS, v, strict=True)) for k,v in raw if k=="W1_FIRMWARE"]
    check(whole==info["firmware_profile"],"Workflow counters disagree with the RTL log")
    profiles = [v for k,v in raw if k=="W1_PROFILE"]
    hits = []
    for row, v in zip(commands, profiles, strict=True):
        tag = row["tag"]
        counts = dict(zip(PROFILE_FIELDS, v[1:-1], strict=True))
        detail = dict(**counts, traffic_digest=v[-1])
        check(v[0]==tag and info["profiles"][str(tag)]==detail, f"Wrong raw profile for tag {tag}")
        check(all(row[k]==counts[k] for k in ("native_read_beats","native_write_beats")),
              "Native counters differ from the CQ retirement scoreboard")
        cycles = row["available"]-row["accepted"]
        row.update(cpu_cost(cycles,counts), traffic_digest=f"0x{v[-1]:016x}")
        if row["op"]=="restore":
            gold = expected_traffic(layout,row["slot"],row["count"],path)
            for key, value in gold.items():
                check(detail[key]==value, f"tag {tag} {key}: {detail[key]} vs expected {value}")
            check((counts["shape_writes"]>0)==(path!="auto") and
                  counts["segment_submissions"]==(0 if path=="auto" else gold["copy_descriptors"]) and
                  counts["fences"]==1, "Restore descriptors or retirement fences differ")
            hits.append(row)
        else:
            check(v[-1]==BASIS and counts["fences"]==int(row["op"]=="scrub") and
                  all(counts[k]==0 for k in ("segment_submissions","shape_writes","copy_descriptors","source_reads",
                                             "destination_rmw_reads","copy_writes","descriptor_idle_cycles")),
                  "Copy activity outside an admitted restore")
    check([(r["slot"],r["count"]) for r in hits]==[(1,49),(0,14)],"Not the two W1 resident prefixes")
    for field in ("native_read_beats","native_write_beats","strobed_write_bytes","segment_submissions",
                  "shape_writes","copy_descriptors","vertical_descriptors","source_reads","destination_rmw_reads",
                  "copy_writes","fences","descriptor_idle_cycles"):
        check(whole[field]==sum(r[field] for r in commands),"Unowned workflow activity: "+field)
    restore = cpu_cost(sum(r["cycles"] for r in hits),{k:sum(r[k] for r in hits) for k in PROFILE_FIELDS})
    restore["cq_to_consume_cycles"]=sum(r["consumed"]-r["available"] for r in hits)
    restore["to_consume_cycles"]=restore["cycles"]+restore["cq_to_consume_cycles"]
    return cpu_cost(info["device_pmu"]["start_to_firmware_finish_cycles"],whole), restore


def paired(seed, before, after):
    a,b = before["jct"]["device_cycles"], after["jct"]["device_cycles"]
    saving = a-b
    restore = before["restore"]["cycles"]-after["restore"]["cycles"]
    handoff = before["firmware_and_handoff_cycles"]-after["firmware_and_handoff_cycles"]
    other = sum(before["stage_cycles"][k]-after["stage_cycles"][k] for k in before["stage_cycles"] if k!="restore")
    check(saving==restore+other+handoff, "Paired JCT delta differs from the command timeline")
    return dict(seed=seed,before=before["path"],after=after["path"],before_jct=a,after_jct=b,
                saved_cycles=saving,saved_percent=100*saving/a,restore_saved_cycles=restore,
                restore_saved_percent=100*restore/before["restore"]["cycles"],
                restore_to_consume_saved_cycles=before["restore"]["to_consume_cycles"]-after["restore"]["to_consume_cycles"],
                other_command_saved_cycles=other,handoff_saved_cycles=handoff,
                workflow_instructions_saved=before["firmware"]["instructions"]-after["firmware"]["instructions"],
                workflow_nonwaiting_saved=before["firmware"]["nonwaiting_cycles"]-after["firmware"]["nonwaiting_cycles"],
                restore_instructions_saved=before["restore"]["instructions"]-after["restore"]["instructions"],
                restore_nonwaiting_saved=before["restore"]["nonwaiting_cycles"]-after["restore"]["nonwaiting_cycles"],
                native_read_bytes_saved=before["native_read_bytes"]-after["native_read_bytes"],
                native_write_beat_bytes_saved=before["native_write_beat_bytes"]-after["native_write_beat_bytes"],
                strobed_write_bytes_saved=before["firmware"]["strobed_write_bytes"]-after["firmware"]["strobed_write_bytes"])


def plot(result, pairs, destination):
    from matplotlib.figure import Figure
    fig=Figure(figsize=(9.2,3.3),layout="constrained")
    left,right=fig.subplots(1,2)
    labels=("Flat to FW 2-D","FW 2-D to auto","Flat to auto")
    seeds=result["seeds"]
    colors=("#185a75","#c57534","#52705a")
    for i,(before,after) in enumerate(PAIRS):
        values=[1000*r["saved_cycles"]/result["clock_hz"] for r in pairs if r["before"]==before and r["after"]==after]
        left.barh(i,median(values),height=.46,color="#d7dfe3")
        for j,(seed,value) in enumerate(zip(seeds,values,strict=True)):
            y=i+.12*(j-(len(seeds)-1)/2)/max(1,(len(seeds)-1)/2)
            left.scatter(value,y,s=19,color=colors[j%len(colors)],label=str(seed) if i==0 else None,zorder=3)
    left.set_yticks(range(3),labels);left.invert_yaxis()
    left.axvline(0,color="#777777",linewidth=.7)
    left.set_xlabel("Device JCT saved at 50 MHz (ms)")
    left.set_title("Paired full W1 runs")
    left.legend(title="Storage seed",frameon=False,fontsize=8,title_fontsize=8,loc="upper center",
                bbox_to_anchor=(.5,-.24),ncol=min(len(seeds),3))
    values=[median(result["runs"][f"{s}-{p}"]["restore"]["instructions"] for s in seeds) for p in result["paths"]]
    right.set_xscale("log")
    right.scatter(values,range(3),s=42,color="#185a75")
    for i,value in enumerate(values):
        right.annotate(f"{value:,.0f}",(value,i),xytext=(6,0),textcoords="offset points",va="center",fontsize=9)
    right.set_yticks(range(3),("FW flat","FW 2-D","Auto 2-D"));right.set_ylim(2.5,-.5)
    right.set_xlim(max(.1,min(values)/2),max(values)*8)
    right.set_title("Two restore commands")
    right.set_xlabel("PicoRV32 instructions (log scale)")
    for ax in (left,right):
        ax.spines[["right","top"]].set_visible(False)
    fig.savefig(destination,dpi=160)


def collect(args, paths):
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    matrix=read(args.matrix/"matrix.json")
    config=matrix["config"]
    check(matrix["status"]=="passed" and config["paths"]==list(paths) and
          config["inputs"]=={k:sha(getattr(args,k)/"summary.json") for k in ("fixture","firmware","build")},
          "Incomplete or mismatched paired matrix")
    seeds=config["seeds"]
    check(seeds and len(set(seeds))==len(seeds) and
          set(matrix["runs"])=={f"{s}-{p}" for s in seeds for p in paths},"Missing paired run")
    reference=ROOT/"evidence/v2/w1-runtime"
    archive=reference/"raw.zip"
    previous=read(reference/"summary.json")
    check(sha(archive)==previous["artifacts"]["raw.zip"],"Changed frozen W1 reference")
    with ZipFile(archive) as z:
        original=json.loads(z.read("fixture/summary.json"))
        previous_rtl=json.loads(z.read("rtl/summary.json"))["rtl_sources"]
        proven=json.loads(z.read("formal/summary.json"))["sources"]
    golden={r["id"]:r for r in read(ROOT/"evidence/v2/first-round/measurements.json")["prefix_trial"]["cold"]}
    run_summaries={}
    command_rows=[]
    pairs=[]
    signature=None
    common_prefix={}
    rom=None
    fence_proof=None
    with ZipFile(out/"raw.zip","x",compression=ZIP_DEFLATED) as z:
        add(z,"matrix.json",(args.matrix/"matrix.json").read_bytes())
        built=receipt(z,"rtl",args.build)
        fixture=receipt(z,"fixture",args.fixture)
        fw=receipt(z,"firmware",args.firmware)
        check(sha(args.build/"obj/Vtb_w1_runtime")==built["executable_sha256"] and
              sha(args.firmware/"firmware.bin")==fw["firmware_sha256"],"Changed RTL or firmware executable")
        shared_contract={}
        for source in ("rtl/m1/rkv_m1_native_retirement.sv","rtl/m1/rkv_m1_memory_arbiter.sv",
                       "rtl/v2/rkv_context_control.sv","rtl/m1/rkv_m1_native_memory.sv",
                       "rtl/v2/rkv_kv_copy.sv","rtl/v2/rkv_workflow_pmu.sv",
                       "vendor/openTPU/sim/verilator/otpu_native_mem.sv"):
            digest=built["rtl_sources"][source]
            check(digest==previous_rtl[source] and (source not in proven or digest==proven[source]),
                  "Changed retirement, data or timing contract: "+source)
            shared_contract[source]=digest
        if args.formal:
            proof=receipt(z,"formal",args.formal)
            check(all(proof["sources"][name]==built["rtl_sources"][name] for name in
                      ("rtl/v2/rkv_kv_copy.sv","rtl/v2/rkv_context_maintenance.sv")),
                  "Maintenance proof differs from measured RTL")
            check(len(proof["checks"])==1 and proof["checks"][0]["property"]=="service_retirement_safe" and
                  proof["checks"][0]["method"]=="temporal induction","Wrong maintenance barrier proof")
            property_=proof["checks"][0]
            for name,digest in (("model.v",proof["model_sha256"]),
                                ("service_retirement_safe.ys",property_["script_sha256"]),
                                ("service_retirement_safe.log",property_["log_sha256"])):
                file=args.formal/name
                check(sha(file)==digest,"Changed maintenance proof "+name)
                add(z,"formal/"+name,file.read_bytes())
            fence_proof=sha(args.formal/"summary.json")
        for group,hashes in (("simulator",built["rtl_sources"]),("firmware",fw["firmware_sources"])):
            check(all(sha(ROOT/p)==h for p,h in hashes.items()),f"Current {group} sources differ from the measured files")
        add(z,"firmware/firmware.bin",(args.firmware/"firmware.bin").read_bytes())
        check(fixture["trace_sha256"]==previous["trace_sha256"] and fixture["initial_ddr_sha256"]==original["initial_ddr_sha256"]
              and fixture["model"]==previous["model"],"W1 baseline identity changed")
        normalize=lambda d:{k.replace("\\","/"):v for k,v in d.items()}
        assets=normalize(fixture["inputs"])
        check(assets==normalize(original["inputs"]),"Changed model input, hit policy or program table")
        for name,h in assets.items():
            check(sha(args.fixture/name)==h,f"Changed deployment file {name}")
        for digest in read(args.fixture/"arena.json")["addresses"]:
            check(sha(args.fixture/"programs"/(digest+".bin"))==digest,"Changed W1 NPU program")
        layout=read(args.fixture/"layout.json")
        qualify_free_slots(args.fixture/"dram_0.bin",layout)
        check(sha(args.tokenizer)==fixture["model"]["files"]["tokenizer.json"],"Wrong tokenizer")
        token_text={v:k for k,v in read(args.tokenizer)["model"]["vocab"].items() if k.isascii()}
        probe=receipt(z,"probe",args.probe)
        check(probe["firmware_sha256"]==fw["firmware_sha256"] and probe["layout_sha256"]==assets["layout.json"],
              "Qualification used different firmware or layout")
        for name,h in probe["rtl_sources"].items():
            if name in built["rtl_sources"]:
                check(built["rtl_sources"][name]==h,"Probe used a different "+name)
        expected_cases={(p,f,s,0) for p in paths for f,s in ((49,14),(512,257),(256,1))}
        expected_cases.update((p,49,14,f) for p in paths for f in (1,2,3) if p!="auto" or f==3)
        check({(c["path"],*c["lengths"],c["fault"]) for c in probe["cases"]}==expected_cases,
              "Missing live firmware boundary/fault qualification")
        for case in probe["cases"]:
            file=args.probe/case["log"]
            check(sha(file)==case["log_sha256"],"Changed qualification log")
            observed=[l for l in file.read_text().splitlines() if l.startswith(("PORT_","W1_PROFILE"))]
            add(z,"probe/"+file.name,("\n".join(observed)+"\n").encode())
        for seed in seeds:
            for path in paths:
                key=f"{seed}-{path}"
                location=matrix.get("locations",{}).get(key,key)
                check(Path(location).name==location,"Invalid case directory")
                directory=args.matrix/location
                check(matrix["runs"][key]==sha(directory/"summary.json"),"Run identity differs from matrix")
                info=read(directory/"summary.json")
                check(info["mode"]=="restore" and not info["inject_cancel"] and
                      (info["seed"],info["stall_percent"])==(seed,config["stall"]),"Wrong paired workload")
                data,commands=collect_run(args,z,directory,fixture,fw,built,golden,token_text,run_id=key)
                firmware,restore=costs(info,log_events(directory/"simulation.log"),commands,layout,path)
                diagnostics=[s for s in (directory/"simulation.log").read_text().splitlines()
                             if s.startswith(("TMEMSTAT ","MEM ch"))]
                if diagnostics:
                    add(z,f"runs/{key}/npu.log",("\n".join(diagnostics)+"\n").encode())
                check(data["commands"]==72 and data["prefill_tokens"]==250 and data["restored_tokens"]==63,
                      "Changed W1 work or prefix choice")
                identity=[tuple(c[k] for k in ("tag","call","op","slot","generation","status","position","count",
                                               "token","program","logits_sha256","valid_kv_sha256")) for c in commands]
                if signature is None:
                    signature=identity;rom=data["deployed_hex_sha256"]
                check(identity==signature and data["deployed_hex_sha256"]==rom,"Arms do not execute identical work")
                first_restore=next(i for i,c in enumerate(commands) if c["op"]=="restore")
                prefix=[(c["accepted"],c["available"],c["consumed"],c["instructions"]) for c in commands[:first_restore]]
                prefix.append((commands[first_restore]["accepted"],))
                check(common_prefix.setdefault(seed,prefix)==prefix,"Paired timelines differ before their first restore")
                for row in commands:
                    row.update(seed=seed,path=path)
                command_rows.extend(commands)
                run_summaries[key]=dict(path=path,firmware=firmware,restore=restore,**data)
            pairs.extend(paired(seed,run_summaries[f"{seed}-{a}"],run_summaries[f"{seed}-{b}"]) for a,b in PAIRS)
    write_csv(out/"commands.csv",command_rows)
    write_csv(out/"paired.csv",pairs)
    comparisons={}
    for a,b in PAIRS:
        sample=[p for p in pairs if (p["before"],p["after"])==(a,b)]
        comparisons[a+"_to_"+b]={}
        for metric in ("saved_cycles","saved_percent","restore_saved_cycles","restore_saved_percent",
                       "restore_instructions_saved","workflow_nonwaiting_saved"):
            values=[p[metric] for p in sample]
            comparisons[a+"_to_"+b][metric]=dict(min=min(values),median=median(values),max=max(values))
    result=dict(status="passed",level="L2 continuous full W1",source_commit=revision(),clock_hz=50_000_000,
                seeds=seeds,stall_percent=config["stall"],paths=list(paths),comparisons=comparisons,runs=run_summaries,
                inputs=config["inputs"],matrix_sha256=sha(args.matrix/"matrix.json"),
                firmware_sha256=fw["firmware_sha256"],deployed_hex_sha256=rom,
                executable_sha256=built["executable_sha256"],trace_sha256=fixture["trace_sha256"],
                packed_image_sha256=assets["dram_0.bin"],model=fixture["model"],
                shared_contract_sources=shared_contract,maintenance_proof_sha256=fence_proof,
                reference_w1_archive_sha256=sha(archive),probe_sha256=sha(args.probe/"summary.json"),
                collector_sha256=sha(Path(__file__)),traffic_oracle_sha256=sha(ROOT/"tools/v2/w1_traffic.py"),
                artifacts={n:sha(out/n) for n in ("commands.csv","paired.csv","raw.zip")})
    if args.plot:
        plot(result,pairs,out/"paired.png")
        result["artifacts"]["paired.png"]=sha(out/"paired.png")
    save(out/"summary.json",result)
    print("Verified paired W1:",len(command_rows),"commands,",len(pairs),"within-seed comparisons")
