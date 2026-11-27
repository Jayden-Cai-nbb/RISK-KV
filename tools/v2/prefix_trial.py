"""Paired numerical trial of the pinned openTPU host prefix store on a frozen native trace."""
import argparse
import gc
import hashlib
from pathlib import Path

from common import MODEL, PROFILE, ROOT, manifest, model_identity, save, sha
from isa_backend import clear_slot, kv_hash, load_engine_inputs, make_engine
from replay import load_trace, schedule


def run(variant, engine, calls, out, cold, key, store_bytes):
    import numpy as np
    from opentpu.serve.kvio import ContextIO
    from opentpu.serve.store import BlobStore, PrefixCache
    io = [ContextIO(engine, seq=slot, area=None) for slot in range(2)]
    cache = PrefixCache(BlobStore(store_bytes), io[0].layout, key)
    rows = []
    for index, call in enumerate(calls):
        slot = index % 2
        ids, expected = call["input_ids"], call["output_ids"]
        if len(ids) + len(expected) - 1 > engine.cap:
            raise ValueError("Frozen request exceeds slot capacity")
        if engine.poss[slot]:
            clear_slot(engine, slot)
        other_before = kv_hash(engine, 1-slot)
        before = dict(io[slot].stats)
        matched = 0
        if variant == "restore":
            match = cache.match(ids, limit=len(ids)-1)
            matched = cache.restore(io[slot], match)
            if matched and ids[:matched] != match.entry.tokens[:matched].tolist():
                raise ValueError("Restore identity mismatch")
            engine.adopt(matched, seq=slot)
        part = ids[matched:]
        digests, kv = [], []
        for step, token in enumerate(expected):
            logits = engine.prefill(part, seq=slot, chunk=4)
            name = f"call-{index}-step-{step}.npy"
            if variant == "cold":
                np.save(out / name, logits)
            reference = np.load(out / name, allow_pickle=False)
            if not np.isfinite(logits).all() or int(logits.argmax()) != token or logits.tobytes() != reference.tobytes():
                np.save(out / "first-difference.npy", logits)
                raise ValueError(f"{variant}: logits/token mismatch for {call['id']} at output {step}")
            digests.append(hashlib.sha256(logits.tobytes()).hexdigest())
            position = engine.poss[slot]
            if position != len(ids)+step:
                raise ValueError("KV position differs from frozen work")
            kv.append(kv_hash(engine, slot, position))
            if cold and kv[-1] != cold[index]["valid_kv_sha256"][step]:
                raise ValueError(f"Effective KV mismatch for {call['id']} at output {step}")
            part = [token]
        if variant == "restore":
            cache.save(io[slot], ids + expected[:-1])
        if other_before != kv_hash(engine, 1-slot):
            raise ValueError(f"Inactive slot modified by {call['id']}")
        rows.append(dict(id=call["id"], prompt_tokens=len(ids), prefill_executed=len(ids)-matched,
                         restored_tokens=matched, decode_inputs=len(expected)-1,
                         cache_read_bytes=io[slot].stats["read"]-before["read"],
                         cache_write_bytes=io[slot].stats["written"]-before["written"],
                         logits_sha256=digests, valid_kv_sha256=kv))
        save(out / (variant+".json"), rows)
        print(variant, index, "prefill", len(ids)-matched, "restored", matched, flush=True)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace", type=Path)
    p.add_argument("--model", type=Path, default=MODEL)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--store-mib", type=int, default=32)
    a = p.parse_args()
    if a.store_mib < 0:
        p.error("Negative host cache budget")
    a.output.mkdir(parents=True, exist_ok=False)
    report = manifest([Path(__file__).resolve(), ROOT/"tools/v2/common.py", ROOT/"tools/v2/isa_backend.py",
                       ROOT/"tools/v2/replay.py", PROFILE, ROOT/"vendor/openTPU/opentpu/serve/kvio.py",
                       ROOT/"vendor/openTPU/opentpu/serve/store.py"])
    report.update(status="running", level="L0", trace_sha256=sha(a.trace), store_mib=a.store_mib,
                  capacity=512, slots=2, scope="single isolation domain, host snapshot/restore, synchronous ISA",
                  variants={})
    try:
        header, ops = load_trace(a.trace)
        identity = model_identity(a.model)
        if header["model"] != identity or header["backend"] != "opentpu-isa" or header["dtype"] != "native_int8":
            raise ValueError("Trial requires an exact native-INT8 recording")
        report["model"] = identity
        by_id = {op["id"]:op for op in ops}
        calls = [by_id[oid] for oid in schedule(ops) if by_id[oid]["kind"] == "llm"]
        spec, weights = load_engine_inputs(a.model)
        key = identity["files"]["model.safetensors"] + header["isolation_domain"]
        cold = None
        for variant in ("cold", "restore"):
            engine = make_engine(spec, weights, 512, 2)
            rows = run(variant, engine, calls, a.output, cold, key, a.store_mib << 20)
            report["variants"][variant] = {k: sum(r[k] for r in rows) for k in
                                           ("prompt_tokens","prefill_executed","restored_tokens",
                                            "decode_inputs","cache_read_bytes","cache_write_bytes")}
            report["variants"][variant]["raw_sha256"] = sha(a.output / (variant+".json"))
            if variant == "cold":
                cold = rows
            del engine
            gc.collect()
        report["status"] = "passed"
    except BaseException as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(a.output / "summary.json", report)


if __name__ == "__main__":
    main()
