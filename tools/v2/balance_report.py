"""Package or replay operator, bus and lockstep results without a CUDA or RTL dependency."""
import argparse
from collections import defaultdict
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import shutil
from statistics import median
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from balance_rtl import ARMS
from balance_vectors import make_vectors, native
from common import ROOT, manifest, read, save, sha

BASE = ROOT / "evidence/v2"
PLAN = ROOT / "configs/v2/balance-holdout.json"
ARCHIVES = ("pv.zlib", "capture.json", "pv-live.zip", "pv-rtl.json", "pv-rtl.zip", "avx.json", "avx.csv", "devices.zip", "formal.zip")
MODELS = ("q3", "smol", "q25")
MODES = ("cudnn", "grouped", "v8", "k8", "int8")


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def sources(record):
    for file, digest in record["sources"].items():
        check(sha(ROOT / file) == digest, f"Changed source {file}")


def table(rows):
    s = io.StringIO()
    writer = csv.DictWriter(s, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: round(v, 7) if type(v) is float else v for k, v in row.items()})
    return s.getvalue().encode("utf-8")


def read_csv(z, filename):
    return [{k: v if k == "setting" else int(v) for k, v in row.items()}
            for row in csv.DictReader(io.StringIO(z.read(filename).decode()))]


def perf(rows):
    total = lambda k: sum(r[k] for r in rows)
    cycles, reads, writes = (total(k) for k in ("cycles", "reads", "writes"))
    n = total("n")
    beats = reads + writes
    return dict(commands=len(rows), valid_positions=n, cycles=cycles, reads=reads, writes=writes,
                transfer_bytes=beats*64, port_busy=beats/cycles, beats_per_valid_position=beats/n,
                append_efficiency=len(rows)/writes, blocked=total("stalls"), credit=total("credit"),
                starved=total("starved"), mac_equiv_per_cycle=128*n/cycles)


def validate_rtl(folder):
    capture, rtl, avx = [read(folder / f) for f in ("capture.json", "pv-rtl.json", "avx.json")]
    for record in (capture, rtl, avx):
        sources(record)
    check(sha(folder / "pv-rtl.json") == capture["engine_sha256"] and capture["selected"] == "shared"
          and capture["commands"] == 3584, "Wrong co-simulation")
    check(sha256(make_vectors(folder)).hexdigest() == rtl["input"] == avx["input"], "Unpaired stimuli")
    for file, digest in (("pv-live.zip", capture["live_sha256"]), ("pv-rtl.zip", rtl["archive_sha256"]),
                         ("avx.csv", avx["table"])):
        check(sha(folder / file) == digest, f"Changed {file}")
    check(set(rtl["arms"]) == set(ARMS), "Missing arm")
    for i, key in enumerate(("four-worker-batch", "resource-model/heldout")):
        with ZipFile(BASE / key / "raw.zip") as reference:
            old = json.loads(reference.read("isa/summary.json"))
            new = capture["runs"][i]
            check(new["checkpoint"] == old["checkpoint_sha256"]
                  and new["observations"] == old["arms"]["reference"]["observations"]
                  and new["launches"] == old["arms"]["batch"]["launches"],
                  f"Unpaired reference {key}")
    summary, sweep, identities = [], [], {}
    with ZipFile(folder / "pv-live.zip") as live, ZipFile(folder / "pv-rtl.zip") as raw:
        for name, arm in rtl["arms"].items():
            check(raw.read(name + "/sim.log").startswith(b"PASS "), f"Missing simulation {name}")
            mapped = raw.read(name + "/map.log").decode()
            stat = mapped.rsplit("=== rkv_pv_stream ===", 1)[1]
            cells = {k: int(n) for k, n in re.findall(r"^\s+(\w+)\s+(\d+)\s*$", stat, re.M)}
            check(cells == arm["cells"] and cells["DSP48E2"] == 128 and
                  sum(v for k, v in cells.items() if k.startswith("LUT")) == arm["lut"] and
                  "Found and reported 0 problems" in mapped, "Incorrect resource count")
            traces = read_csv(raw, name + "/cases.csv")
            check(len(traces) == 16*256 + 24, "Missing ablations or recovery cases")
            safety = traces[16*256:]
            check([r["kill"] for r in safety] == [1, 0]*4 + [2, 0]*4 + [3, 0]*4 and
                  all(r["first_output"] > r["last_retire"] >= 128 for r in safety if r["kill"]),
                  "Bad retirement barrier")
            grouped = defaultdict(list)
            for r in traces[:16*256]:
                key = (r["setting"], r["seed"], r["tag"])
                ident = tuple(r[k] for k in ("corpus", "step", "slot", "layer", "head", "half", "n"))
                check(identities.setdefault(key, ident) == ident, "Unpaired bus samples")
                c = r["corpus"]
                label = ("workers", "gsm", "length", "density")[c]
                sample = r["step"] if c >= 2 else 0
                grouped[label, sample, r["setting"]].append(r)
            for (family, sample, bus), rows in sorted(grouped.items()):
                sweep.append(dict(arm=name, family=family, sample=sample, bus=bus, **perf(rows)))
            full = read_csv(live, name + ".csv")
            check(len(full) == 7168, "Missing native commands")
            for i, record in enumerate(capture["runs"]):
                rows = [x for x in full if x["corpus"] == i]
                tags = {(x["step"], x["slot"], x["layer"], x["head"], x["half"]) for x in rows}
                check(len(tags) == len(rows) == 3584 and record["counts"]["mm"] == 1792, "Missing head")
                check(all(x["n"] == record["launches"][x["step"]]["positions"][x["slot"]] + 1
                          and x["first_output"] > x["last_retire"] for x in rows), "Bad slot or early publication")
                count = perf(rows)
                check(count["valid_positions"] * 64 == record["counts"]["active_read"], "Work mismatch")
                summary.append(dict(arm=name, corpus=i, lut=arm["lut"], ff=arm["ff"], **count))
        samples = read_csv(live, "projection.csv")
        check(capture["weight_commands"] == 192 and len(samples) == 384, "Missing W8 projection")
        weights = []
        for op, label in enumerate(capture["projections"]):
            for width in (1, 2):
                rows = [r for r in samples if r["op"] == op and r["rows"] == width]
                keys = {(r["corpus"], r["step"], r["first"], r["half"]) for r in rows}
                check(keys == {(d, t, i, h) for d in (0,1) for t in (0,1)
                               for i in range(0,4,width) for h in (0,1)}
                      and all(r["writes"] == 0 and r["last_retire"] == 0 for r in rows),
                      "Read-only weight mode coverage")
                n = rows[0]["n"]
                check(n in (384,1024,2048) and all(r["n"] == n for r in rows), "Projection K mismatch")
                cycles = sum(x["cycles"] for x in rows)
                lines = sum(x["reads"] for x in rows)
                weights.append(dict(op=label, rows=width, k=n, cycles=cycles, reads=lines,
                                    scale_reads=len(rows)*(4+n//128), macs=4*4*128*n,
                                    useful_mac_per_cycle=4*4*128*n/cycles, port_busy=lines/cycles))
    check(len(identities) == 16*256, "Incomplete grid")
    with (folder / "avx.csv").open(encoding="utf-8") as f:
        timing = list(csv.DictReader(f))
    check(len(timing) == 128*15 and avx["result"].startswith("PASS "), "Incomplete vector runs")
    cpu = []
    for c in (0, 1):
        cases = defaultdict(list)
        for r in timing:
            if int(r["corpus"]) == c:
                cases[int(r["case"])].append(r)
        check(len(cases) == 48 and all(len(v) == 15 for v in cases.values()), "Incomplete AVX2 groups")
        cpu.append({k: sum(median(float(r[k]) for r in v) for v in cases.values()) / len(cases)
                    for k in ("native_ns", "stripe_ns", "row_ns", "skip_ns")})
    return summary, sweep, cpu, weights


def phase(row):
    times = {k: median(v) for k, v in row["samples"].items()}
    check(times == row["ms"] and all(t > 0 for t in times.values()), "Changed device samples")
    return times


def choice(group, name, precision, subset):
    opts = {r["mode"]: phase(r) for r in group}
    check(set(opts) == (set(MODES) if subset == "grid" else {"cudnn", "grouped"}), "Missing device arm")
    mode = min(("cudnn", "grouped"), key=lambda k: opts[k]["full"])
    r = next(r for r in group if r["mode"] == mode)
    t = opts[mode]
    n, b = r["prefix"] + 1, r["batch"]
    rho = r["kv_bytes"] / r["weight_bytes"]
    pred = "attention" if rho >= 1 else "linear"
    actual = "attention" if t["attention"] < t["linear"] else "linear"
    return dict(model=name, dtype=precision, subset=subset, batch=b, tokens=n, backend=mode,
                weight_bytes=r["weight_bytes"], kv_bytes=r["kv_bytes"], rho=rho,
                prediction=pred, larger=actual, full_ms=t["full"],
                attention_pct=100 * (1 - t["attention"]/t["full"]),
                linear_pct=100 * (1 - t["linear"]/t["full"]), output_tok_s=1000*b/t["full"],
                **{k + "_ms": opts[k]["full"] if k in opts else "" for k in MODES})


def devices(folder):
    points, checks, real, pinned = [], [], [], {}
    with ZipFile(folder / "devices.zip") as z:
        for name in MODELS:
            plan = next(r for r in read(PLAN)["cases"] if r["model"] == name)
            pinned[name] = sha256(z.read(name + "-bf16.json")).hexdigest() == plan["calibration_sha256"]
            for part in ("bf16", "fp16", "holdout", "long"):
                d = json.loads(z.read(name + "-" + part + ".json"))
                sources(d)
                check(d["status"] == "passed" and d["model"]["revision"] == plan["revision"], "Wrong model")
                if part == "long":
                    for label, batch in d["batches"].items():
                        rows = {r["mode"]: r for r in batch["rows"]}
                        check(len(batch["lengths"]) == 4 and rows["ragged"]["max_abs"] == 0,
                              "Ragged result changed")
                        lens = batch["lengths"]
                        real.append(dict(model=name, batch=label, tokens=sum(lens), padded_tokens=max(lens)*4,
                                 **{k + "_ms": phase(r)["full"] for k, r in rows.items()},
                                 **{k + "_matches": r["hf"]["matches"] for k, r in rows.items()}))
                    continue
                groups = defaultdict(list)
                for row in d["rows"]:
                    groups[row["batch"], row["prefix"] + 1].append(row)
                if part == "holdout":
                    expected = {(plan["batch"], e["tokens"]): e for e in plan["grid"]}
                    check(set(groups) == set(expected), "Unplanned holdout")
                    for key, rows in groups.items():
                        pt = choice(rows, name, "bf16", "holdout")
                        check((pt["rho"], pt["prediction"]) == (expected[key]["rho"], expected[key]["prediction"]),
                              "Post-hoc prediction")
                        points.append(pt)
                else:
                    check(len(d["real"]) == 24 and len(groups) == 19 and not d["quick"]
                          and max(d["sanity"].values()) < .003, "Insufficient quality controls")
                    for mode in MODES:
                        rp = d["real"]
                        checks.append(dict(model=name, dtype=part, mode=mode,
                            matches=sum(r[mode]["matches"] for r in rp),
                            vs_grouped=sum(r[mode]["top"] == r["grouped"]["top"] for r in rp),
                            worst_cos=min(r[mode]["cos_min"] for r in rp),
                            max_abs_attention=d["sanity"][mode]))
                    points.extend(choice(rows, name, part, "grid") for rows in groups.values())
    check(len(points) == 129 and len(real) == 9 and len(checks) == 30, "Missing device window")
    return points, checks, real, pinned


def pack(args):
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    for directory, files in ((args.capture, ARCHIVES[:3]), (args.rtl, ARCHIVES[3:5]), (args.cpu, ARCHIVES[5:7])):
        for file in files:
            shutil.copyfile(directory / file, out / file)
    with ZipFile(out / "formal.zip", "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr("proof.log", args.formal.read_bytes().replace(str(ROOT).encode(), b"<root>"))
    with ZipFile(out / "devices.zip", "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
        seen = set()
        for file in args.gpu:
            r = read(file)
            name = next(k for k, v in {"q3":"Qwen/Qwen3-0.6B", "q25":"Qwen/Qwen2.5-0.5B-Instruct",
                                        "smol":"HuggingFaceTB/SmolLM2-135M-Instruct"}.items() if v == r["model"]["id"])
            part = ("long" if "batches" in r else "holdout" if "dtype" not in r
                    else "bf16" if r["dtype"] == "torch.bfloat16" else "fp16")
            check((name, part) not in seen, "Duplicate device run")
            seen.add((name, part))
            z.write(file, name + "-" + part + ".json")


def burst_sensitivity(folder):
    """Aligned, perfectly coalesced sector lower bound. Frame size is 16 positions."""
    results = []
    cases = list(native(folder))
    for family in (0, 1):
        for width in (1, 2, 4, 8, 16):
            dense = sparse = 0
            for key, n, prob, shifts, _, _ in cases:
                if key[0] != family:
                    continue
                groups = (n + 31) // 32
                active = {i//width for i in range(n-1) if any(
                    prob[h*n+i] and shifts[h*groups+i//32] <= 16 for h in range(2))}
                dense += (n - 1 + width - 1)//width
                sparse += len(active)
            results.append(dict(corpus=family, bytes=width*64, dense_bursts=dense*2,
                                sparse_bursts=sparse*2, saved_pct=100*(1-sparse/dense)))
    return results


def audit(folder):
    with ZipFile(folder / "formal.zip") as z:
        proof = z.read("proof.log").decode()
        check("SAT proof finished - no model found: SUCCESS!" in proof and
              all(re.search(r"52\s+\\saw_" + k + r"\s+1\s+1\s+1", proof) for k in ("success", "cancel", "fault")),
              "Missing safety proof or covers")
    summary, sweep, cpu, weights = validate_rtl(folder)
    points, checks, real, pinned = devices(folder)
    old = read(BASE / "four-worker-batch/summary.json")["results"]["batch"]
    data = read(folder / "capture.json")["runs"][0]["counts"]
    old_v = data["native_read"] + data["mm"] * 128 * 64
    new_v = next(r["transfer_bytes"] for r in summary if r["arm"] == "row_skip" and r["corpus"] == 0)
    report = dict(cpu_ns=cpu, native=summary, bursts=burst_sensitivity(folder), discovery_files=pinned,
                  correct_predictions={},
                  native_counterfactual=dict(old_v=old_v, new_v=new_v, total=old["read_bytes"]+old["write_beat_bytes"]))
    for data in points:
        key = data["subset"] + "_" + data["dtype"]
        pair = report["correct_predictions"].setdefault(key, [0, 0])
        pair[0] += int(data["prediction"] == data["larger"])
        pair[1] += 1
    return report, {"projections.csv": table(weights), "bus.csv": table(sweep), "operators.csv": table(points),
                    "quality.csv": table(checks), "long.csv": table(real)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--capture", type=Path)
    p.add_argument("--rtl", type=Path)
    p.add_argument("--cpu", type=Path)
    p.add_argument("--formal", type=Path)
    p.add_argument("--gpu", type=Path, nargs=12)
    args = p.parse_args()
    if args.verify:
        folder = args.verify
        stored = read(folder / "summary.json")
        sources(stored)
        check(all(sha(folder / f) == digest for f, digest in stored["inputs"].items()), "Changed archive")
    else:
        if not all((args.output, args.capture, args.rtl, args.cpu, args.gpu, args.formal)):
            p.error("Supply all run directories and twelve GPU JSON files, or --verify")
        pack(args)
        folder = args.output
    report, files = audit(folder)
    if args.verify:
        check(report == stored["results"] and all((folder / k).read_bytes() == v for k, v in files.items()),
              "Derived report mismatch")
    else:
        for k, v in files.items():
            (folder / k).write_bytes(v)
        record = manifest([Path(__file__).resolve(), PLAN, BASE / "four-worker-batch/summary.json",
                           BASE / "four-worker-batch/raw.zip", BASE / "resource-model/heldout/raw.zip",
                           ROOT / "tools/v2/balance_vectors.py", ROOT / "tools/v2/balance_rtl.py",
                           ROOT / "tb/v2/pv_formal.sv", ROOT / "tb/v2/pv_formal.ys"])
        record.update(command=["python", *sys.argv], results=report, inputs={f: sha(folder / f) for f in ARCHIVES})
        save(folder / "summary.json", record)
    print("Checked device and RTL metrics", report["correct_predictions"])


if __name__ == "__main__":
    main()
