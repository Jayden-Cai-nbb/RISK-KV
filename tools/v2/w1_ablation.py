"""Run paired full W1 measurements of firmware flat spans, firmware 2-D and the automatic walker."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import subprocess
import sys

from common import ROOT, manifest, read, save, sha
from n0_rtl import compile_sim
from w1_rtl import PROFILE_FIELDS, RESTORE_PATHS, check
from w1_traffic import BASIS, expected_traffic

PATHS = ("flat", "strided", "auto")


def probe_rom(firmware, path, first, second):
    # Only the prefilled local command table differs from production. The
    # directed fixture acknowledges compute and observes two real restore ACKs.
    commands = []
    def append(op, slot, gen, count=0, pos=0, peer=0):
        commands.append((len(commands)+1, op | (slot<<2), gen, peer, pos, count, 0, 0, 0, 0))
    append(0, 0, 1)
    for pos in range(0, first, 4):
        append(1, 0, 1, min(first-pos, 4), pos)
    append(0, 1, 1)
    append(2, 1, 1, first, peer=1)
    append(3, 0, 1)
    append(0, 0, 2)
    append(2, 0, 2, second, peer=1)
    words = [len(commands), 151643, 151645, 151936, *(v for row in commands for v in row)]
    rom = (firmware / "firmware.hex").read_text().splitlines()
    check(len(rom) == 16384 and 0x8000+4*len(words)<0xd000, "Invalid local ROM")
    rom[8192:8192+len(words)] = [f"{word:08x}" for word in words]
    path.write_text("\n".join(rom)+"\n", encoding="ascii")


def qualify(args):
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    sources = [ROOT / name for name in ("vendor/picorv32/picorv32.v", "rtl/v2/rkv_kv_copy.sv",
               "rtl/v2/rkv_context_control.sv", "rtl/v2/rkv_context_maintenance.sv", "rtl/v2/rkv_context_mmio.sv",
               "rtl/v2/rkv_v2_rv32.sv","tb/v2/w1_rv32.sv", "tb/v2/w1_restore_monitor.sv", "tb/v2/tb_w1_restore_port.sv")]
    fw = read(args.firmware / "summary.json")
    check(fw["status"]=="passed" and sha(args.firmware/"firmware.bin")==fw["firmware_sha256"] and
          sha(args.firmware/"firmware.hex")==fw["hex_sha256"], "Unverified firmware")
    geometry = read(args.fixture/"layout.json")
    report = manifest([Path(__file__), ROOT/"tools/v2/w1_traffic.py"])
    report.update(status="running", firmware_sha256=fw["firmware_sha256"],
                  layout_sha256=sha(args.fixture/"layout.json"), cases=[])
    try:
        exe = compile_sim(args, out, report, "tb_w1_restore_port", sources)
        cases = [(path, first, second, 0) for path in PATHS for first, second in ((49,14),(512,257),(256,1))]
        cases += [(path,49,14,fault) for path in PATHS for fault in (1,2,3) if path!="auto" or fault==3]
        for path, first, second, fault in cases:
            rom = out/f"table-{first}-{second}.hex"
            if not rom.exists():
                probe_rom(args.firmware, rom, first, second)
            log = out/f"{path}-{first}-{second}-{fault}.log"
            mode = RESTORE_PATHS.index(path)
            cmd = [str(exe),f"+firmware={rom}",f"+first={geometry['first']}",f"+stride={geometry['stride']}",
                   f"+length={first}",f"+mode={mode}",f"+fault={fault}"]
            with log.open("x") as stream:
                subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, check=True, timeout=150)
            lines = [line.split() for line in log.read_text().splitlines()]
            held = 64 if fault==3 else 0
            check(["PORT_PASS",str(mode),str(fault),str(held)] in lines, "Missing probe result")
            acks = [list(map(int,row[1:])) for row in lines if row and row[0]=="PORT_ACK"]
            costs = {int(row[1]): {**dict(zip(PROFILE_FIELDS,map(int,row[2:-1]),strict=True)),
                                   "traffic_digest":int(row[-1])} for row in lines if row and row[0]=="W1_PROFILE"}
            restores = []
            for tag, op, slot, gen, count, status in acks:
                if op!=2:
                    continue
                cost = costs[tag]
                check(cost["fences"]==1,"Completion missed the retirement fence")
                if status==0:
                    want = expected_traffic(geometry,slot,count,path)
                    for key in ("copy_descriptors","vertical_descriptors","source_reads","destination_rmw_reads",
                                "copy_writes","traffic_digest"):
                        check(cost[key]==want[key],f"{log.name} tag {tag}: {key} disagrees with layout")
                elif status==2:
                    check(fault in (1,2) and cost["segment_submissions"]==1 and cost["copy_descriptors"]==0 and
                          cost["source_reads"]==cost["copy_writes"]==0 and cost["traffic_digest"]==BASIS,
                          "Invalid offset/shape performed work")
                elif status==3:
                    check(fault==3 and cost["copy_descriptors"]==1 and cost["copy_writes"]==first,
                          "Cancelled transfer did not stop at the accepted K descriptor")
                else:
                    raise ValueError("Unexpected restore rejection")
                restores.append(dict(tag=tag,slot=slot,gen=gen,count=count,status=status,profile=cost))
            expected = [2] if fault in (1,2) else ([3,0,0] if fault==3 else [0,0])
            check([r["status"] for r in restores]==expected,"Unqualified probe sequence")
            if fault==3:
                at = next(i for i,r in enumerate(acks) if r[-1]==3)
                check([(r[1],r[3],r[-1]) for r in acks[at:at+5]]==
                      [(2,1,3),(0,2,1),(3,1,0),(0,2,0),(2,2,0)],"Wrong retry owner")
            report["cases"].append(dict(path=path,lengths=[first,second],fault=fault,hold_cycles=held,
                                        restores=restores,log=log.name,log_sha256=sha(log),rom_sha256=sha(rom)))
            save(out/"summary.json",report)
            print(log.stem,"passed",flush=True)
        report["status"]="passed"
    except BaseException as exc:
        report.update(status="failed",error=str(exc))
        raise
    finally:
        save(out/"summary.json",report)


def run_matrix(args):
    check(args.jobs > 0 and len(set(args.seeds)) == len(args.seeds), "Invalid concurrency or duplicated seed")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    # A stopped verifier releases the OS lock. Finished cases can then be reused
    # while a failed attempt and its first mismatching snapshot stay intact.
    with (out / ".matrix.lock").open("a+b") as guard:
        try:
            if os.name=="nt":
                import msvcrt
                guard.seek(0)
                msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(guard,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError(f"A measurement already owns {out}") from error
        run_cases(args,out)


def run_cases(args, out):
    identity = {key: sha(getattr(args, key) / "summary.json") for key in ("build", "firmware", "fixture")}
    fw_hash = read(args.firmware / "summary.json")["firmware_sha256"]
    config = dict(inputs=identity, seeds=args.seeds, stall=args.stall, paths=list(PATHS))
    matrix = out / "matrix.json"
    if matrix.exists():
        check(read(matrix)["config"] == config, "Existing matrix has different inputs or memory conditions")
    report = dict(config=config, status="running", runs={}, locations={})
    save(matrix, report)

    def measure(seed, path):
        key = f"{seed}-{path}"
        attempt = 0
        while True:
            directory = out / (key if attempt==0 else f"{key}-retry-{attempt}")
            result = directory / "summary.json"
            log_file = out / (directory.name+".log")
            if not directory.exists() and not log_file.exists():
                break
            if result.exists():
                existing = read(result)
                if existing["status"]=="passed":
                    check(existing["restore_path"]==path and existing["mode"]=="restore" and
                          not existing["inject_cancel"] and existing["seed"]==seed and
                          existing["stall_percent"]==args.stall and existing["build_sha256"]==identity["build"] and
                          existing["fixture_sha256"]==identity["fixture"] and existing["firmware_sha256"]==fw_hash and
                          existing["log_sha256"]==sha(directory/"simulation.log"),f"Changed cached case {directory}")
                    return key, directory.name, sha(result)
            attempt += 1
        command = [sys.executable, "-B", str(ROOT / "tools/v2/w1_rtl.py"), "run", "--mode", "restore",
                   "--restore-path", path, "--seed", str(seed), "--stall", str(args.stall),
                   "--build", str(args.build.resolve()), "--fixture", str(args.fixture.resolve()),
                   "--firmware", str(args.firmware.resolve()), "--output", str(directory)]
        with log_file.open("x", encoding="utf-8") as log:
            subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
        return key, directory.name, sha(result)

    try:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = {pool.submit(measure, seed, path):f"{seed}-{path}" for seed in args.seeds for path in PATHS}
            for future in as_completed(futures):
                try:
                    key, location, digest = future.result()
                    report["runs"][key] = digest
                    report["locations"][key] = location
                    print(key, "passed", flush=True)
                except Exception as error:
                    report.setdefault("errors",{})[futures[future]] = str(error)
                save(matrix, report)
        check(not report.get("errors"),"One or more W1 runs failed; see per-case logs")
        report["status"] = "passed"
    except BaseException as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        save(matrix, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run")
    for name in ("build", "fixture", "firmware", "output"):
        run.add_argument("--" + name, type=Path, required=True)
    run.add_argument("--seeds", nargs="+", type=int, default=[7440, 7441, 7442])
    run.add_argument("--stall", type=int, choices=range(100), metavar="0..99", default=10)
    run.add_argument("--jobs", type=int, default=1)
    probe = commands.add_parser("probe", help="Run the deployed CPU, MMIO and restore controller with a short service fixture")
    for name in ("fixture","firmware","output"):
        probe.add_argument("--"+name,type=Path,required=True)
    probe.add_argument("--jobs",type=int,default=4)
    probe.set_defaults(threads=1)
    report = commands.add_parser("collect", help="Audit full numerical/traffic receipts and compare matched W1 cases")
    for name in ("fixture","firmware","build","tokenizer","probe","matrix","output"):
        report.add_argument("--"+name,type=Path,required=True)
    report.add_argument("--formal",type=Path,help="Include the maintenance service/flush induction receipt")
    report.add_argument("--plot",action="store_true")
    verify=commands.add_parser("verify",help="Recheck a compact published bundle using only Python's standard library")
    verify.add_argument("--evidence",type=Path,required=True)
    args = parser.parse_args()
    if args.action=="collect":
        from w1_ablation_report import collect
        collect(args,PATHS)
    elif args.action=="verify":
        from w1_ablation_report import verify_bundle
        print(verify_bundle(args.evidence))
    else:
        {"run": run_matrix, "probe": qualify}[args.action](args)


if __name__ == "__main__":
    main()
