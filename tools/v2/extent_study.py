"""Probe valid-prefix copy spans on frozen Qwen3 KV bytes at lengths observed in an ISA trial."""
import argparse
from pathlib import Path

from common import MODEL, ROOT, manifest, read, save, sha


def spans(valid, tokens, dim, heads):
    """Byte spans relative to one M1 page group: K, KS, tiled V-transpose, VS."""
    if not 0 < valid <= tokens:
        raise ValueError("Expected one nonempty native prefix tile")
    head_bytes = tokens*(2*dim + 8)
    for head in range(heads):
        start = head*head_bytes
        yield start, valid*dim
        scales = start + tokens*dim
        yield scales, valid*4
        values = scales + tokens*4
        if valid == tokens:
            yield values, tokens*dim
        else:
            for lane in range(dim):
                yield values + lane*tokens, valid
        yield values + tokens*dim, valid*4


def probe(source, valid, tokens, dim, heads):
    """Independent oracle uses typed array views over the interleaved head layout."""
    import hashlib
    import numpy as np
    dtype = np.dtype([("k","u1",(tokens,dim)),("ks","u1",(tokens,4)),
                      ("vt","u1",(dim,tokens)),("vs","u1",(tokens,4))])
    if len(source) != heads*dtype.itemsize:
        raise ValueError("Fixture byte count differs from model geometry")
    actual = np.full(len(source), 0xa5, dtype="u1")
    expected = actual.copy().view(dtype)
    src = source.view(dtype)
    for field in ("k","ks","vs"):
        expected[field][:,:valid,:] = src[field][:,:valid,:]
    expected["vt"][:,:,:valid] = src["vt"][:,:,:valid]
    descriptors = payload = beat_bytes = 0
    previous_end = 0
    for at, length in spans(valid,tokens,dim,heads):
        if at < previous_end or at+length > len(source):
            raise AssertionError("Copy spans overlap or escape the page group")
        actual[at:at+length] = source[at:at+length]
        previous_end = at + length
        descriptors += 1
        payload += length
        # Unmerged 128-byte aligned fetches covering each independent span.
        beat_bytes += 128*((at+length+127)//128 - at//128)
    if actual.tobytes() != expected.tobytes():
        raise AssertionError("Valid KV bytes or sentinel padding differ")
    return dict(valid_tokens=valid, byte_spans=descriptors, payload_per_direction=payload,
                modeled_128B_per_direction=beat_bytes, destination_sha256=hashlib.sha256(actual).hexdigest())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trial", type=Path)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    layout_path = ROOT/"configs/m1/layout.json"
    fixture = ROOT/"assets/reference/reference-prefix.bin"
    layout, model = read(layout_path), read(MODEL/"config.json")
    trial = read(a.trial/"summary.json")
    raw = a.trial/"restore.json"
    if trial["status"] != "passed" or trial["variants"]["restore"]["raw_sha256"] != sha(raw):
        raise ValueError("Need a verified prefix trial")
    expected = read(ROOT/"assets/reference/summary.json")["runs"]["native"]["prefix_sha256"]
    if sha(fixture) != expected:
        raise ValueError("Frozen native KV fixture hash mismatch")
    import numpy as np
    source = np.fromfile(fixture, dtype=np.uint8)
    rows = [dict(id=r["id"], **probe(source,r["restored_tokens"],layout["prefix_tokens"],model["head_dim"],
                                     model["num_hidden_layers"]*model["num_key_value_heads"]))
            for r in read(raw) if r["restored_tokens"]]
    a.output.parent.mkdir(parents=True, exist_ok=True)
    result = manifest([Path(__file__).resolve(), ROOT/"tools/v2/common.py", layout_path, MODEL/"config.json", fixture])
    result.update(status="passed", trial_sha256=sha(a.trial/"summary.json"), rows=rows,
                  scope="M1 native page contents, trace-matched lengths; beat counts are analytical",
                  payload_per_direction=sum(r["payload_per_direction"] for r in rows),
                  modeled_128B_per_direction=sum(r["modeled_128B_per_direction"] for r in rows))
    save(a.output, result)
    print(result["payload_per_direction"], result["modeled_128B_per_direction"])


if __name__ == "__main__":
    main()
