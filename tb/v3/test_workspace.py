"""Frequently needed checks for the workspace inspector. No private assets or builds."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/v3"))
import workspace as ws


class WorkspaceTests(unittest.TestCase):
    def test_missing_is_different_from_stale(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                ws.verify_files(folder, {"checkpoint.bin": "missing"}, False)
            f = folder / "checkpoint.bin"
            f.write_bytes(b"original")
            expected = {f.name: ws.sha(f)}
            ws.verify_files(folder, expected, True)
            f.write_bytes(b"modified")
            ws.verify_files(folder, expected, False)
            with self.assertRaisesRegex(ValueError, "Digest differs"):
                ws.verify_files(folder, expected, True)

    def test_continuous_build_needs_pager_definitions_and_matching_binary(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "obj").mkdir()
            exe = folder / "obj" / ("V" + ws.TOP)
            exe.write_bytes(b"fixture")
            hashes = ws.source_hashes(ws.sources(), folder)
            required = {"rtl/v2/rkv_native_kv_pager.sv", "rtl/v2/rkv_paged_reader.sv"}
            self.assertTrue(required.issubset(hashes))
            self.assertEqual(len(hashes), len(ws.sources()))
            record = dict(status="passed", action="build", kv_pager=False, masked_sw=False,
                          rtl_sources=hashes, executable_sha256=ws.sha(exe))
            path = folder / "summary.json"
            path.write_text(json.dumps(record))
            ws.check_native(folder, True)
            exe.write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Digest differs"):
                ws.check_native(folder, True)
            hashes.pop("rtl/v2/rkv_native_kv_pager.sv")
            path.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, "RTL or testbench changed"):
                ws.check_native(folder, False)
            record["kv_pager"] = True
            path.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, "continuous"):
                ws.check_native(folder, False)

    def test_swapping_workloads_is_rejected_before_reading_the_image(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            metadata = dict(status="passed", checkpoint_sha256="other", inputs={})
            (folder / "summary.json").write_text(json.dumps(metadata))
            ref = dict(checkpoint="original", pack={"dram_0.bin": "expected"})
            with self.assertRaisesRegex(ValueError, "Checkpoint"):
                ws.check_images(folder, ref, True, True)
            metadata["checkpoint_sha256"] = "original"
            (folder / "summary.json").write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, "Packed descriptors"):
                ws.check_images(folder, ref, True, True)


if __name__ == "__main__":
    unittest.main()
