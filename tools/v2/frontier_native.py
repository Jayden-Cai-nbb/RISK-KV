"""Replay stored VT writes and the independent layer-0/head-0 read fixture under striped layouts."""
import argparse
from collections import OrderedDict
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from common import ROOT, manifest, save, sha
from page_reader_report import physical, PAGE_REC, P
from paged_store_trace import location, records, REC
from w1_rtl import check

BASE = ROOT / "evidence/v2"
MASKED = BASE / "paged-native/masked-raw.zip"
STORES = BASE / "paged-native/stores-raw.zip"
READS = BASE / "paged-reader/raw.zip"
VT = 67584
START = 132 * P
WIDTHS = (1, 4, 8, 16, 32, 64)


def stripe(lane, pos, width):
    return (lane // width * P + pos % P) * width + lane % width


def collect_writes():
    with ZipFile(STORES) as z, ZipFile(MASKED) as m:
        cfg = json.loads(z.read("shared/map.json"))
        launches = json.loads(z.read("batch.json"))["launches"]
        stream = m.read("masked.delta")
        check(sha256(stream).hexdigest() == json.loads(m.read("lossless.json"))["delta_sha256"],
              "Wrong native trace")
    table = {(s, p): f for s, p, f, private in cfg["mappings"] if private}
    output, seen = [], set()
    for tag, addr, mask, diff, data in records(stream):
        s, layer, within = location(cfg, addr)
        head, field = divmod(within, REC)
        if not VT <= field < VT + 65536:
            continue
        check(mask.bit_count() == 1 and tag in (1, 2) and head < 8, "Unexpected VT beat")
        tile, local = divmod(field - VT + mask.bit_length() - 1, 32768)
        lane, p = divmod(local, 256)
        pos = tile * 256 + p
        step = launches[tag - 1]
        check(pos == step["positions"][step["slots"].index(s)], "Not an append")
        frame = table[s, pos // P]  # immutable shared pages must never pass this lookup
        base = (frame * 224 + layer * 8 + head) * PAGE_REC + START
        key = (base, pos, lane)
        check(key not in seen, "Duplicate VT byte")
        seen.add(key)
        # The frozen checkpoint zero-fills unallocated positions.
        val = data[(diff & (mask - 1)).bit_count()] if mask & diff else 0
        output.append((tag, base, lane, pos, val))
    check(len(output) == 2 * 4 * 28 * 8 * 128, "Short append trace")
    return output


def collect_reads(writes):
    with ZipFile(READS) as z:
        limits, _, *maps = z.read("shared/maps.txt").decode().splitlines()
        limits = list(map(int, limits.split()))
        table = {(s, p): f for s, p, f in (map(int, row.split()) for row in maps)}
        trace = z.read("traffic.txt").decode().splitlines()[1:]
        memory = {int(a, 16): int(v, 16).to_bytes(64, "little") for a, v in
                  (row.split() for row in z.read("shared/memory.txt").decode().splitlines()[1:])}
    values = {(base, lane, pos): val for _, base, lane, pos, val in writes}
    matched = 0
    reads = []
    for line in trace:
        slot, head, off, kind, word = line.split()
        if kind != "2":
            continue
        s, g, start = int(slot), int(head), int(off, 16)
        want = int(word, 16).to_bytes(64, "little")
        row = []
        for i in range(64):
            old = physical(s, g, start + i, True, limits, table)
            if old is None:
                check(want[i] == 0, "Unexpected padding byte")
                continue
            check(memory[old & ~63][old % 64] == want[i], "Readback differs")
            lane, pos = divmod(start + i - VT, 256)
            base = (old // PAGE_REC) * PAGE_REC + START
            check(old == base + stripe(lane, pos, 1), "Reference address mismatch")
            if (base, lane, pos) in values:
                check(want[i] == values[base, lane, pos], "Stored VT data differs from ISA read")
                matched += 1
            row.append((base, lane, pos, values.get((base, lane, pos), memory[old & ~63][old % 64])))
        key = (s, g, (start - VT) % 256 // 64, (start - VT) // 256)
        reads.append((key, row, want))
    check(len(reads) == 1024 and matched == 512, "Unexpected VT read coverage")
    return reads, matched


def transactions(lines, depth):
    buf = OrderedDict()
    misses = 0
    for line in lines:
        if line in buf:
            buf.move_to_end(line)
        else:
            misses += 1
            buf[line] = None
            if len(buf) > depth:
                buf.popitem(last=False)
    return misses


def sweep(writes, reads):
    rows = []
    for width in WIDTHS:
        offsets = [stripe(lane, p, width) for lane in range(128) for p in range(P)]
        check(sorted(offsets) == list(range(P * 128)), "Layout not bijective")
        # Independent inversion: recover lane and position from the packed byte index.
        for lane, pos in ((l, t) for l in range(128) for t in range(P)):
            row, col = divmod(stripe(lane, pos, width), width)
            check((row // P * width + col, row % P) == (lane, pos), "Wrong inverse")
        lines = [(tag, (b + stripe(l, p, width)) // 64) for tag, b, l, p, _ in writes]
        probes, valid, packed, tiled = [], 0, {}, []
        for key, row, _ in reads:
            sectors = {}
            for base, lane, pos, val in row:
                off = base + stripe(lane, pos, width)
                check(packed.setdefault(off, val) == val, "Conflicting shared data")
                sectors[off // 64] = None
                valid += 1
            probes.extend(sectors)
            tiled.append((key, tuple(sectors)))
        ordered = [line for _, group in sorted(tiled) for line in group]
        check(sorted(ordered) == sorted(probes), "Reordering changed the sector multiset")
        for depth in (1, 2, 4, 8, 16, 32, 64, 128, 256):
            wr, rd = transactions(lines, depth), transactions(probes, depth)
            rows.append(dict(width=width, lines=depth, vt_write_beats=wr, write_useful=len(writes)/(64*wr),
                             read_probes=len(probes), read_misses=rd, tiled_misses=transactions(ordered, depth),
                             valid_bytes=valid))
    return rows


def tile_fixture(reads):
    # Project physical 64-channel rows, then independently check against the
    # original 64-position ISA words, including clipped, zero-filled sectors.
    ordered = sorted(reads)
    text = []
    for start in range(0, len(ordered), 64):
        group = ordered[start:start + 64]
        key = group[0][0][:3]
        n = len(group[0][1])
        check(all(k == (*key, i) and len(row) == n for i, (k, row, _) in enumerate(group)),
              "Not a complete 64-lane tile")
        packed = {}
        for _, row, _ in group:
            for base, lane, pos, val in row:
                line, byte = divmod(base + stripe(lane, pos, 64), 64)
                packed.setdefault(line, bytearray(64))[byte] = val
        check(len(packed) == n, "Wrong physical read count")
        text.append(str(n))
        for b, l, p, _ in group[0][1]:
            text.append(packed[(b + stripe(l, p, 64)) // 64][::-1].hex())
        text.extend(word[::-1].hex() for _, _, word in group)
    return ("\n".join(text) + "\n").encode("ascii")


def fixture(writes):
    # Incoming byte destination is relative to the frame pool. Mark the last byte per command.
    text = []
    for i, (tag, base, lane, pos, val) in enumerate(writes):
        last = i + 1 == len(writes) or writes[i + 1][0] != tag
        addr = base + stripe(lane, pos, 64)
        text.append(f"{(int(last) << 40) | (addr << 8) | val:011x}\n")
    return "".join(text).encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    writes = collect_writes()
    reads, matched = collect_reads(writes)
    data = fixture(writes)
    tiles = tile_fixture(reads)
    (args.output / "vt.mem").write_bytes(data)
    (args.output / "tiles.txt").write_bytes(tiles)
    files = ("frontier_native", "common", "w1_rtl", "paged_store_trace", "page_reader_report")
    info = manifest([ROOT / f"tools/v2/{k}.py" for k in files])
    info["command"][0] = "python"
    save(args.output / "native.json", dict(info, inputs={p.name: sha(p) for p in (READS, MASKED, STORES)},
          fixture_sha256=sha256(data).hexdigest(), tile_sha256=sha256(tiles).hexdigest(),
          append_bytes=len(writes), matched_bytes=matched,
          vt_read_requests=len(reads), rows=sweep(writes, reads)))


if __name__ == "__main__":
    main()
