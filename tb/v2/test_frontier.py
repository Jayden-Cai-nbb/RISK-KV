"""Offline serving-model invariants, measured evidence and independent byte-trace checks."""
import csv
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/v2"))

from common import read, sha
from frontier import ARCHIVE, settings
from frontier_native import collect_reads, collect_writes, fixture, tile_fixture, sweep
from frontier_rtl import software
from frontier_sim import Costs, Retention, Config, simulate, plan, choose, linear
from frontier_traces import Request, FROZEN, TOKEN_BYTES, mooncake


class Clock:
    def prefill(self, prefix, tail):
        return tail

    def move(self, mode, blocks):
        return blocks * (600 if mode == "h2d" else 1)

    def step(self, b, pos, backend):
        return 10


class Simulation(unittest.TestCase):
    def test_loader_rejects_hash_reparenting_and_reversed_time(self):
        with TemporaryDirectory() as temp:
            p = Path(temp) / "t.jsonl"
            def row(t, hashes):
                return json.dumps(dict(input_length=1025, output_length=1, timestamp=t, hash_ids=hashes))
            p.write_text(row(7, [0, 1, 2]) + "\n")
            self.assertEqual(mooncake(p)[0].blocks, (0, 1))
            for other in (row(6, [0, 1, 3]), row(8, [4, 1, 3]), row(7, [0, 1])):
                p.write_text(row(7, [0, 1, 2]) + "\n" + other)
                with self.assertRaises(ValueError):
                    mooncake(p)

    def test_ancestors_survive_and_admission_charges_only_insertions(self):
        for policy in ("lru", "second"):
            cache = Retention(112, policy)
            self.assertEqual(cache.limit, 2)
            if policy == "second":
                self.assertEqual(cache.publish((1, 2, 3)), 0)
            self.assertEqual(cache.publish((1, 2, 3)), 2)
            self.assertEqual(cache.publish((1, 2)), 0)
            count = cache.publish((1, 4))
            if policy == "second":
                self.assertEqual(count, 0)
                count = cache.publish((1, 4))
            self.assertEqual(count, 1)
            self.assertEqual(list(cache.live), [4, 1])
            self.assertEqual(cache.evicted, 1)
            self.assertEqual(cache.publish((8, 9)), 0 if policy == "second" else 2)
            self.assertEqual(cache.peak, 2)

    def test_last_prompt_token_reserved_and_expensive_offload_bypassed(self):
        local, host = Retention(56, "lru"), Retention(112, "lru")
        local.publish((0,))
        host.publish((0, 1))
        cost = Clock()
        def price(n, **kw):
            return plan(Request(0, n, 1, (0, 1)), local, host, cost, Config(**kw))
        self.assertEqual(price(512)[-2:], (0, 0))
        self.assertEqual(price(1024, link_speed=2)[-2:], (1, 0))
        self.assertEqual(price(1025)[-2:], (1, 0))
        self.assertEqual(price(1025, link_speed=2)[-2:], (1, 1))

    def test_queue_eos_and_idle_clock(self):
        cfg = Config(gpu_mib=0, batch=2, quantum=1)
        jobs = [Request(5, 2, 3, ()), Request(5, 2, 2, ()), Request(105, 5, 1, ())]
        result = simulate(jobs, Clock(), cfg)
        # Two prefills, one two-row step, one single-row step, then an idle gap.
        self.assertEqual(result["finish_s"], 0.105)
        self.assertEqual(result["busy_s"], 0.029)
        self.assertEqual(result["mean_batch"], 1.5)
        self.assertEqual(result["jct95_ms"], 24)
        self.assertEqual(result["wait95_ms"], 2)
        self.assertEqual(result["kv_efficiency"], 1)
        self.assertAlmostEqual(result["decode_kv_gib"] * 2**30, 10 * TOKEN_BYTES)
        with self.assertRaises(ValueError):
            simulate([Request(0, 8192, 1, ())], Clock(), cfg)
        with self.assertRaises(ValueError):
            simulate(jobs, Clock(), replace(cfg, batch=3))

    def test_no_lookahead_or_starvation(self):
        calls = [Request(t, p, n, ()) for t, p, n in [(0, 300, 3), (0, 90, 9), (2, 100, 1)]]
        slot = [[0, 100, 4]]
        cfg = Config(window=3)
        self.assertEqual(choose(calls, 0, slot, 0, 0, cfg, 0), 1)
        self.assertEqual(choose(calls, 0, slot, 2, 0, cfg, 0), 2)
        self.assertEqual(choose(calls, 0, slot, 2, 0, cfg, 2), 0)
        self.assertEqual(choose(calls, 0, slot, 2, 0, replace(cfg, stretch=2), 0), 1)

    def test_linear_endpoints(self):
        prices = [(1, 2), (3, 10)]
        self.assertEqual([linear(prices, x) for x in (0, 1, 2, 3)], [2, 2, 6, 10])
        with self.assertRaises(ValueError):
            linear(prices, 4)


class Evidence(unittest.TestCase):
    def test_device_pairs_and_validation(self):
        gpu, pair, cut, summary = [read(ARCHIVE / f"{k}.json") for k in ("gpu", "pair", "cut", "summary")]
        for record in (gpu, pair, cut, summary):
            for name, digest in record["sources"].items():
                self.assertEqual(sha(ROOT / name), digest, name)
        costs = Costs(gpu, pair, cut)
        self.assertEqual(costs.check(gpu, pair), summary["results"]["validation"])
        self.assertEqual(cut["calibration"], sha(ARCHIVE / "gpu.json"))
        for name in ("gpu", "pair", "cut"):
            self.assertEqual(summary["results"][name + "_sha256"], sha(ARCHIVE / f"{name}.json"))
        self.assertEqual(gpu["trace_sha256"], sha(FROZEN))
        self.assertEqual(len(cut["rows"]), 20)
        with ZipFile(FROZEN) as z:
            for key, w in pair["workflows"].items():
                ops = [json.loads(s) for s in z.read(key + "/workload.jsonl").splitlines()[1:]]
                expected = [op["output_ids"] for op in ops if op["kind"] == "llm"]
                for arm in w["arms"]:
                    self.assertEqual(arm["tokens"], expected)
                    self.assertEqual(arm["median_ms"], median(arm["samples_ms"]))
        with (ARCHIVE / "sweep.csv").open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2 * len(set(cfg for _, cfg in settings())))
        self.assertEqual(len(rows), summary["results"]["rows"])
        for row in rows:
            self.assertLessEqual(float(row["host_fraction"]), float(row["hit_fraction"]))
            self.assertLessEqual(float(row["busy_s"]), float(row["finish_s"]))
            self.assertLessEqual(float(row["kv_efficiency"]), 1.)

    def test_layout_and_rtl(self):
        native, rtl = [read(ARCHIVE / f"{name}.json") for name in ("native", "rtl")]
        for record in (native, rtl):
            for name, digest in record["sources"].items():
                self.assertEqual(sha(ROOT / name), digest, name)
        writes = collect_writes()
        reads, matched = collect_reads(writes)
        self.assertEqual(matched, native["matched_bytes"])
        self.assertEqual(sweep(writes, reads), native["rows"])
        stream = fixture(writes)
        for key, buf in (("fixture_sha256", stream), ("tile_sha256", tile_fixture(reads))):
            self.assertEqual(sha256(buf).hexdigest(), native[key])
            self.assertEqual(native[key], rtl[key])
        values = [int(s, 16) for s in stream.splitlines()]
        with ZipFile(ARCHIVE / "rtl-raw.zip") as logs:
            for arm in rtl["arms"]:
                if arm["unit"] == "pack":
                    lines, bit = arm["lines"], arm["bank_bit"]
                    label = f"lines{lines}-bit{bit}"
                    self.assertEqual(software(values, lines, bit), arm["writes"])
                    self.assertEqual(arm["bytes"], len(values))
                else:
                    label = "tile"
                    self.assertEqual(arm["inputs"], 550)
                    self.assertEqual(arm["outputs"], len(reads))
                log = logs.read(label + ".log").decode()
                self.assertIn("PASS", log.splitlines())
                self.assertIn(f"cycles={arm['cycles']}", log)
                self.assertIn("Found and reported 0 problems", logs.read(label + "-synth.log").decode())
