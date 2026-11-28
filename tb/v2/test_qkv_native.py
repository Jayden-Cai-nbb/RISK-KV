import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from qkv_report import verify


class NativeQueueTests(unittest.TestCase):
    def test_all_52_projection_pairs_and_the_unmodified_reference(self):
        result=verify(ROOT/"evidence/v2/qkv-native")
        self.assertEqual(set(result),{"nominal","zero_stall","long_read","asymmetric"})
        self.assertEqual(result["nominal"]["baseline_peer_no_native_command"],364)
        self.assertEqual(result["asymmetric"]["best"],["fork16"])
