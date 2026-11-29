import sys
import json
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from dag_report import verify
from cold_dag_report import verify as verify_cold
from dag_native_report import verify_forecast
from dag_native import GraphTrace,reference
from dag_policy_report import verify as verify_policy


class DagRuntimeTests(unittest.TestCase):
    def test_same_program_scheduling_factorial_preserves_work_and_reports_both_jcts(self):
        matrix=verify_policy(ROOT/"evidence/v2/dag-policy")
        self.assertEqual(sum(map(len,matrix.values())),40)
        base=matrix["recorded"]["r4-wide-rr"];candidate=matrix["recorded"]["r4-short-flow-eager"]
        self.assertEqual(base["issued_int8_macs"],candidate["issued_int8_macs"])
        self.assertLess(candidate["workflow_cycles"]["W1"],base["workflow_cycles"]["W1"])
        self.assertGreater(candidate["first_tool_to_last_sink"],base["first_tool_to_last_sink"])

    def test_first_native_worker_requires_its_actual_tool_message(self):
        with ZipFile(ROOT/"evidence/v2/cold-dag/raw.zip") as z:
            oracle=json.loads(z.read("deploy/oracle.json"))
        trace=GraphTrace(oracle,reference(oracle),4)
        trace.event("DAG_START 0 0",None)
        with self.assertRaisesRegex(ValueError,"parents"):trace.rendered(3)
        trace.event("DAG_TOOL 1 "+str(oracle["events"][1]["cycles"]),None)
        self.assertEqual(trace.rendered(3),trace.gold["model_inputs"]["3"])

    def test_cold_dag_forecast_replays_the_same_cpu_and_all_four_policy_widths(self):
        result=verify_forecast(ROOT/"evidence/v2/cold-native")
        self.assertEqual(set(result),{"1","2","3","4"})
        self.assertEqual((result["1"]["dispatches"],result["4"]["dispatches"]),(231,225))
        self.assertTrue(all(r["workflow_cycles"]["W1"]<r["workflow_cycles"]["W2"] for r in result.values()))

    def test_empty_slots_and_live_disagreement_select_the_source_review(self):
        r=verify_cold(ROOT/"evidence/v2/cold-dag")
        self.assertEqual((r["functional_dispatches"],r["model_tasks"],r["verified_outputs"]),(225,7,14))
        self.assertEqual(r["answers"],{"10":"9","11":"4","15":"4"})
        self.assertEqual(r["final_write_notice_held_cycles"],127)

    def test_actual_rv32_issues_rows_and_builds_both_live_reducer_inputs(self):
        r=verify(ROOT/"evidence/v2/dag-workers")
        self.assertEqual(r["batch"]["masks"],[2,13,15])
        self.assertEqual(r["batch"]["joins"],{4:97,9:124})
        self.assertEqual(r["cancel"]["joins"],{9:124})
