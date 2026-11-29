import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from agent_batch_evidence import verify
from paged_report import verify as verify_pages,verify_factorial
from tile_report import verify as verify_tiles,verify_width_proof
from w1_tile_report import verify as verify_full_w1
from w1_operators import profile as operator_profile
from common import read
from mxu_columns_report import verify_forecast as verify_columns,verify_area as verify_column_area
from weight_residency import analyze as weight_dse


class FourWorkerBatchTests(unittest.TestCase):
    def test_eight_physical_columns_preserve_the_pilot_payload_and_full_graph_arithmetic(self):
        d=verify_columns(ROOT/"evidence/v2/mxu-columns")
        self.assertEqual(d["pilot"][0]["c4_read_bytes"],d["pilot"][0]["c8_read_bytes"])
        self.assertEqual(d["wide_tiles"],30)
        self.assertLess(d["candidate_advances"],d["baseline_advances"])
        directory=ROOT/"evidence/v2/mxu-columns"
        self.assertEqual(verify_column_area(directory)["delta"]["dsps"],32)
        self.assertEqual(weight_dse(),read(directory/"sram.json"))

    def test_complete_w1_tile_pair_matches_all_emissions_and_operator_work(self):
        directory=ROOT/"evidence/v2/w1-prefill-wide"
        result=verify_full_w1(directory)
        self.assertGreater(result["jct_saved_cycles"],0)
        self.assertEqual(operator_profile(directory),read(directory/"operators.json"))

    def test_wide_prefill_has_identical_real_work_and_downstream_logits(self):
        result=verify_tiles(ROOT/"evidence/v2/prefill-tile")
        self.assertEqual(result["tile4"]["prefill_int8_macs"],result["tile8"]["prefill_int8_macs"])
        self.assertEqual(result["tile4"]["prefill_weight_payload"],2*result["tile8"]["prefill_weight_payload"])
        self.assertIn("inductive_lifecycle",verify_width_proof(ROOT/"evidence/v2/prefill-tile/wide-formal.zip"))

    def test_paged_attention_keeps_logits_and_releases_after_the_late_write(self):
        rows=verify_pages(ROOT/"evidence/v2/paged-attention")
        self.assertEqual([r["live_pages"] for r in rows],[36,109,29,9,4])
        self.assertEqual(rows[2]["physical_bytes"],27439104)
        r=verify_factorial(ROOT/"evidence/v2/paged-attention")
        self.assertTrue(all(delta==0 for delta in r["interaction_differences"].values()))

    def test_four_resident_contexts_retire_the_same_mac_work_and_live_tokens(self):
        result=verify(ROOT/"evidence/v2/four-worker-batch")
        self.assertEqual(result["batch"]["issued_int8_macs"],result["serial"]["issued_int8_macs"])
        self.assertEqual(result["output_ids"],[[24,151645],[24,151645],[15,151645],[19,151645]])
        self.assertEqual((result["serial"]["launches"],result["batch"]["launches"]),(8,2))
