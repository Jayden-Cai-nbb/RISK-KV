import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from agent_batch_evidence import verify


class FourWorkerBatchTests(unittest.TestCase):
    def test_four_resident_contexts_retire_the_same_mac_work_and_live_tokens(self):
        result=verify(ROOT/"evidence/v2/four-worker-batch")
        self.assertEqual(result["batch"]["issued_int8_macs"],result["serial"]["issued_int8_macs"])
        self.assertEqual(result["output_ids"],[[24,151645],[24,151645],[15,151645],[19,151645]])
        self.assertEqual((result["serial"]["launches"],result["batch"]["launches"]),(8,2))
