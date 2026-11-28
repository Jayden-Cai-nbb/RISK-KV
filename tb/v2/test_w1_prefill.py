"""Check conservation and overlapping stall domains in the W1 prefill observer."""
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from w1_prefill import differences, summarize, verify
from w1_rtl import NPU_FIELDS


class PrefillTests(unittest.TestCase):
    def test_published_queue_depths_reproduce_the_complete_w1_and_route(self):
        self.assertEqual(verify(ROOT/"evidence/v2/w1-prefill"),
                         dict(status="passed",complete_workflows=2,commands=144,seed=7440))

    def test_operand_bubbles_partition_mxu_demand_and_reads_partition_ddr(self):
        counts=dict.fromkeys(NPU_FIELDS,0)
        counts.update(run_cycles=10,mxu_demand=8,mxu_advances=5,mxu_chunk_wait=2,mxu_scale_wait=1,
                      issue_b_wait=4,bq_full_wait=3,bq_asymmetric_wait=2,tmem_mxu_deny=2,
                      native_stall_cycles=3,native_stall_channel_cycles=4,matrix_read_beats=4,
                      scale_read_beats=1,other_read_beats=1)
        row=dict(tag=2,op="prefill",count=4,accepted=10,available=22,native_read_beats=6)
        def count():
            return summarize([("W1_NPU",[2,*counts.values()])],{"npu_profiles":{"2":counts}},
                             [dict(row)],"TMEMSTAT sid=0 cyc=10 lose=2,0,0,0")["prefill"]
        got=count()
        self.assertEqual((got["matrix_read_bytes"],got["parameter_read_bytes"],got["native_read_bytes"]),(256,320,384))
        self.assertEqual((got["mxu_advances"],got["mxu_operand_wait_cycles"],got["other_npu_cycles"]),(5,3,2))
        counts["matrix_read_beats"]+=1
        with self.assertRaisesRegex(ValueError,"conserve retired"):
            count()
        counts["matrix_read_beats"]-=1
        counts["mxu_chunk_wait"]+=1
        with self.assertRaisesRegex(ValueError,"compute/wait partition"):
            count()

    def test_command_overlap_is_not_added_to_jct(self):
        def arm(prefill,decode,handoff):
            stages={k:{"cycles":v} for k,v in (("prefill",prefill),("decode",decode),("restore",1),("open",1),("scrub",1))}
            return dict(stages=stages,firmware_and_handoff_cycles=handoff,
                        jct={"device_cycles":prefill+decode+handoff+3})
        pair=differences(arm(90,10,5),arm(85,13,8))
        self.assertEqual((pair["prefill_saved_cycles"],pair["other_command_saved_cycles"],
                          pair["handoff_saved_cycles"],pair["jct_saved_cycles"]),(5,-3,-3,-1))
