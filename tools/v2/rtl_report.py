"""Verify second-round snapshots and produce a portable L2/OOC evidence bundle."""
import argparse
import csv
import json
import re
from pathlib import Path
from statistics import median
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from common import ROOT, read, revision, save, sha
from n0_rtl import verify_event, verify_feedback


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def write_csv(path, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def add(archive, name, data):
    info = ZipInfo(name, date_time=(1980,1,1,0,0,0))
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data, compress_type=ZIP_DEFLATED)


def receipt(archive, label, path, status="passed"):
    file = path/"summary.json"
    record = read(file)
    require(record["status"]==status, f"{path} has no successful {status} receipt")
    portable = {k:v for k,v in record.items() if k not in
                ("command","compile_command","simulation_command","vivado_command")}
    portable["original_summary_sha256"] = sha(file)
    add(archive,label+"/summary.json",json.dumps(portable,sort_keys=True).encode())
    return record


def numeric_log(archive, label, path, prefixes):
    lines = path.read_text(encoding="utf-8",errors="replace").splitlines()
    observed = [line for line in lines if line.startswith(prefixes)]
    add(archive,label,("\n".join(observed)+"\n").encode())
    return observed


def n0_runs(a, archive):
    built = receipt(archive,"n0/build",a.n0_build)
    prepared = receipt(archive,"n0/fixture",a.n0_fixture)
    for name,h in prepared["inputs"].items():
        src=a.n0_fixture/name
        require(sha(src)==h,f"Altered N0 input {name}")
        if name!="dram_0.bin":
            add(archive,"n0/fixture/"+name,src.read_bytes())
    plan=read(a.n0_fixture/"plan.json")
    rows, summaries = [], []
    for path in a.n0:
        data=read(path/"summary.json")
        label=f"n0/stall-{data['stall_percent']}"
        data=receipt(archive,label,path)
        require(data["build_sha256"]==sha(a.n0_build/"summary.json") and
                data["fixture_sha256"]==sha(a.n0_fixture/"summary.json") and
                data["executable_sha256"]==built["executable_sha256"] and
                data["log_sha256"]==sha(path/"simulation.log"),"N0 run identity differs")
        logs=numeric_log(archive,label+"/events.log",path/"simulation.log",("N0_",))
        checkpoints=[line for line in logs if line.startswith("N0_CHECK ")]
        require(len(checkpoints)==len(plan["steps"])==len(data["events"]) and
                any(line.startswith("N0_RTL_PASS ") for line in logs),"Incomplete N0 schedule")
        for index,line in enumerate(checkpoints):
            actual=verify_event(path/"runtime",plan,index,[int(s) for s in line.split()[1:]])
            require(actual==data["events"][index],"N0 summary differs from snapshot and raw events")
            row={"stall_percent":data["stall_percent"],"seed":data["seed"],**actual}
            row.update(output_id=actual.get("output_id"),logits_sha256=actual.get("logits_sha256"),
                       kv_sha256=" ".join(actual["kv_sha256"]))
            rows.append(row)
        events=data["events"]
        feedback=verify_feedback(plan["steps"],events)
        summaries.append(dict(stall_percent=data["stall_percent"],seed=data["seed"],latency=data["minimum_read_latency"],
                              verified_decode_inputs=feedback,
                              write_lag=data["write_notice_lag"],loads=sum(r["loads"] for r in events),
                              accept_to_launch_cycles=sum(r["dispatch_to_launch_cycles"] for r in events),
                              launch_to_cq_cycles=sum(r["launch_to_completion_cycles"] for r in events),
                              native_read_bytes=64*sum(r["retired_read_beats"] for r in events),
                              native_write_beat_bytes=64*sum(r["retired_write_beats"] for r in events),
                              native_strobed_write_bytes=sum(r["strobed_write_bytes"] for r in events)))
    require({r["stall_percent"] for r in summaries}=={0,10} and len(summaries)==2 and
            len({(r["seed"],r["latency"],r["write_lag"]) for r in summaries})==1,"Unpaired N0 stall sweep")
    write_csv(a.output/"n0-cycles.csv",rows)
    return dict(golden_sha256=prepared["golden_sha256"],initial_ddr_sha256=plan["initial_ddr_sha256"],
                slot_bytes=plan["slot_bytes"],executable_sha256=built["executable_sha256"],runs=summaries)


def copy_runs(a,archive):
    built=receipt(archive,"copy/build",a.copy_build)
    prepared=receipt(archive,"copy/fixture",a.copy_fixture)
    fw=receipt(archive,"copy/firmware",a.firmware)
    require(sha(a.firmware/"firmware.bin")==fw["firmware_sha256"] and sha(a.firmware/"firmware.hex")==fw["hex_sha256"],
            "Descriptor firmware identity differs")
    add(archive,"copy/firmware/firmware.bin",(a.firmware/"firmware.bin").read_bytes())
    require(sha(a.copy_fixture/"dram_0.bin")==prepared["dram_sha256"],"Changed initial copy bytes")
    case_index={c["name"]:c for c in prepared["cases"]}
    for name,case in case_index.items():
        src=a.copy_fixture/name/"copy.txt"
        require(sha(src)==case["descriptor_sha256"],"Altered flat or strided descriptor stream")
        add(archive,"copy/fixture/"+name+".txt",src.read_bytes())
    rows, keys, by_run = [], set(), {}
    for path in a.copy:
        data=read(path/"summary.json")
        feeder,seed=data["frontend"],data["seed"]
        key=(feeder,seed)
        require(key not in keys,"Duplicate copy run")
        keys.add(key)
        label=f"copy/{feeder}-{seed}"
        data=receipt(archive,label,path)
        require(data["build_sha256"]==sha(a.copy_build/"summary.json") and data["fixture_sha256"]==sha(a.copy_fixture/"summary.json")
                and data["executable_sha256"]==built["executable_sha256"] and
                (feeder!="PicoRV32" or data["firmware_sha256"]==fw["firmware_sha256"]),"Unmatched copy inputs")
        require((data["stall_percent"],data["minimum_read_latency"],data["write_notice_lag"])==(10,8,12),
                "Copy runs have different timing assumptions")
        expected_names=set(case_index)
        if feeder=="PicoRV32":
            expected_names.remove("boundaries")
        require({c["name"] for c in data["cases"]}==expected_names and len(data["cases"])==len(expected_names),
                "Incomplete copy sweep")
        by_run[key]={}
        for case in data["cases"]:
            name=case["name"]
            folder=path/name
            require(case["expected_image"]==case_index[name]["expected_image"]==case["actual_image_sha256"]==
                    sha(folder/"dram_out_0.bin") and sha(folder/"simulation.log")==case["log_sha256"],
                    "Copy memory, guard region or PMU log changed")
            logs=numeric_log(archive,label+"/"+name+".log",folder/"simulation.log",("COPY_","KV_COPY_","MEM ch"))
            raw=next(l for l in logs if l.startswith("COPY_METRICS ")).split()[1:]
            raw_feeder=next(l for l in logs if l.startswith("COPY_FEEDER ")).split()[1:]
            fields=("descriptors","core_cycles","source_reads","destination_rmw_reads","logical_writes","native_read_beats",
                    "native_write_beats","strobed_bytes","native_command_stall_channel_cycles","rejections_checked")
            require(list(map(int,raw))==[case[f] for f in fields] and
                    list(map(int,raw_feeder))==[int(feeder=="PicoRV32"),case["issue_to_consume_cycles"],case["descriptor_idle_cycles"],
                                                case["cq_backpressure_cycles"],case["rv32_retired_instructions"]] and
                    "KV_COPY_RTL_PASS" in logs,"Copy statistics do not match raw counters")
            row=dict(frontend=feeder,seed=seed,case=name,matched_tokens=case.get("matched_tokens"),
                     valid_bytes=case["valid_bytes"],**{f:case[f] for f in fields},
                     issue_to_consume_cycles=case["issue_to_consume_cycles"],descriptor_idle_cycles=case["descriptor_idle_cycles"],
                     cq_backpressure_cycles=case["cq_backpressure_cycles"],rv32_instructions=case["rv32_retired_instructions"],
                     image_sha256=case["actual_image_sha256"])
            rows.append(row)
            by_run[key][name]=row
    seeds=sorted({seed for _,seed in keys})
    require(len(seeds)>=3 and keys=={(f,s) for f in ("ideal","PicoRV32") for s in seeds},"Need matched feeder seeds")
    flat_build=receipt(archive,"copy/flat-only-build",a.flat_build)
    flat_run=receipt(archive,"copy/flat-only-check",a.flat_check)
    require(not flat_build["enable_2d"] and flat_run["build_sha256"]==sha(a.flat_build/"summary.json") and
            flat_run["fixture_sha256"]==sha(a.copy_fixture/"summary.json") and not flat_run["enable_2d"],
            "Wrong hardware in the flat-only ablation")
    require({r["name"] for r in flat_run["cases"]}=={name for name,c in case_index.items() if c["mode"]!="strided"},
            "Missing flat-only numerical cases")
    for case in flat_run["cases"]:
        name=case["name"]
        require(sha(a.flat_check/name/"dram_out_0.bin")==case["actual_image_sha256"]==case_index[name]["expected_image"] and
                sha(a.flat_check/name/"simulation.log")==case["log_sha256"],"Flat-only model output differs")
        numeric_log(archive,"copy/flat-only-check/"+name+".log",a.flat_check/name/"simulation.log",
                    ("COPY_","KV_COPY_","MEM ch"))
    contrasts=[]
    for feeder in ("ideal","PicoRV32"):
        for k in (49,14):
            samples=[]
            for seed in seeds:
                obs=by_run[feeder,seed]
                full,flat,strided=[obs[f"match-{k}-{v}"] for v in ("full","flat","strided")]
                require(flat["image_sha256"]==strided["image_sha256"] and
                        all(flat[f]==strided[f] for f in ("native_read_beats","native_write_beats","strobed_bytes")),
                        "Flat/2D comparison changes memory work")
                f,p,s=[r["issue_to_consume_cycles"] for r in (full,flat,strided)]
                samples.append(dict(seed=seed,full=f,flat=p,strided=s,full_to_strided=1-s/f,flat_to_strided=1-s/p))
            contrasts.append(dict(frontend=feeder,matched_tokens=k,samples=samples,
                                  median={f:median(x[f] for x in samples) for f in ("full","flat","strided","full_to_strided","flat_to_strided")}))
    write_csv(a.output/"copy-cycles.csv",rows)
    return dict(seeds=seeds,executable_sha256=built["executable_sha256"],firmware_sha256=fw["firmware_sha256"],
                clock="core cycles from first accepted descriptor through last consumed completion, inclusive",contrasts=contrasts)


def plot_copy(a, contrasts):
    from matplotlib.figure import Figure
    fig=Figure(figsize=(8.4,4.2),layout="constrained")
    axes=fig.subplots(1,2,sharey=True)
    policies=("full","flat","strided")
    for ax,matched in zip(axes,(49,14)):
        for j,(feeder,color) in enumerate((("ideal","#8495a6"),("PicoRV32","#276f84"))):
            group=next(r for r in contrasts if r["frontend"]==feeder and r["matched_tokens"]==matched)
            values=[group["median"][p]/1e6 for p in policies]
            x=[k+(j-.5)*.36 for k in range(3)]
            bars=ax.bar(x,values,.34,color=color,label=feeder)
            ax.bar_label(bars,fmt="%.2f",fontsize=8,padding=2)
        ax.set_xticks(range(3),labels=["Full tail","Valid spans","Valid 2-D"])
        ax.set_title(f"{matched} matched tokens")
        ax.set_ylim(0,4.6)
        ax.set_axisbelow(True)
        ax.grid(axis="y",alpha=.20)
        ax.spines[["top","right"]].set_visible(False)
    axes[0].set_ylabel("Million core cycles")
    axes[1].legend(frameon=False,loc="upper right",ncol=2,fontsize=8)
    fig.suptitle("Native KV copy with ideal and firmware descriptor supply")
    fig.savefig(a.output/"copy-cycles.png",dpi=170)


def routed(a,archive):
    result={}
    for path in a.ooc:
        info=read(path/"summary.json")
        name=info["metrics"]["variant"]
        receipt(archive,"ooc/"+name,path,"routed")
        metrics=info["metrics"].copy()
        require(name not in result and sha(path/"routed.dcp")==info["checkpoint_sha256"],"Invalid routed checkpoint")
        for file,digest in info["reports"].items():
            source=path/file
            require(sha(source)==digest,"Route report has changed")
            lines=source.read_text(encoding="utf-8",errors="replace").splitlines()
            portable=[]
            for line in lines:
                # Keep numerical reports portable; the receipt authenticates the original report.
                if re.match(r"^\|?\s*Host\s*:",line):
                    line="| Host : archived build host"
                line=line.replace(str(ROOT),"${WORKSPACE}").replace(ROOT.as_posix(),"${WORKSPACE}")
                portable.append(line)
            add(archive,f"ooc/{name}/{file}",("\n".join(portable)+"\n").encode())
        route=(path/"route.rpt").read_text()
        for key,pattern in (("routable",r"# of routable nets"),("fully_routed",r"# of fully routed nets"),
                            ("routing_errors",r"# of nets with routing errors")):
            metrics[key]=int(re.search(pattern+r"\.*\s*:\s*(\d+)\s*:",route)[1])
        require(metrics["routable"]==metrics["fully_routed"] and metrics["routing_errors"]==0,"Incomplete route")
        result[name]=metrics
    require(set(result)=={"dispatch","flat","strided"},"Missing OOC comparison")
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for opt in ("n0-build","n0-fixture","copy-build","copy-fixture","flat-build","flat-check","firmware","protocol","faults","mutations","output"):
        p.add_argument("--"+opt,type=Path,required=True)
    for opt in ("n0","copy","ooc"):
        p.add_argument("--"+opt,type=Path,nargs="+",required=True)
    p.add_argument("--plot",action="store_true",help="Also render the paired-cycle plot (Matplotlib)")
    a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False)
    with ZipFile(a.output/"raw.zip","x",compression=ZIP_DEFLATED) as archive:
        for label,path,marker in (("dispatch",a.protocol,"N0_PROTOCOL_PASS"),("copy",a.faults,"KV_COPY_FAULTS_PASS")):
            receipt(archive,"checks/"+label,path)
            lines=numeric_log(archive,"checks/"+label+".log",path/"simulation.log",(marker,))
            require(len(lines)==1,"Protocol check did not finish")
        mutations=receipt(archive,"checks/mutations",a.mutations)
        for case in mutations["cases"]:
            text=(a.mutations/case["name"]/"simulation.log").read_text()
            require(case["status"]=="detected" and case["returncode"]!=0 and case["witness"] in text,
                    "Mutation lacks its expected failing assertion")
        summary=dict(status="passed",source_commit=revision(),collector_sha256=sha(Path(__file__)),
                     n0=n0_runs(a,archive),copy=copy_runs(a,archive),ooc=routed(a,archive))
    files=["n0-cycles.csv","copy-cycles.csv","raw.zip"]
    if a.plot:
        plot_copy(a,summary["copy"]["contrasts"])
        files.append("copy-cycles.png")
    summary["outputs"]={name:sha(a.output/name) for name in files}
    save(a.output/"summary.json",summary)
    print("Verified native RTL evidence",summary["outputs"])


if __name__=="__main__":
    main()
