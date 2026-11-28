import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from resource_model import Work,replay
from resource_evidence import verify


class ResourceTests(unittest.TestCase):
    def test_holdouts_are_independent_and_predictions_precede_native_measurements(self):
        r=verify(ROOT/"evidence/v2/resource-model")
        self.assertEqual((r["grid_points"],r["feasible"],r["n0_commands"]),(32,31,5))
        self.assertEqual(r["heldout"]["batch"]["observed"],13053750)

    def test_dma_and_npu_share_ddr_until_their_own_retirements(self):
        jobs=[Work("a","npu",compute=4,memory=60),Work("b","dma",before=2,memory=40),
              Work("join","cpu",("a","b"),before=3)]
        r=replay(jobs,{"npu":1,"dma":1,"cpu":1},10,0)
        self.assertEqual((r["end"]["a"],r["end"]["b"],r["cycles"]),(10,10,13))
        self.assertEqual(r["ddr_bytes"],100)

    def test_pages_are_held_until_release_and_an_unadmittable_node_is_reported(self):
        jobs=[Work("a","cpu",reserve=8),Work("b","npu",("a",),compute=4,release=8),
              Work("c","cpu",reserve=8),Work("d","dma",("c",),before=2,release=8)]
        r=replay(jobs,{"npu":1,"cpu":1,"dma":1},64,8)
        self.assertEqual((r["start"]["c"],r["cycles"],r["peak_kv_bytes"]),(4,6,8))
        with self.assertRaisesRegex(ValueError,"insufficient resident KV"):replay(jobs,{"npu":1,"cpu":1,"dma":1},64,7)

    def test_completed_cpu_work_and_shared_sram_weight_bytes_are_accounted_once(self):
        jobs=[Work("a","npu",memory=64,cacheable=32),Work("b","npu",("a",),memory=64,cacheable=32)]
        r=replay(jobs,{"npu":1},8,0,sram_bytes=32,tile_bytes=16)
        self.assertEqual((r["cycles"],r["ddr_bytes"]),(12,96))
