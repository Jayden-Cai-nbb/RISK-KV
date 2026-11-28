import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from dag_report import verify


class DagRuntimeTests(unittest.TestCase):
    def test_actual_rv32_issues_rows_and_builds_both_live_reducer_inputs(self):
        r=verify(ROOT/"evidence/v2/dag-workers")
        self.assertEqual(r["batch"]["masks"],[2,13,15])
        self.assertEqual(r["batch"]["joins"],{4:97,9:124})
        self.assertEqual(r["cancel"]["joins"],{9:124})
