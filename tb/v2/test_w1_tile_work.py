import json
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from w1_tile_report import matrix_work


class TileWorkTests(unittest.TestCase):
    def test_model_bound_instructions_match_independently_executed_mac_work(self):
        with ZipFile(ROOT/"evidence/v2/prefill-tile/raw.zip") as z:
            first=json.loads(z.read("fixture/golden.json"))["arms"]["tile4"][0]
        with ZipFile(ROOT/"evidence/v2/w1-runtime/raw.zip") as z:
            code=z.read("fixture/programs/"+first["program_sha256"]+".bin")
        self.assertEqual(matrix_work(code),(first["int8_macs"],first["mxu_advances"]))
        bad=bytearray(code);bad[7*32+1]=1
        with self.assertRaisesRegex(ValueError,"Register-dependent"):matrix_work(bad)
