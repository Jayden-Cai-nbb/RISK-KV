import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from page_reader_report import verify
from page_granularity import verify as verify_granularity
from page_area import verify as verify_area
from paged_native_report import verify_stores
from paged_npu_report import verify as verify_npu


class PageReaderTests(unittest.TestCase):
    def test_native_paged_batch_preserves_both_rounds_and_measures_physical_transactions(self):
        r=verify_npu(ROOT/"evidence/v2/paged-native")
        self.assertEqual(r["issued_int8_macs"],5002756096)
        self.assertEqual(r["physical_capacity_saved_bytes"],6623232)
        self.assertEqual(r["runs"]["fast"]["physical"]["kv_strobed_bytes"],473088)

    def test_physical_writes_preserve_every_published_byte_of_the_real_native_trace(self):
        result=verify_stores(ROOT/"evidence/v2/paged-native")
        self.assertEqual(result["counts"]["append"]*32,result["counts"]["strobed"])
        self.assertEqual(result["late_write_hold_cycles"],127)
        self.assertLess(result["cases"]["shared"]["bytes"],result["cases"]["private"]["bytes"])

    def test_alignment_has_a_matched_route_and_cycle_comparison(self):
        r=verify_area(ROOT/"evidence/v2/paged-reader")
        self.assertEqual(r["alignment_luts_saved"],17981)
        self.assertEqual(r["alignment_setup_gain_ns"],1.968)

    def test_vt_granularity_uses_the_same_valid_length_linear_baseline(self):
        r=verify_granularity(ROOT/"evidence/v2/paged-reader")
        self.assertEqual(r["256"]["physical_read_bytes"],r["16"]["contiguous_valid_bytes"])
        self.assertEqual(r["mixed_estimate"]["allocated_bytes"],43495424)

    def test_real_sectors_match_both_page_tables_and_extent_encodings(self):
        jobs=verify(ROOT/"evidence/v2/paged-reader")
        self.assertEqual(jobs["native-linear-uncached"]["bytes"],2176*64)
        self.assertEqual(jobs["round-robin-mapped-shared-cache8"]["cache_hits"],686)
