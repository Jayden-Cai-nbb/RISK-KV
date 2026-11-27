"""Interleave two contiguous Qwen3 KV slots and check them against fresh single-slot ISA runs."""
import argparse
import gc
import hashlib
import json
import os
import time
from importlib.metadata import version
from pathlib import Path
from zipfile import ZipFile

from common import MODEL, PROFILE, ROOT, manifest, model_identity, save, sha
from isa_backend import kv_hash, load_engine_inputs, make_engine


class BinaryPrograms:
    """Execute the bytes exported for RTL intake through the upstream ISA decoder."""
    def __init__(self, engine, out):
        self.backend, self.out, self.imem_words = engine.backend, out, engine.cfg.IMEM_WORDS
        self.logits_base = engine.image.io["logits"]
        self.logits_bytes = 4 * engine.spec.vocab
        self.logits_end = self.logits_base + self.logits_bytes * engine.rows
        self.commands = []
        self.transfers = []
        out.mkdir()

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def write(self, sid, address, data):
        import numpy as np
        raw = np.ascontiguousarray(data).tobytes()
        self.transfers.append(dict(op="write", before_program=len(self.commands), slice=sid,
                                   address=int(address), data_hex=raw.hex()))
        self.backend.write(sid, address, data)

    def read(self, sid, address, count):
        data = self.backend.read(sid, address, count)
        if count == self.logits_bytes and self.logits_base <= address < self.logits_end:
            self.transfers.append(dict(op="read_logits", after_program=len(self.commands), slice=sid,
                                       address=int(address), bytes=count, raw_sha256=hashlib.sha256(data).hexdigest()))
        return data

    def run(self, programs, args=None):
        import numpy as np
        from opentpu import isa
        if len(programs) != 1 or (args is not None and len(args) != 8):
            raise ValueError("N0 intake expects a single slice and R8..R15")
        words = isa.assemble(programs[0]).astype("<u4")
        if words.size == 0 or words.size % 8 or words.size > self.imem_words:
            raise ValueError("Program outside the RTL instruction memory")
        digest = hashlib.sha256(words.tobytes()).hexdigest()
        file = self.out / (digest + ".bin")
        if not file.exists():
            file.write_bytes(words.tobytes())
        if sha(file) != digest:
            raise ValueError("Golden program changed on disk")
        decoded = [isa.Instr.decode(row) for row in np.fromfile(file, dtype="<u4").reshape(-1, 8)]
        self.commands.append(dict(program_sha256=digest, instructions=len(decoded),
                                  args_r8_to_r15=[0]*8 if args is None else list(args)))
        return self.backend.run([decoded], args=args)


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
            first_command = len(engine.backend.commands)
            first_transfer = len(engine.backend.transfers)
            started = time.perf_counter_ns()
            runs = list(engine.prefill_chunks(ids, seq=slot, chunk=chunk, logits=head))
            service = time.perf_counter_ns() - started
            consumed[slot] += len(ids)
            if engine.poss[slot] != consumed[slot] or engine.poss[1-slot] != consumed[1-slot]:
                raise AssertionError("Sequence position changed outside the submitted extent")
            event = {"slot": slot, "phase": "prefill" if prefill else "decode",
                     "position": pos, "input_ids": ids, "isa_runs": len(runs),
                     "host_service_ns": service, "kv_sha256": kv_hash(engine, slot),
                     "programs": engine.backend.commands[first_command:],
                     "host_transfers": engine.backend.transfers[first_transfer:]}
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


def check_program_fixture(out, events, golden, initial_ddr):
    with ZipFile(golden) as archive:
        memory = json.loads(archive.read("summary.json")).get("initial_ddr")
        if memory and (memory["sha256"], memory["bytes"]) != (initial_ddr["sha256"], initial_ddr["bytes"]):
            raise AssertionError("Initial N0 DDR identity differs from fixture")
        expected = json.loads(archive.read("events.json"))
        if len(expected) != len(events):
            raise AssertionError("Golden command sequence length differs")
        for index, (ref, got) in enumerate(zip(expected, events)):
            for key in ("slot","phase","position","input_ids","programs","kv_sha256","logits_sha256","output_id"):
                if ref.get(key) != got.get(key):
                    raise AssertionError(f"Golden event {index} differs in {key}")
            if "host_transfers" in ref and ref["host_transfers"] != got["host_transfers"]:
                raise AssertionError(f"Golden host transfers differ at event {index}")
            for item in got["programs"]:
                name = "programs/"+item["program_sha256"]+".bin"
                if archive.read(name) != (out/name).read_bytes():
                    raise AssertionError(f"Golden program binary differs at event {index}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", type=Path, default=MODEL)
    p.add_argument("--prompt", action="append", help="Raw completion prompt; supply exactly two")
    p.add_argument("--max-new", type=int, default=2)
    p.add_argument("--capacity", type=int, default=256)
    p.add_argument("--chunk", type=int, default=4)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--golden", type=Path, help="Additionally compare exported bytes, arguments, logits and KV to a frozen ZIP")
    p.add_argument("--export-image", action="store_true", help="Write the initial 2 GiB slice DDR image for an RTL fixture")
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
        dram = engine.backend.machine.slices[0].dram
        report["initial_ddr"] = dict(bytes=dram.nbytes, sha256=hashlib.sha256(dram).hexdigest(),
                                     logits_base=engine.image.io["logits"], byte_order="little")
        if a.export_image:
            path = a.output/"initial-ddr.bin"
            with path.open("xb") as stream:
                stream.write(memoryview(dram))
            if sha(path) != report["initial_ddr"]["sha256"]:
                raise ValueError("Initial DDR image read-back mismatch")
            report["initial_ddr"]["file"] = path.name
        del dram
        engine.backend = BinaryPrograms(engine, a.output/"programs")
        events = []
        emitted, stops = interleave(engine, ids, a.max_new, a.chunk, a.output, events)
        if a.golden:
            check_program_fixture(a.output, events, a.golden, report["initial_ddr"])
            report["golden_sha256"] = sha(a.golden)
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
