import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from page_reader_report import verify
from page_granularity import verify as verify_granularity


class PageReaderTests(unittest.TestCase):
    def test_vt_granularity_uses_the_same_valid_length_linear_baseline(self):
        r=verify_granularity(ROOT/"evidence/v2/paged-reader")
        self.assertEqual(r["256"]["physical_read_bytes"],r["16"]["contiguous_valid_bytes"])
        self.assertEqual(r["mixed_estimate"]["allocated_bytes"],43495424)

    def test_real_sectors_match_both_page_tables_and_extent_encodings(self):
        jobs=verify(ROOT/"evidence/v2/paged-reader")
        self.assertEqual(jobs["native-linear-uncached"]["bytes"],2176*64)
        self.assertEqual(jobs["round-robin-mapped-shared-cache8"]["cache_hits"],686)
