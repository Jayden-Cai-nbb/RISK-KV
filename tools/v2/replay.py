"""Replay a frozen operation DAG and measure exact reusable KV blocks in its dispatch order."""
import argparse
from collections import OrderedDict, defaultdict, deque
import heapq
import json
import re
from pathlib import Path

from common import MODEL, ROOT, manifest, model_identity, save, sha


def load_trace(path):
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    if len(rows) < 2:
        raise ValueError("Trace needs a workflow header and at least one operation")
    header, ops = rows[0], rows[1:]
    if (header.get("schema") != "agenttrace.v1" or header.get("event") != "workflow" or
            header.get("initial_kv") != "cold" or header.get("arrival_ns") != 0 or
            not header.get("isolation_domain") or header.get("sampling") != "greedy"):
        raise ValueError("Unsupported trace schema, arrival, cache state or sampling")
    vocab, limit = header["vocab"], header["max_new"]
    if type(vocab) is not int or vocab < 1 or type(limit) is not int or limit < 1:
        raise ValueError("Invalid vocabulary or output limit")
    def valid_ids(ids):
        return isinstance(ids, list) and ids and all(type(t) is int and 0 <= t < vocab for t in ids)
    if not valid_ids(header["eos_ids"]):
        raise ValueError("Invalid EOS set")
    eos = set(header["eos_ids"])
    for op in ops:
        if (not isinstance(op["id"], str) or not op["id"] or op["kind"] not in {"llm","tool"} or
                type(op["service_ns"]) is not int or op["service_ns"] < 0 or
                not isinstance(op["parents"], list) or len(set(op["parents"])) != len(op["parents"])):
            raise ValueError("Invalid operation identity, kind, dependencies or time")
        if op["kind"] == "llm":
            ids, out, offsets = op["input_ids"], op["output_ids"], op["token_offsets_ns"]
            if (not op["ctx_id"] or not valid_ids(ids) or not valid_ids(out) or len(out) > limit or
                    any(t in eos for t in out[:-1]) or
                    (op["stop"], out[-1] in eos) not in {("length",False),("eos",True)} or
                    (op["stop"] == "length" and len(out) != limit) or
                    len(offsets) != len(out) or any(type(n) is not int or n < 0 for n in offsets) or
                    offsets != sorted(offsets) or offsets[-1] > op["service_ns"]):
                raise ValueError(f"Invalid tokens, stop reason, or clock in {op['id']}")
        elif "snapshot" not in op or op["snapshot"] is None:
            raise ValueError(f"Missing frozen tool result in {op['id']}")
    return header, ops


def schedule(ops, zero_tool=False):
    """One FCFS inference lane. Independent tools can overlap, parents release on completion."""
    ids = {op["id"]: i for i, op in enumerate(ops)}
    if len(ids) != len(ops):
        raise ValueError("Duplicate operation identity")
    children = defaultdict(list)
    remaining = []
    for i, op in enumerate(ops):
        remaining.append(len(op["parents"]))
        for parent in op["parents"]:
            if parent not in ids:
                raise ValueError(f"Unknown parent {parent}")
            children[ids[parent]].append(i)
    ready = deque()
    finishing = []
    timeline = {}
    now, busy = 0, False

    def start(i, ready_ns):
        op = ops[i]
        cost = 0 if zero_tool and op["kind"] == "tool" else op["service_ns"]
        timeline[op["id"]] = dict(ready_ns=ready_ns, start_ns=now, finish_ns=now + cost)
        heapq.heappush(finishing, (now + cost, i))

    def release(i):
        if ops[i]["kind"] == "tool":
            start(i, now)
        else:
            ready.append((i, now))

    for i, count in enumerate(remaining):
        if count == 0:
            release(i)
    while ready or finishing:
        if ready and not busy:
            start(*ready.popleft())
            busy = True
        now = finishing[0][0]
        while finishing and finishing[0][0] == now:
            _, done = heapq.heappop(finishing)
            if ops[done]["kind"] == "llm":
                busy = False
            for child in children[done]:
                remaining[child] -= 1
                if remaining[child] == 0:
                    release(child)
    if len(timeline) != len(ops):
        raise ValueError("Dependency cycle")
    return timeline


def prefix_capacity(calls, size, budget):
    """A completed-request retention budget. Active KV and allocator metadata are separate."""
    if size < 1 or budget < 0:
        raise ValueError("Invalid block size or retained-page budget")
    trie, resident = {}, OrderedDict()
    hits, eligible, peak, evictions = 0, 0, 0, 0
    for call in calls:
        prompt = call["input_ids"]
        # Decode emits a final token whose own K/V has never been computed.
        computed = prompt + call["output_ids"][:-1]
        # A matching prompt still needs its last token's logits.
        available = (len(prompt)-1) // size
        eligible += available * size
        parent, pages = 0, []
        for off in range(0, len(computed) - size + 1, size):
            edge = parent, tuple(computed[off:off+size])
            parent = trie.setdefault(edge, len(trie)+1)
            pages.append(parent)
        for page in pages[:available]:
            if page not in resident:
                break
            hits += size
            resident.move_to_end(page)
        for page in pages:
            if budget == 0:
                break
            resident[page] = None
            resident.move_to_end(page)
            if len(resident) > budget:
                resident.popitem(last=False)
                evictions += 1
        peak = max(peak, len(resident))
    return dict(block_tokens=size, retention_tokens=budget*size, reusable_prompt_tokens=hits,
                eligible_full_block_tokens=eligible, peak_retained_blocks=peak, evictions=evictions)


def load_hf_reference(model, device):
    import torch
    from transformers import AutoModelForCausalLM
    identity = model_identity(model)
    net = AutoModelForCausalLM.from_pretrained(model, local_files_only=True, torch_dtype=torch.bfloat16,
                                               attn_implementation="eager").to(device).eval()
    return identity, net


def verify_hf(calls, header, reference, device):
    import torch
    identity, net = reference
    if (header["model"] != identity or header["dtype"] != "bfloat16" or
            header["backend"] != "transformers-" + device):
        raise ValueError("Model, precision, or replay device differs from the recording")
    checked = 0
    with torch.inference_mode():
        for call in calls:
            ids = torch.tensor([call["input_ids"]], device=device)
            # Direct generation kwargs override this checkpoint's do_sample=True default.
            generated = net.generate(input_ids=ids, attention_mask=torch.ones_like(ids),
                                     do_sample=False, temperature=None, top_k=None, top_p=None,
                                     max_new_tokens=header["max_new"], use_cache=True,
                                     eos_token_id=header["eos_ids"], pad_token_id=net.generation_config.pad_token_id)
            got = generated[0, ids.shape[1]:].tolist()
            if got != call["output_ids"]:
                raise ValueError(f"Greedy replay mismatch {call['id']}: expected {call['output_ids']}, got {got}")
            checked += len(got)
    return checked


def analyze(path, expected_digest, reference, device):
    digest = sha(path)
    if expected_digest and digest != expected_digest:
        raise ValueError(f"Trace SHA-256 mismatch: {path}")
    header, ops = load_trace(path)
    timeline = schedule(ops)
    by_id = {op["id"]: op for op in ops}
    calls = [by_id[oid] for oid in timeline if by_id[oid]["kind"] == "llm"]
    zero_tool = schedule(ops, zero_tool=True)
    result = dict(workflow=header["workflow_id"], workload=header["workload"], backend=header["backend"],
                  trace_sha256=digest, timeline=timeline,
                  modeled_jct_ns=max(x["finish_ns"] for x in timeline.values()),
                  zero_tool_jct_ns=max(x["finish_ns"] for x in zero_tool.values()),
                  calls=len(calls), tool_ops=len(ops)-len(calls),
                  prompt_tokens=sum(len(c["input_ids"]) for c in calls),
                  output_tokens=sum(len(c["output_ids"]) for c in calls),
                  kv_sweep=[prefix_capacity(calls, block, retained // block)
                            for retained in (0, 128, 512, 2048) for block in (4, 8, 16, 32, 64)])
    if reference:
        result["independent_generate_tokens_checked"] = verify_hf(calls, header, reference, device)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace", type=Path, help="One JSONL trace or a completed native run directory")
    p.add_argument("--expected-sha256", help="Digest of the trace or its run manifest")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--verify-hf", choices=["cuda","cpu"])
    p.add_argument("--model", type=Path, default=MODEL)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    report = manifest([Path(__file__).resolve(), ROOT / "tools/v2/common.py"])
    report.update(status="running", service_time_source="frozen host durations, one inference lane, unconstrained tools")
    try:
        reference = load_hf_reference(a.model, a.verify_hf) if a.verify_hf else None
        if a.trace.is_dir():
            file = a.trace / "manifest.json"
            source = read_run_manifest(file, a.expected_sha256)
            report.update(native_manifest_sha256=sha(file), workflows=[])
            for native in source["workloads"]:
                name = native["workload"]
                if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                    raise ValueError("Invalid workload name")
                result = analyze(a.trace / name / "workload.jsonl", native["trace_sha256"], reference, a.verify_hf)
                if result["workload"] != name:
                    raise ValueError("Trace and native workload identities differ")
                result["quality"] = native["quality"]
                report["workflows"].append(result)
                save(a.output / "summary.json", report)
        else:
            report.update(analyze(a.trace, a.expected_sha256, reference, a.verify_hf))
        report["status"] = "passed"
    except BaseException as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(a.output / "summary.json", report)
    print(f"Replay {report['status']} | {a.output}")


def read_run_manifest(path, expected_sha256):
    if expected_sha256 and sha(path) != expected_sha256:
        raise ValueError("Native manifest SHA-256 mismatch")
    with path.open(encoding="utf-8") as stream:
        source = json.load(stream)
    if source["status"] != "completed" or not source["workloads"]:
        raise ValueError("Only completed, nonempty native runs can be replayed")
    names = [row["workload"] for row in source["workloads"]]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate workload in native manifest")
    return source


if __name__ == "__main__":
    main()
