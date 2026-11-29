"""Record MAServeBench fork/join DAGs with a local Hugging Face model and exact tokens."""
import argparse
import json
import os
import re
import sys
import time
from importlib.metadata import version
from pathlib import Path

from common import MODEL, PROFILE, ROOT, manifest, model_identity, read, revision, save, sha

MAS_COMMIT = "22483ab5df5eff562061953d564aac47a9423c2f"
GSM_TEST_SHA256 = "3730d312f6e3440559ace48831e51066acaca737f6eabec99bccb9e4b3c39d14"
CASES = ROOT / "configs/v2/workloads.json"
MXU_AREA = "evidence/v2/mxu-columns/area.json"
MXU_PILOT = "evidence/v2/mxu-columns/forecast.json"


def placement_case(budget):
    """Admit previously routed designs, then minimize measured first-prefill service cycles."""
    from mxu_columns_report import verify_area, verify_forecast
    directory = ROOT / "evidence/v2/mxu-columns"
    routed = verify_area(directory)
    pilot = verify_forecast(directory)["pilot"][0]
    rows = []
    qualifying = []
    for cols in (4, 8):
        data = routed[f"cols{cols}"]
        cycles = pilot[f"c{cols}_cycles"]
        setup = float(data["reg_setup_ns"])
        hold = float(data["reg_hold_ns"])
        rows.append(dict(path=MXU_AREA, title=f"{cols}-column MXU",
                         content=f"{cols} columns: {data['luts']} LUTs, register setup {setup:+.3f} ns, "
                                 f"register hold {hold:+.3f} ns, first 8-token prefill {cycles} cycles."))
        if data["luts"] <= budget and min(setup, hold) >= 0:
            qualifying.append((cycles, cols))
    if not qualifying:
        raise ValueError("No measured design fits the requested region")
    return dict(query=f"The FPGA region has {budget} LUTs. Choose the fastest measured MXU that fits this LUT budget "
                      "and meets register setup and hold. Return only its column count.",
                expected=str(min(qualifying)[1]), sources=rows, provenance=[MXU_AREA, MXU_PILOT],
                placement_lut_budget=budget)


def selected_cases(args):
    local = read(CASES)
    for name in args.cases:
        if name == "W6":
            for budget in (80000,140000):
                yield f"W6-vu440-{budget}", placement_case(budget)
            continue
        if name != "GSM8K":
            yield name, local.get(name, {})
            continue
        if not args.gsm8k_test or sha(args.gsm8k_test) != GSM_TEST_SHA256:
            raise ValueError("GSM8K requires the pinned official test.jsonl")
        with args.gsm8k_test.open(encoding="utf-8") as stream:
            for index in range(args.gsm8k_count):
                row = json.loads(next(stream))
                expected = row["answer"].rsplit("#### ", 1)[1].strip().replace(",", "")
                yield f"W3-gsm8k-{index:04}", dict(query=row["question"], expected=expected, sources=[],
                                                    aggregation="vote", dataset_row=index)


class LocalQwen:
    mode = "local_hf"

    def __init__(self, directory, device):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        self.model = "Qwen/Qwen3-0.6B"
        self.device = device
        self.tokenizer = AutoTokenizer.from_pretrained(directory, local_files_only=True)
        self.vocab = read(directory / "config.json")["vocab_size"]
        eos = read(directory / "generation_config.json")["eos_token_id"]
        self.eos = {eos} if isinstance(eos, int) else set(eos)
        self.requests = {}
        if device == "isa":
            from isa_backend import load_engine_inputs, make_engine
            self.capacity = 512
            self.engine = make_engine(*load_engine_inputs(directory), self.capacity, 2)
            self.next_slot = 0
            self.dtype = "native_int8"
            self.backend_name = "opentpu-isa"
        else:
            self.net = AutoModelForCausalLM.from_pretrained(
                directory, torch_dtype=torch.bfloat16, attn_implementation="eager",
                local_files_only=True).to(device).eval()
            self.capacity = self.net.config.max_position_embeddings
            self.dtype = "bfloat16"
            self.backend_name = "transformers-" + device

    def hf_tokens(self, ids, limit):
        import torch
        tokens = torch.tensor([ids], device=self.device)
        past = None
        with torch.inference_mode():
            for _ in range(limit):
                result = self.net(input_ids=tokens, past_key_values=past, use_cache=True, logits_to_keep=1)
                past = result.past_key_values
                tokens = result.logits[:, -1].argmax(-1, keepdim=True)
                token = int(tokens.item())
                yield token
                if token in self.eos:
                    return

    def isa_tokens(self, ids, limit, commands):
        import numpy as np
        from isa_backend import clear_slot
        slot = self.next_slot
        self.next_slot = 1 - slot
        if self.engine.poss[slot]:
            before = time.perf_counter_ns()
            clear_slot(self.engine, slot)
            commands.append(dict(slot=slot, op="clear", bytes=self.engine.image.kv_bytes,
                                 host_ns=time.perf_counter_ns()-before))
        part = ids
        for index in range(limit):
            pos = self.engine.poss[slot]
            before = time.perf_counter_ns()
            for chunk, logits in self.engine.prefill_chunks(part, seq=slot, chunk=4):
                after = time.perf_counter_ns()
                commands.append(dict(slot=slot, op="prefill" if index == 0 else "decode",
                                     position=pos, tokens=len(chunk), host_ns=after-before))
                pos += len(chunk)
                before = after
            if logits is None or not np.isfinite(logits).all():
                raise ValueError(f"Invalid ISA logits at position {pos}")
            token = int(logits.argmax())
            yield token
            if token in self.eos:
                return
            part = [token]

    def invoke(self, system_prompt, user_prompt, metadata):
        from app.llm_backends import LLMResult
        start = time.time()
        clock = time.perf_counter_ns()
        messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}]
        ids = self.tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True,
                                                 enable_thinking=False)
        limit = metadata["request_max_output_tokens"]
        if not ids or limit < 1 or len(ids) + limit - 1 > self.capacity:
            raise ValueError("Request outside the model context length")
        output, offsets, commands = [], [], []
        tokens = self.isa_tokens(ids, limit, commands) if self.device == "isa" else self.hf_tokens(ids, limit)
        for token in tokens:
            output.append(token)
            offsets.append(time.perf_counter_ns() - clock)
            if len(output) == 1:
                metadata["_on_first_token"](start + offsets[0] / 1e9)
        content = self.tokenizer.decode(output, skip_special_tokens=True)
        elapsed = time.perf_counter_ns() - clock
        stop = "eos" if output[-1] in self.eos else "length"
        rid = metadata["request_id_for_backend"]
        self.requests[rid] = dict(input_ids=ids, output_ids=output, token_offsets_ns=offsets,
                                  stop=stop, service_ns=elapsed)
        if commands:
            self.requests[rid]["isa_commands"] = commands
        first = start + offsets[0] / 1e9
        details = dict(output_token_ids=output, backend_finish_reason=stop, backend_prompt_tokens=len(ids),
                       backend_completion_tokens=len(output), backend_total_tokens=len(ids)+len(output),
                       first_token_ts=first, ttft_sec=offsets[0]/1e9)
        return LLMResult(content, rid, 0.0, start, first, first, start+elapsed/1e9, elapsed/1e9, details)


class EvidenceLookup:
    """A bounded local tool. Return matching source lines and their provenance to the workers."""
    name = "local_repo"

    def __init__(self, sources):
        self.sources = sources

    def search(self, query, **kwargs):
        from app.search_providers import SearchResult
        from app.tracing import stable_hash
        start = time.perf_counter()
        hits = []
        for source in self.sources:
            if "content" in source:
                hits.append(dict(title=source["title"],content=source["content"]))
                continue
            lines = (ROOT / source["path"]).read_text(encoding="utf-8").splitlines()
            matches = [(n, line.strip()) for n, line in enumerate(lines, 1) if source["match"] in line]
            if not matches:
                raise ValueError(f"Missing expected source excerpt in {source['path']}")
            hits.extend(dict(title=source["path"], line=n, content=line) for n, line in matches)
        elapsed = time.perf_counter() - start
        return SearchResult(self.name, query, hits, "", stable_hash(hits), elapsed, 0.0, elapsed)


def record(name, case, backend, identity, bench, args):
    from app.motifs.families import FamilyWorkload
    from app.runtime import WorkloadConfig
    from app.runtime_factory import build_trace_context
    from app.specs import load_experiment
    from app.tracing import stable_hash
    directory = args.output / name
    directory.mkdir()
    if name == "public":
        experiment = load_experiment(bench / "mas_workflow/configs/benchmark/experiment.json")
        query, spec, sources = experiment.task.task_input, experiment.compile(), []
    else:
        query, sources = case["query"], case["sources"]
        formatting = "Return the requested integer only, with no other text."
        if args.prompt_policy == "grounded":
            formatting = ("Use the supplied tool evidence or worker results. Resolve named constants "
                          "using their configuration values. The role index and source line number "
                          "are metadata. Output just the final decimal digits.")
        spec = {"family": "parallel_aggregate", "width": 2,
                "aggregation": case.get("aggregation", "vote" if name == "W3" else "concat_summary"),
                "roles": {"worker": {"instructions": formatting, "tools": ["search"] if sources else []},
                          "collector": {"instructions": formatting}}}
        if args.prompt_policy == "solve-reduce":
            spec["aggregation"] = "concat_summary"
            spec["roles"]["worker"]["instructions"] = (
                "Solve the word problem. Show your arithmetic and finish with the numeric answer.")
            spec["roles"]["collector"]["instructions"] = (
                "Check the two solutions against the problem. Return only the final integer in decimal digits.")
    config = WorkloadConfig(topology_name="composition", run_id=directory.parent.name+"-"+name,
                            task_id=name, instance_id=name, query=query, num_agents=2, mode="motif",
                            model=identity["id"], llm_mode=backend.mode, max_output_tokens=args.max_new,
                            max_concurrent_llm_calls=1, tool_mode="live", search_provider="local_repo",
                            trace_dir=directory / "native", backend_base_url="in-process",
                            extra={"generation": {"temperature": 0, "chat_template_kwargs": {"enable_thinking": False}}})
    runner = FamilyWorkload(config, spec=spec, llm=backend, search_provider=EvidenceLookup(sources),
                            trace=build_trace_context(config))
    started = time.perf_counter_ns()
    summary = runner.run()
    elapsed = time.perf_counter_ns() - started
    if summary["status"] not in {"completed", "accepted"}:
        raise RuntimeError(f"{name} ended with {summary['status']}")
    graph = runner.trace.execution_graph.validate(replay=True)
    answer = next(a["content"] for a in graph.artifacts.values() if a["hash"] == summary["final_answer_hash"])
    if stable_hash(answer) != summary["final_answer_hash"]:
        raise ValueError("Workflow output identity mismatch")
    header = dict(schema="agenttrace.v1", event="workflow", workflow_id=config.run_id, workload=name,
                  model=identity, dtype=backend.dtype, backend=backend.backend_name, initial_kv="cold",
                  isolation_domain=config.run_id, sampling="greedy", enable_thinking=False,
                  eos_ids=sorted(backend.eos), max_new=args.max_new,
                  prompt_policy="upstream" if name == "public" else args.prompt_policy,
                  timebase="host perf_counter_ns", arrival_ns=0, vocab=backend.vocab)
    trace = directory / "workload.jsonl"
    if "dataset_row" in case:
        header.update(dataset="GSM8K-test", dataset_sha256=GSM_TEST_SHA256, dataset_row=case["dataset_row"])
    if "placement_lut_budget" in case:
        header.update(placement_lut_budget=case["placement_lut_budget"],
                      evidence_sha256={f:sha(ROOT/f) for f in case["provenance"]})
    operations = []
    for oid, op in graph.operations.items():
        parents = sorted(set(op.parents) | {src for src, dst, _ in graph.edges if dst == oid})
        row = dict(id=oid, kind=op.kind, parents=parents, role=op.identities["role"],
                   ctx_id=op.identities["agent_instance_id"], service_ns=round(op.duration_sec*1e9))
        if op.kind == "llm":
            row.update(backend.requests.pop(op.request_id))
        else:
            row["snapshot"] = op.snapshot
        operations.append(row)
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        for row in [header, *operations]:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    expected = case.get("expected")
    quality = None if expected is None else dict(expected=expected, exact_answer=answer.strip() == expected,
                                                 integer_format=bool(re.fullmatch(r"[0-9]+", answer.strip())))
    return dict(workload=name, answer=answer, quality=quality, application_wall_ns=elapsed,
                native_jct_s=summary["end_to_end_latency"], operations=len(operations),
                native_events_sha256=sha(runner.trace.trace_path), trace_sha256=sha(trace),
                sources={f:sha(ROOT/f) for f in case.get("provenance",[s["path"] for s in sources])})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--maservebench", type=Path, required=True)
    p.add_argument("--model", type=Path, default=MODEL)
    p.add_argument("--device", choices=["cuda", "cpu", "isa"], required=True)
    p.add_argument("--max-new", type=int, default=32)
    p.add_argument("--prompt-policy", choices=["plain","grounded","solve-reduce"], default="plain",
                   help="Local role instruction for W1-W3 and W6; public always uses the upstream task")
    p.add_argument("--cases", nargs="+", choices=["public", "W1", "W2", "W3","GSM8K","W6"], default=["W1","W2","W3","public"])
    p.add_argument("--gsm8k-test", type=Path, help="Pinned official test.jsonl (only needed for GSM8K)")
    p.add_argument("--gsm8k-count", type=int, default=30, help="First N distinct official test rows")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.max_new < 1 or len(set(args.cases)) != len(args.cases) or not 1 <= args.gsm8k_count <= 1319:
        p.error("Need a positive token limit, distinct cases and a GSM8K sample count in 1..1319")
    if args.prompt_policy == "solve-reduce" and set(args.cases) - {"W3", "GSM8K"}:
        p.error("solve-reduce is the W3 arithmetic task variant")
    bench = args.maservebench.resolve()
    if revision(bench) != MAS_COMMIT:
        p.error("MAServeBench commit differs from the recorded adapter contract")
    sys.path.insert(0, str(bench / "mas_workflow"))
    args.output.mkdir(parents=True, exist_ok=False)
    os.environ["HF_HUB_OFFLINE"] = "1"
    report = manifest([Path(__file__).resolve(), ROOT / "tools/v2/common.py", ROOT / "tools/v2/isa_backend.py", PROFILE, CASES])
    report.update(status="running", benchmark_commit=MAS_COMMIT, workloads=[])
    save(args.output / "manifest.json", report)
    try:
        import torch
        identity = model_identity(args.model)
        report.update(model=identity, versions={p: version(p) for p in ("torch","transformers","tokenizers","numpy","safetensors")},
                      device=torch.cuda.get_device_name() if args.device == "cuda" else args.device)
        backend = LocalQwen(args.model, args.device)
        for name, case in selected_cases(args):
            result = record(name, case, backend, identity, bench, args)
            report["workloads"].append(result)
            save(args.output / "manifest.json", report)
            print(name, result["operations"], result["quality"], flush=True)
        report["status"] = "completed"
    except BaseException as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save(args.output / "manifest.json", report)


if __name__ == "__main__":
    main()
