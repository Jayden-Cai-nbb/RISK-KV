"""Offline audits. No GPU, weights, external simulator or public download required."""
import csv
from hashlib import sha256
from pathlib import Path
import struct
import sys
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/v2"))
from balance_report import audit, phase, read_csv, sources
from balance_vectors import EVIDENCE, native, oracle
from common import read, sha


class Arithmetic(unittest.TestCase):
    def test_signed_and_dropped_groups(self):
        # One surviving query must preserve the read even if its peer has a large offset.
        n = 33
        p = bytearray(n*2)
        p[0], p[32], p[n], p[-1] = 128, 7, 5, 255
        v = bytearray(n*128)
        v[0], v[32*128] = 128, 127
        acc = struct.unpack("<256q", oracle(p, [0, 17, 31, 16], v, n))
        self.assertEqual(acc[0], 16384 << 16)
        self.assertEqual(acc[128], -127)
        self.assertEqual(sum(x != 0 for x in acc), 2)

    def test_zero_elision_has_equal_integer_value(self):
        removed = 0
        for _, n, p, da, v, gold in native(EVIDENCE):
            rows = bytearray(v)
            groups = (n + 31)//32
            for t in range(n-1):
                if all(p[h*n+t] == 0 or da[h*groups+t//32] > 16 for h in range(2)):
                    rows[t*128:(t+1)*128] = bytes([0x75])*128
                    removed += 1
            self.assertEqual(oracle(p, da, rows, n), gold)
        self.assertGreater(removed, 0)

    def test_wrong_saved_timing_rejected(self):
        d = dict(ms={"full": 1}, samples={"full": [1, 3, 3]})
        with self.assertRaises(ValueError):
            phase(d)


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = read(EVIDENCE / "summary.json")
        cls.report = cls.record["results"]

    def test_recompute_and_provenance(self):
        sources(self.record)
        for f, expected in self.record["inputs"].items():
            self.assertEqual(sha(EVIDENCE / f), expected)
        report, generated = audit(EVIDENCE)
        self.assertEqual(report, self.report)
        for k, blob in generated.items():
            self.assertEqual(blob, (EVIDENCE / k).read_bytes(), k)
        self.assertTrue(all(report["discovery_files"].values()))

    def test_ordered_retirement_and_switching(self):
        with ZipFile(EVIDENCE / "pv-live.zip") as z:
            specialized = read_csv(z, "row_skip.csv")
            shared = read_csv(z, "shared.csv")
            self.assertEqual(shared, specialized)
            for row in shared:
                self.assertGreater(row["cycles"], row["first_output"])
                self.assertGreater(row["first_output"], row["last_retire"])
                self.assertEqual(row["writes"], 1)
                self.assertLessEqual(row["reads"], row["n"]-1)
            weights = read_csv(z, "projection.csv")
            self.assertTrue(all(r["writes"] == 0 and r["last_retire"] == 0 for r in weights))
            for r in weights:
                self.assertLessEqual(r["reads"], r["n"] + 4 + r["n"]//128)

    def test_all_bus_profiles_use_matched_work(self):
        by_case = {}
        with (EVIDENCE / "bus.csv").open() as src:
            for row in csv.DictReader(src):
                key = row["family"], row["bus"], row["sample"]
                arms = by_case.setdefault(key, {})
                self.assertNotIn(row["arm"], arms)
                arms[row["arm"]] = row
                self.assertLessEqual(float(row["port_busy"]), 1.)
        for key, arms in by_case.items():
            self.assertEqual(len(arms), 8)
            self.assertEqual(len({r["valid_positions"] for r in arms.values()}), 1)
            self.assertEqual(arms["shared"]["cycles"], arms["row_skip"]["cycles"])
            self.assertLessEqual(int(arms["row_skip"]["reads"]), int(arms["row_forward"]["reads"]))
            if key[0] == "density" and key[2] == "4":
                self.assertEqual(arms["row_skip"]["cycles"], arms["row_forward"]["cycles"])
            if key[0] == "density" and key[2] == "0":
                self.assertEqual(arms["row_skip"]["reads"], "0")

    def test_predictions_recalculated_without_int8_selection(self):
        with (EVIDENCE / "operators.csv").open() as src:
            rows = list(csv.DictReader(src))
        for r in rows:
            expected = "attention" if int(r["kv_bytes"]) >= int(r["weight_bytes"]) else "linear"
            self.assertEqual(r["prediction"], expected)
            self.assertAlmostEqual(float(r["full_ms"]), min(float(r["grouped_ms"]), float(r["cudnn_ms"])))
        discovery = {(r["model"], r["batch"], r["tokens"]) for r in rows if r["subset"] == "grid"}
        test = {(r["model"], r["batch"], r["tokens"]) for r in rows if r["subset"] == "holdout"}
        self.assertTrue(discovery.isdisjoint(test))
        self.assertEqual(len(test), 15)
        self.assertEqual(self.report["correct_predictions"]["holdout_bf16"][1], len(test))

    def test_frozen_fault_mutation(self):
        d = read(EVIDENCE / "diagnostics.json")["completion_race"]
        src = (ROOT / "rtl/v2/rkv_pv_stream.sv").read_text()
        a = src.index("    // No memory response is legal")
        b = src.index("    assign cmd_ready", a)
        prior = (src[:a] + src[b:]).replace("clean_boundary && ", "")
        self.assertEqual(sha256(prior.encode()).hexdigest(), d["rtl_sha256"])
        self.assertIn("raced with memory error", d["first_error"])
