"""Check W1 restoration accounting against published native observations."""
import csv
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from w1_ablation_report import cpu_cost, paired, verify_bundle
from w1_traffic import expected_traffic


class RestoreAblationTests(unittest.TestCase):
    def test_published_full_w1_pairs_and_native_traffic(self):
        directory = ROOT/"evidence/v2/w1-restore-ablation"
        result = verify_bundle(directory)
        self.assertEqual(result, dict(status="passed", runs=9, commands=648, paired_comparisons=9))
        report = json.loads((directory/"summary.json").read_bytes())
        self.assertEqual(report["seeds"], [7440,7441,7442])
        traffic = {(r["native_read_bytes"],r["native_write_beat_bytes"],r["firmware"]["strobed_write_bytes"])
                   for r in report["runs"].values()}
        self.assertEqual(traffic, {(32625827328,518309376,516558112)})
        for seed in report["seeds"]:
            subs = [report["runs"][f"{seed}-{p}"]["restore"]["segment_submissions"] for p in ("flat","strided","auto")]
            self.assertEqual(subs,[58688,1792,0])

    def test_uniform_ddr_overcount_cannot_hide_behind_unchanged_pair_deltas(self):
        directory = ROOT/"evidence/v2/w1-restore-ablation"
        tampered = json.loads((directory/"summary.json").read_bytes())
        for run in tampered["runs"].values():
            run["native_read_bytes"] += 64
        with patch("w1_ablation_report.read",return_value=tampered):
            with self.assertRaisesRegex(ValueError,"Changed native byte totals"):
                verify_bundle(directory)

    def test_layout_oracle_matches_native_reads_writes_and_byte_enables(self):
        archive = ROOT/"evidence/v2/w1-runtime"
        with ZipFile(archive/"raw.zip") as z:
            layout = json.loads(z.read("fixture/layout.json"))
        with (archive/"commands.csv").open(encoding="utf-8",newline="") as src:
            hits = [r for r in csv.DictReader(src) if r["run"]=="restore" and r["op"]=="restore"]
        with (ROOT/"evidence/v2/native-rtl/copy-cycles.csv").open(encoding="utf-8",newline="") as src:
            micro = {r["case"]:r for r in csv.DictReader(src) if r["seed"]=="7440" and r["frontend"]=="PicoRV32"}
        for hit in hits:
            length, slot = int(hit["count"]), int(hit["slot"])
            flat = expected_traffic(layout,slot,length,"flat")
            tiled = expected_traffic(layout,slot,length,"strided")
            self.assertEqual((flat["copy_descriptors"],tiled["copy_descriptors"]),(29344,896))
            self.assertEqual(flat["traffic_digest"],tiled["traffic_digest"])
            self.assertNotEqual(flat["traffic_digest"],expected_traffic(layout,1-slot,length,"flat")["traffic_digest"])
            for key in ("native_read_beats","native_write_beats"):
                self.assertEqual(flat[key],int(hit[key]))
            self.assertEqual(flat["strobed_write_bytes"],int(micro[f"match-{length}-flat"]["strobed_bytes"]))

    def test_paired_jct_keeps_overlap_and_signed_regressions(self):
        base = dict(path="flat",jct={"device_cycles":1000},stage_cycles={"restore":100,"prefill":800},
                    firmware_and_handoff_cycles=100, firmware={"instructions":200,"nonwaiting_cycles":600,
                    "strobed_write_bytes":64},restore={"cycles":100,"to_consume_cycles":122,"instructions":40,"nonwaiting_cycles":60},
                    native_read_bytes=256,native_write_beat_bytes=128)
        other = dict(base,path="auto",jct={"device_cycles":1002},stage_cycles={"restore":90,"prefill":816},
                     firmware_and_handoff_cycles=96, restore={"cycles":90,"to_consume_cycles":120,"instructions":2,"nonwaiting_cycles":5})
        delta=paired(7440,base,other)
        self.assertEqual((delta["saved_cycles"],delta["restore_saved_cycles"],delta["other_command_saved_cycles"],
                          delta["handoff_saved_cycles"]),(-2,10,-16,4))
        self.assertEqual(delta["restore_nonwaiting_saved"],55)
        self.assertEqual(delta["restore_to_consume_saved_cycles"],2)
        with self.assertRaisesRegex(ValueError,"MMIO wait"):
            cpu_cost(8,dict(status_wait_cycles=4,segment_wait_cycles=5,other_mmio_wait_cycles=0))
