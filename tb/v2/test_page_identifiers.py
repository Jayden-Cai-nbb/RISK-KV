"""Additional software page contract checks in the numerical environment."""
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
try:
    import numpy as np
except ModuleNotFoundError as exc:
    if exc.name!="numpy":raise
    np=None
else:
    from paged_kv import KVPages


@unittest.skipIf(np is None,"Requires the pinned numerical environment")
class PageIdentityTests(unittest.TestCase):
    def test_negative_slots_never_alias_the_last_context(self):
        n=512*264;pages=KVPages([[(0,n)],[(n,n)]],16,heads=1)
        for slot in (-1,2,True):
            with self.assertRaisesRegex(ValueError,"invalid context"):pages.open(slot)
        self.assertEqual((pages.generation,pages.live),([0,0],set()))

    def test_foreign_page_and_duplicate_late_write_have_no_authority(self):
        n=512*264;pages=KVPages([[(0,n)],[(n,n)]],16,heads=1)
        pages.open(0);pages.open(1);key=pages.begin(0,1,1)
        region=pages.region(0,1)
        with self.assertRaisesRegex(ValueError,"pinned slot"):pages.issue(key,region,np.array([n]),np.array([11]))
        ticket=pages.issue(key,region,np.array([0]),np.array([11]));pages.cancel(key)
        with self.assertRaisesRegex(ValueError,"outstanding"):pages.retire(key)
        pages.complete(ticket);pages.retire(key);self.assertEqual(pages.open(0),2)
        with self.assertRaisesRegex(ValueError,"stale physical"):pages.complete(ticket)
