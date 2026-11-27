"""Interleave two contiguous Qwen3 KV slots and check them against fresh single-slot ISA runs."""
import argparse
import gc
import os
import sys
import time
from importlib.metadata import version
from pathlib import Path

from common import MODEL, PROFILE, ROOT, manifest, model_identity, save, sha
from isa_backend import kv_hash, load_engine_inputs, make_engine


def interleave(engine, prompts, limit, chunk, out, events):
    import numpy as np
    consumed = [0, 0]
    emitted = [[], []]
    stops = [None, None]
    protected = [kv_hash(engine, slot) for slot in range(2)]
    while not all(stops):
        for slot, prompt in enumerate(prompts):
            if stops[slot]:
                continue
            pos = consumed[slot]
            prefill = pos < len(prompt)
            ids = prompt[pos:pos + chunk] if prefill else emitted[slot][-1:]
            head = pos + len(ids) >= len(prompt)
            started = time.perf_counter_ns()
            runs = list(engine.prefill_chunks(ids, seq=slot, chunk=chunk, logits=head))
            service = time.perf_counter_ns() - started
            consumed[slot] += len(ids)
            if engine.poss[slot] != consumed[slot] or engine.poss[1-slot] != consumed[1-slot]:
                raise AssertionError("Sequence position changed outside the submitted extent")
            event = {"slot": slot, "phase": "prefill" if prefill else "decode",
                     "position": pos, "input_ids": ids, "isa_runs": len(runs),
                     "host_service_ns": service, "kv_sha256": kv_hash(engine, slot)}
            if kv_hash(engine, 1-slot) != protected[1-slot]:
                raise AssertionError(f"Inactive slot changed during slot {slot} at position {pos}")
            protected[slot] = event["kv_sha256"]
            if head:
                logits = runs[-1][1]
                if logits.shape != (engine.spec.vocab,) or not np.isfinite(logits).all():
                    raise ValueError("Invalid output logits")
                file = out / f"slot-{slot}-pos-{consumed[slot]}.npy"
                np.save(file, logits)
                token = int(logits.argmax())
                event.update(logits=file.name, logits_sha256=sha(file), output_id=token)
                emitted[slot].append(token)
                if token in engine.spec.eos:
                    stops[slot] = "eos"
                elif len(emitted[slot]) == limit:
                    stops[slot] = "length"
            events.append(event)
            save(out / "events.json", events)
    return emitted, stops


def check_isolated(engine, slot, events, out):
    import numpy as np
    for event in (e for e in events if e["slot"] == slot):
        if engine.pos != event["position"]:
            raise AssertionError("Single-slot reference position mismatch")
        for token in event["input_ids"]:
            logits = engine.step(token)
        if "logits" in event:
            candidate = np.load(out / event["logits"], allow_pickle=False)
            if logits.tobytes() != candidate.tobytes():
                np.save(out / "first-reference-mismatch.npy", logits)
                different = np.flatnonzero(logits.view(np.uint32) != candidate.view(np.uint32))
                raise AssertionError(f"Logit mismatch at slot {slot}, position {engine.pos}, index {different[0]}")
        if kv_hash(engine, 0) != event["kv_sha256"]:
            raise AssertionError(f"Single-slot KV mismatch at slot {slot}, position {engine.pos}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", type=Path, default=MODEL)
    p.add_argument("--prompt", action="append", help="Raw completion prompt; supply exactly two")
    p.add_argument("--max-new", type=int, default=2)
    p.add_argument("--capacity", type=int, default=256)
    p.add_argument("--chunk", type=int, default=4)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    prompts = a.prompt or ["2+2=", "The capital of France is"]
    if len(prompts) != 2 or a.max_new < 1 or a.capacity < 256 or a.capacity % 256 or not 1 <= a.chunk <= 4:
        p.error("Need two prompts, positive output limit, capacity in 256-token units and chunk of 1..4")
    a.output.mkdir(parents=True, exist_ok=False)
    os.environ.update(HF_HUB_OFFLINE="1", OTPU_IMG_CACHE="0", OTPU_PROG_CACHE="0",
                      OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2")
    report = manifest([Path(__file__).resolve(), ROOT / "tools/v2/common.py", ROOT / "tools/v2/isa_backend.py", PROFILE])
    report.update(level="L0", backend="openTPU ISA, native int8", prompts=prompts,
                  capacity=a.capacity, chunk=a.chunk, max_new=a.max_new, status="running")
    save(a.output / "summary.json", report)
    try:
        from transformers import AutoTokenizer
        report["model"] = model_identity(a.model)
        report["versions"] = {k: version(k) for k in ("torch", "numpy", "transformers", "tokenizers")}
        tokenizer = AutoTokenizer.from_pretrained(str(a.model), local_files_only=True)
        ids = [tokenizer.encode(s, add_special_tokens=False) for s in prompts]
        if any(not row or len(row) + a.max_new - 1 > a.capacity for row in ids):
            raise ValueError("Empty prompt or requested extent exceeds the KV slot")
        spec, weights = load_engine_inputs(a.model)
        engine = make_engine(spec, weights, a.capacity, 2)
        events = []
        emitted, stops = interleave(engine, ids, a.max_new, a.chunk, a.output, events)
        del engine
        gc.collect()
        for slot in range(2):
            reference = make_engine(spec, weights, a.capacity, 1)
            check_isolated(reference, slot, events, a.output)
            del reference
            gc.collect()
        report.update(status="passed", prompt_ids=ids, output_ids=emitted, stop_reasons=stops,
                      completions=[tokenizer.decode(row) for row in emitted], events=len(events),
                      logit_vectors=sum(len(row) for row in emitted), vocab=spec.vocab,
                      events_sha256=sha(a.output / "events.json"))
    except BaseException as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(a.output / "summary.json", report)
        print(f"N0 {report['status']} | {a.output}")


if __name__ == "__main__":
    main()
