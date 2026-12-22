"""Independent unpacker and scalar integer oracle for native PV and adversarial inputs."""
import argparse
from array import array
from hashlib import sha256
from pathlib import Path
import random
import struct
import sys
import zlib

from common import ROOT, read

EVIDENCE = ROOT / "evidence/v2/balance"
LENGTHS = (1, 2, 7, 8, 9, 15, 16, 17, 31, 32, 33, 63, 64, 65, 127, 128, 129,
           255, 256, 257, 511, 512, 1024, 2048, 4096, 8192)


def oracle(p, da, v, n):
    """V is token-major. Fold group shifts into signed coefficients, then dot over valid positions."""
    totals = array("q", [0] * 256)
    pa, va = memoryview(p).cast("b"), memoryview(v).cast("b")
    for head in range(2):
        for i in range(n):
            shift = da[head * ((n + 31) // 32) + i // 32]
            if shift <= 16:
                weight = pa[head*n + i] << (16 - shift)
                for j in range(128):
                    totals[128 * head + j] += weight * va[i * 128 + j]
    if sys.byteorder == "big":
        totals.byteswap()
    return totals.tobytes()


def native(folder):
    report = read(folder / "capture.json")
    data = (folder / "pv.zlib").read_bytes()
    raw = zlib.decompress(data)
    if (report["status"] != "passed" or sha256(data).hexdigest() != report["sha256"]
            or sha256(raw).hexdigest() != report["raw_sha256"] or not raw.startswith(b"RKV-PV1\0")):
        raise ValueError("PV source mismatch")
    cursor = 8
    seen = set()
    while cursor < len(raw):
        corpus, step, slot, layer, head, g, n = struct.unpack_from("<6BH", raw, cursor)
        cursor += 8
        key = (corpus, step, slot, layer, head)
        if g != 2 or key in seen or not 0 < n <= 256:
            raise ValueError(f"Invalid PV key {key}")
        seen.add(key)
        p = raw[cursor:cursor + n*2]
        cursor += n*2
        groups = (n + 31)//32
        da = raw[cursor:cursor + groups] + raw[cursor + 8:cursor + 8 + groups]
        cursor += 16
        v = raw[cursor:cursor + n*128]
        cursor += n*128
        gold = raw[cursor:cursor + 2048]
        cursor += 2048
        if oracle(p, da, v, n) != gold:
            raise ValueError(f"Scalar oracle mismatch {key}")
        yield key, n, p, da, v, gold
    expected = {(c, step, slot, layer, head) for c in (0, 1) for step in (0, 1)
                for slot in range(4) for layer in (0, 13, 27) for head in (0, 7)}
    if seen != expected:
        raise ValueError("Missing captured rows")


def make_vectors(folder, seed=7440):
    cases = list(native(folder))
    rng = random.Random(seed)
    for i, n in enumerate(LENGTHS):
        groups = (n + 31)//32
        p = rng.randbytes(n * 2)
        v = rng.randbytes(n * 128)
        da = bytes(rng.choice((0, 1, 7, 15, 16, 17, 31)) for _ in range(2 * groups))
        if n in (1, 32, 8192):
            p, v, da = bytes([128])*len(p), bytes([128])*len(v), bytes(len(da))
        cases.append(((2, i, 0, 0, 0), n, p, da, v, oracle(p, da, v, n)))
    # Fixed-length sensitivity, sharing V across both heads. V stays dense.
    n = 1024
    v = rng.randbytes(n*128)
    for i, keep in enumerate((0, 1, 2, 3, 4, 5)):
        p = bytearray(n*2)
        for t in range(n):
            if (keep < 5 and t % 4 < keep) or (keep == 5 and t % 32 == 31):
                p[(t%2)*n + t] = 127
        da = bytes(2*(n//32))
        cases.append(((3, i, 0, 0, 0), n, p, da, v, oracle(p, da, v, n)))
    stream = bytearray(struct.pack("<I", len(cases)))
    for key, n, p, da, v, gold in cases:
        stream.extend(struct.pack("<5BH", *key, n) + p + da + v + gold)
    return stream


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, default=EVIDENCE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = make_vectors(args.capture)
    with args.output.open("xb") as file:
        file.write(data)
    print(sha256(data).hexdigest())
