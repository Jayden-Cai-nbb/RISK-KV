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
from mxu_columns_report import verify_forecast as verify_columns,verify_area as verify_column_area,verify_full as verify_column_workflow
from weight_residency import analyze as weight_dse
from mxu_board import verify as verify_board_columns,physical_pair


class FourWorkerBatchTests(unittest.TestCase):
    def test_fixed_eight_row_workflow_reconciles_physical_column_timing_and_numerics(self):
        evidence=ROOT/"evidence/v2/mxu-columns"
        pair=verify_column_workflow(evidence)
        measured=read(evidence/"summary.json")
        parts=measured["efficiency"]["prefill_cycles_saved_by_category"]
        self.assertEqual(sum(parts.values()),pair["prefill_saved_cycles"])
        self.assertEqual(measured["candidate"]["issued_int8_macs"],115101671424)

    def test_two_placed_arrays_need_independent_qualified_images_and_matched_physical_work(self):
        evidence=verify_board_columns(ROOT/"evidence/v2/mxu-columns")
        self.assertEqual((evidence["vendor_interfaces"],evidence["vendor_ports"]),(9,484))
        arms=[]
        for width,key in ((4,"original_compute_sha256"),(8,"candidate_compute_sha256")):
            p=dict(status="passed",case="perf",mxu_columns=width,tile_rows=8,policy="auto",commands=42,
                   bit_sha256=str(width)*64,ltx_sha256=str(width)*64,experiment_id=width,incarnation=f"{width}-perf",
                   target_serial="unit-test",firmware_sha256="f"*64,work_sha256="a"*64,tokens=[24],messages=[9],
                   bound_compute_sha256=evidence[key],kit_sha256=evidence["joint_kit_sha256"],core_hz=50000000,
                   pmu=dict(device_cycles=1000-width,write_beats=2,retired_writes=2),read_bytes=512,write_beat_bytes=128,
                   device_seconds=.01,device_seconds_bounds=[.009,.011],clock_measurement=dict(lower_hz=49999900,upper_hz=50000100))
            arms.append((p,dict(p,case="numeric",incarnation=f"{width}-numeric",checkpoints=list(range(9)))))
        self.assertEqual(physical_pair(arms,evidence)["saved_cycles"],4)
        arms[1][0]["pmu"]["retired_writes"]=1
        with self.assertRaisesRegex(ValueError,"unsettled"):physical_pair(arms,evidence)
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
