"""Independent checks for range ownership, dependency release, and reusable token accounting."""
import copy
import hashlib
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/v2"))
from baseline import HOST, LAYOUT, memory_map
from common import MODEL, read
from replay import load_trace, prefix_capacity, schedule
from placement_report import verify as verify_placement
from placement_runtime_report import verify as verify_placement_runtime


class ExperimentTests(unittest.TestCase):
    def test_placement_admission_keeps_the_failed_high_budget_decision(self):
        evidence=verify_placement(ROOT/"evidence/v2/placement-admission")
        for rows in evidence["runs"].values():
            self.assertEqual([r["workload"] for r in rows],["W6-vu440-80000","W6-vu440-140000"])
            self.assertEqual([r["reference_columns"] for r in rows],[4,8])
            self.assertEqual([r["admission"] for r in rows],["accepted","review_required"])
        runtime=verify_placement_runtime(ROOT/"evidence/v2/placement-admission")
        self.assertEqual((runtime["calls"],runtime["model_tasks"],runtime["emissions"],runtime["scrubs"]),(324,6,12,2))

    def test_firmware_words_and_padding_are_bound_to_binary(self):
        sys.path.insert(0, str(ROOT/"tools/m1"))
        from software_cpu_cost import verify_program
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            words = ["00000013"] + ["00000000"]*16383
            info = dict(bytes=4, firmware_sha256=hashlib.sha256(bytes.fromhex("13000000")).hexdigest())
            def write():
                (folder/"firmware.hex").write_text("\n".join(words), encoding="ascii")
            write()
            verify_program(folder, info)
            for index in (0, 16383):
                words[index] = "00000001"
                write()
                with self.assertRaisesRegex(ValueError, "binary identity"):
                    verify_program(folder, info)
                words[index] = "00000013" if index == 0 else "00000000"

    def test_physical_partition_and_control_aliases(self):
        cfg = read(LAYOUT)
        audit = memory_map(cfg, read(HOST), read(MODEL/"config.json"))
        cursor = 0
        for row in audit["intervals"]:
            self.assertEqual(cursor, row["start"])
            cursor += row["bytes"]
            self.assertEqual(cursor, row["end_exclusive"])
        self.assertEqual(cursor, 2**31)
        self.assertEqual(audit["kv_bytes_per_token"], 59136)
        bad = copy.deepcopy(cfg)
        bad["kv_base"] -= 128
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            memory_map(bad, read(HOST), read(MODEL/"config.json"))
        bad_host = read(HOST)
        bad_host["mailbox_alias_base"] = 0x7ffffff8
        with self.assertRaisesRegex(ValueError, "aperture"):
            memory_map(cfg, bad_host, read(MODEL/"config.json"))

    def test_join_releases_on_target_completion(self):
        def op(key, kind, cost, *parents):
            return dict(id=key, kind=kind, service_ns=cost, parents=list(parents))
        ops = [op("join","llm",3,"tool","b"), op("a","llm",4), op("tool","tool",10),
               op("b","llm",2,"a")]
        self.assertEqual(schedule(ops)["join"], dict(ready_ns=10, start_ns=10, finish_ns=13))
        self.assertEqual(schedule(ops, zero_tool=True)["join"]["finish_ns"], 9)
        for invalid in ([op("x","tool",0,"missing")], [op("x","llm",0,"x")], ops+ops):
            with self.assertRaises(ValueError):
                schedule(invalid)

    def test_random_dags_against_precedence_and_one_lane(self):
        rng = random.Random(341)
        for _ in range(100):
            ops = [dict(id=str(i), kind=rng.choice(["llm","tool"]), service_ns=rng.randrange(6),
                        parents=[str(j) for j in range(i) if rng.random() < .15]) for i in range(20)]
            rng.shuffle(ops)
            result = schedule(ops)
            intervals = []
            for op in ops:
                row = result[op["id"]]
                self.assertEqual(row["ready_ns"], max((result[j]["finish_ns"] for j in op["parents"]), default=0))
                self.assertGreaterEqual(row["start_ns"], row["ready_ns"])
                self.assertEqual(row["finish_ns"]-row["start_ns"], op["service_ns"])
                if op["kind"] == "llm" and op["service_ns"]:
                    intervals.append((row["start_ns"], row["finish_ns"]))
            ordered = sorted(intervals)
            self.assertTrue(all(a[1] <= b[0] for a,b in zip(ordered, ordered[1:])))

    def test_cache_against_exact_common_prefix(self):
        rng = random.Random(19)
        calls = []
        for _ in range(70):
            ids = [1, 2, 3] + [rng.randrange(4) for _ in range(rng.randrange(1, 14))]
            calls.append(dict(input_ids=ids, output_ids=[rng.randrange(4), 99]))
        for block in (1, 2, 4, 8):
            expected, history = 0, []
            for row in calls:
                prompt = row["input_ids"][:-1]
                k = 0
                for past in history:
                    common = 0
                    for a,b in zip(past, prompt):
                        if a != b:
                            break
                        common += 1
                    k = max(k, common)
                expected += (k // block) * block
                history.append(row["input_ids"]+row["output_ids"][:-1])
            self.assertEqual(prefix_capacity(calls, block, 10000)["reusable_prompt_tokens"], expected)
            self.assertEqual(prefix_capacity(calls, block, 0)["reusable_prompt_tokens"], 0)
        # The emitted final token has no K/V yet, and a full hit still needs final logits.
        calls = [dict(input_ids=[1,2],output_ids=[3]),dict(input_ids=[1,2,3,4],output_ids=[7])]
        self.assertEqual(prefix_capacity(calls, 1, 32)["reusable_prompt_tokens"], 2)
        self.assertEqual(prefix_capacity(calls, 1, 1)["reusable_prompt_tokens"], 0)

    def test_trace_rejects_early_eos_and_invalid_offsets(self):
        header = dict(schema="agenttrace.v1", event="workflow", initial_kv="cold", arrival_ns=0,
                      isolation_domain="d", sampling="greedy", vocab=10, max_new=2, eos_ids=[9])
        row = dict(id="x", kind="llm", ctx_id="c", parents=[], input_ids=[0], output_ids=[2,9],
                   token_offsets_ns=[1,2], service_ns=3, stop="eos")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"trace.jsonl"
            def write(value):
                path.write_text(json.dumps(header)+"\n"+json.dumps(value), encoding="utf-8")
            write(row)
            self.assertEqual(load_trace(path), (header,[row]))
            for patch in (dict(output_ids=[9,9]), dict(output_ids=[2,10]), dict(token_offsets_ns=[2,1]),
                          dict(token_offsets_ns=[1,4]), dict(stop="length"), dict(input_ids=[False])):
                write(row | patch)
                with self.assertRaises(ValueError):
                    load_trace(path)


if __name__ == "__main__":
    unittest.main()
