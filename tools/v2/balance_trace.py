"""Intercept the two native GQA rows at openTPU MM, recompute PV and feed the checked result back."""
import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
import struct
import sys
import zlib

from agent_batch_trial import (Config, PROFILE, MODEL, ROOT, corpus, digest, fresh, image_file, isa,
                               model_image, np, qwen3, ranges, slot_hashes)
from balance_live import Engines
from common import manifest, read, save, sha
from opentpu import fp32 as fp
from w1_rtl import check


PROJECTIONS = ("wq", "wk", "wv", "wo", "wg", "wu", "wd0", "lm_head")


def weight_tile(core, ins, issue, key, engines):
    """Run all four real rows over the first 128 output channels of a W8 instruction."""
    w = ins.w
    addr = (core.reg(ins.ra) + w[0]) & 0xffffffff
    scale_addr = (core.reg(ins.rb) + w[1]) & 0xffffffff
    out = (core.reg(ins.rc) + w[2]) & 0xffffffff
    kb, ab = w[3] >> 16 & 255, w[5] >> 24
    check((w[5] >> 16 & 255) == 4 and w[3] & 65535 >= 128 and 0 < kb <= 16 and
          (ins.flags >> isa.WF_SHIFT & 3) == isa.W8 and not (ins.flags & (isa.F_UNIT | isa.F_ASCALE | isa.F_PAIR)),
          f"Invalid W8 tile {key}")
    n = kb * 128
    a = core.act[:4, ab*128:ab*128+n].view(np.int8)
    da = core.adoff[:4, ab:ab+kb].reshape(4, -1)
    weights = np.lib.stride_tricks.as_strided(core.dram[addr:], (128, n), (w[4], 1)).view(np.int8)
    sw, dw, _ = core._mx_scales(isa.W8, scale_addr, w[6], 128, kb, w[3] >> 24, False, bool(ins.flags & isa.F_RSC))
    dw = dw[:, :, 0].T
    check(int(dw.max()) <= 31, "Invalid W8 exponent")
    scales = sw.astype("<f4").tobytes() + dw.astype("u1").tobytes()
    gold = np.zeros((4, 128), dtype=np.int64)
    for t in range(0, n, 32):
        prod = a[:, t:t+32].astype(np.int32) @ weights[:, t:t+32].astype(np.int32).T
        shift = 16 - da[:, t//32, None].astype(np.int64) - dw[None, t//128, :]
        gold += np.where(shift >= 0, prod.astype(np.int64) << np.maximum(shift, 0), 0)
    got = np.empty_like(gold)
    for rows in (1, 2):
        for start in range(0, 4, rows):
            pred, exp, sums = (np.zeros((2, size), dtype=typ)
                               for size, typ in ((n, "i1"), (n//32, "u1"), (128, "<i8")))
            pred[:rows] = a[start:start+rows]
            exp[:rows] = da[start:start+rows]
            sums[:rows] = gold[start:start+rows]
            buf = engines.projection((*key, rows, start), pred, exp, weights.T, scales, sums.tobytes())
            if rows == 2:
                got[start:start+2] = np.frombuffer(buf, "<i8").reshape(2, 128)
    indices = out + np.arange(4)[:, None]*(w[5] & 65535) + np.arange(128)
    y = fp.mul(fp.mul(fp.i2f(got), sw[None, :]), fp.mul(core.ascale[:4, ab, None], np.float32(2.**-16)))
    if ins.flags & isa.F_ACC:
        y = fp.add(y, core.tget(indices))
    issue(ins)
    check(np.array_equal(y.view(np.uint32), core.tget(indices).view(np.uint32)), "W8 rescale mismatch")
    core.tput(indices, y)


def replay(folder, name, records, engines):
    meta = read(folder / "summary.json")
    layout = read(folder / "layout.json")
    requests = read(folder / "requests.json")
    check(meta["status"] == "passed" and meta["checkpoint_sha256"] == sha(folder / "checkpoint.bin"),
          "Wrong native checkpoint")
    check(requests == corpus([requests[i]["member"] for i in (0, 2)]), "Changed task tokens")
    cfg = Config(**read(PROFILE)["architecture"])
    machine = fresh(cfg, model_image(cfg, qwen3.Spec.from_hf(MODEL), 4))
    area = layout["area"]
    image_file(folder / "checkpoint.bin", machine, area["end"], load=True)
    core = machine.backend.machine.slices[0]
    raw_mm = core._mm
    targets = {base + head * 135168 + 67584: (slot, layer, head)
               for slot, parts in enumerate(layout["slots"])
               for layer, (base, _) in enumerate(parts) for head in range(8)}
    counts, shifts, visited = Counter(), Counter(), set()

    table = ranges(machine.image)
    starts = [row[0] for row in table]
    projections = set()

    def checked_mm(ins):
        w = ins.w
        addr = (core.reg(ins.ra) + w[0]) & 0xffffffff
        if addr not in targets:
            _, end, level, kind = table[bisect_right(starts, addr)-1]
            if (engines and level in (-1, 0) and kind in PROJECTIONS and
                    (step, kind) not in projections and addr < end):
                projections.add((step, kind))
                return weight_tile(core, ins, raw_mm, (name, step, PROJECTIONS.index(kind)), engines)
            return raw_mm(ins)
        slot, layer, head = targets[addr]
        num = positions[slot] + 1
        block, stride = w[5] >> 24, w[5] & 65535
        check((w[3] & 65535, w[3] >> 16 & 255, w[4], w[5] >> 16 & 255) == (128, 2, 256, 2)
              and ins.flags & isa.F_UNIT and (ins.flags >> isa.WF_SHIFT & 3) == isa.W8,
              "Unsupported native MM")
        out = (core.reg(ins.rc) + w[2]) & 0xffffffff
        ix = out + np.arange(2)[:, None] * stride + np.arange(128)
        v = core.dram[addr:addr + 32768].view(np.int8).reshape(128, 256).T
        p = core.act[:2, block * 128:block * 128 + 256].view(np.int8)
        offsets = core.adoff[:2, block:block + 2].reshape(2, 8)
        check(0 < num <= 256 and not p[:, num:].any(), "Illegal masked tail")
        # Only the valid prefix in token-major order participates. No full VT reads or padding.
        acc = np.zeros((2, 128), dtype=np.int64)
        for begin in range(0, num, 32):
            end = min(begin + 32, num)
            part = p[:, begin:end].astype(np.int32) @ v[begin:end].astype(np.int32)
            da = offsets[:, begin // 32].astype(np.int64)
            shifts.update(map(int, da))
            acc += np.where(da[:, None] <= 16, part.astype(np.int64) << np.maximum(16 - da[:, None], 0), 0)
        if engines is not None:
            key = (name, step, slot, layer, head)
            acc = np.frombuffer(engines.exchange(key, p, offsets, v, num, acc.astype("<i8").tobytes()),
                                dtype="<i8").reshape(2, 128)
        value = fp.mul(fp.i2f(acc), fp.mul(core.ascale[:2, block, None], np.float32(2.0**-16)))
        if ins.flags & isa.F_ASCALE:
            scale = (core.reg(ins.rb) + w[1]) & 0xffffffff
            value = fp.add(fp.mul(core.tget(ix), core.tget(scale + np.arange(2))[:, None]), value)
        elif ins.flags & isa.F_ACC:
            value = fp.add(core.tget(ix), value)
        raw_mm(ins)
        check(np.array_equal(core.tget(ix).view(np.uint32), value.view(np.uint32)), "PV bit mismatch")
        core.tput(ix, value)
        key = (step, slot, layer, head)
        check(key not in visited, "Duplicate PV")
        visited.add(key)
        counts.update(mm=1, native_read=32768, active_read=num * 128, outputs=256)
        # Deterministic layer and head holdout. Retain only derived operands, never weights.
        if layer in (0, 13, 27) and head in (0, 7):
            payload = (p[:, :num].tobytes() + offsets.astype("u1").tobytes() + v[:num].tobytes()
                       + acc.astype("<i8").tobytes())
            records.extend(struct.pack("<6BH", name, step, slot, layer, head, 2, num) + payload)

    core._mm = checked_mm
    observed = []
    gold = {(x["step"], x["slot"]): x for x in meta["arms"]["reference"]["observations"]}
    tokens = [x["tokens"][-1] for x in requests]
    for launch in meta["arms"]["batch"]["launches"]:
        step, positions = launch["step"], launch["positions"]
        check(launch["slots"] == [0, 1, 2, 3] and launch["tokens"] == tokens, "Unpaired request")
        machine.backend.write(0, area["tin"], np.asarray(tokens, dtype="<f4"))
        machine.backend.write(0, area["step"], np.asarray([step, step], dtype="<f4"))
        program = folder / "programs" / (launch["program"] + ".bin")
        check(sha(program) == launch["program"], "Wrong program")
        code = [isa.Instr.decode(x) for x in np.fromfile(program, dtype="<u4").reshape(-1, 8)]
        machine.backend.run([code])
        lengths = [p + 1 for p in positions]
        hashes = slot_hashes(machine, layout["slots"], lengths)
        tokens = []
        for i in range(4):
            logits = machine.backend.read(0, layout["logits"] + i * layout["vocab"] * 4, layout["vocab"] * 4)
            token = int(struct.unpack("<f", machine.backend.read(0, area["tout"] + i * 4, 4).tobytes())[0])
            g = gold[step, i]
            check((digest(logits.tobytes()), token, *hashes[i]) ==
                  (g["logits"], g["token"], g["slot_sha256"], g["effective_kv"]), "Changed feedback")
            tokens.append(token)
            observed.append(g)
    if engines:
        check(len(projections) == 16, "Missing native dense projections")
    check(len(visited) == 1792, "Expected 2 steps x 4 workers x 28 layers x 8 heads")
    return dict(counts=dict(counts), shifts=dict(sorted(shifts.items())), observations=observed,
                launches=meta["arms"]["batch"]["launches"], checkpoint=meta["checkpoint_sha256"],
                inputs={k: sha(folder / k) for k in ("layout.json", "requests.json", "summary.json")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--primary", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    parser.add_argument("--rtl", type=Path, help="Directory of verified Verilator builds")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    files = [ROOT / f"tools/v2/{k}.py" for k in ("balance_trace", "balance_live", "balance_rtl", "agent_batch_trial", "common")]
    report = manifest(files + [PROFILE, ROOT / "vendor/openTPU/opentpu/isasim.py",
                               ROOT / "evidence/v2/first-round/traces.zip"])
    report.update(command=["python", *sys.argv], status="running", runs=[])
    records = bytearray(b"RKV-PV1\0")
    try:
        with (Engines(args.rtl) if args.rtl else nullcontext()) as engines:
            for i, folder in enumerate((args.primary, args.holdout)):
                record = replay(folder, i, records, engines)
                report["runs"].append(record)
                print(folder, record["counts"], flush=True)
        if engines is not None:
            path = args.output / "pv-live.zip"
            engines.save(path)
            report.update(engine_sha256=sha(args.rtl / "pv-rtl.json"), commands=engines.operations,
                          live_sha256=sha(path), selected="shared", weight_commands=engines.mm_count,
                          projections=PROJECTIONS)
        data = zlib.compress(records, level=9)
        (args.output / "pv.zlib").write_bytes(data)
        report.update(status="passed", sha256=digest(data), raw_sha256=digest(records))
    except Exception as err:
        report.update(status="failed", error=repr(err))
        raise
    finally:
        save(args.output / "capture.json", report)


if __name__ == "__main__":
    main()
