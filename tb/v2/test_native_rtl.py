"""Test the numeric gate and copy descriptor construction independently of simulator timing."""
from array import array
import csv
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from kv_copy_rtl import DIM, HEAD_BYTES, TOKENS, descriptor_rows
from n0_rtl import native_image, verify_event, verify_feedback


class NativeRTLTests(unittest.TestCase):
    def test_frozen_native_evidence_matches_golden_and_paired_work(self):
        directory=ROOT/"evidence/v2/native-rtl"
        report=json.loads((directory/"summary.json").read_text(encoding="utf-8"))
        for name,digest in report["outputs"].items():
            self.assertEqual(hashlib.sha256((directory/name).read_bytes()).hexdigest(),digest)
        with ZipFile(directory/"raw.zip") as archive:
            self.assertIsNone(archive.testzip())
            plan=json.loads(archive.read("n0/fixture/plan.json"))
        with ZipFile(ROOT/"evidence/v2/first-round/n0-golden.zip") as golden:
            expected=json.loads(golden.read("events.json"))
        with (directory/"n0-cycles.csv").open(encoding="utf-8",newline="") as f:
            rows=list(csv.DictReader(f))
        for stall in ("0","10"):
            pair=plan["initial_kv_sha256"].copy()
            for row,event in zip((r for r in rows if r["stall_percent"]==stall),expected,strict=True):
                pair[event["slot"]]=event["kv_sha256"]
                self.assertEqual(row["program_sha256"],event["programs"][0]["program_sha256"])
                self.assertEqual(row["kv_sha256"].split(),pair)
                self.assertEqual(row["logits_sha256"],next((t["raw_sha256"] for t in event["host_transfers"]),""))
        with (directory/"copy-cycles.csv").open(encoding="utf-8",newline="") as f:
            index={(r["frontend"],r["seed"],r["case"]):r for r in csv.DictReader(f)}
        for feeder in ("ideal","PicoRV32"):
            for seed in report["copy"]["seeds"]:
                for tokens in (49,14):
                    flat=index[feeder,str(seed),f"match-{tokens}-flat"]
                    strided=index[feeder,str(seed),f"match-{tokens}-strided"]
                    for key in ("image_sha256","native_read_beats","native_write_beats","strobed_bytes"):
                        self.assertEqual(flat[key],strided[key])

    def test_loader_image_only_patches_reserved_words(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)
            original=folder/"initial.bin"
            data=bytes(range(128))+bytes(128)
            original.write_bytes(data)
            meta=dict(bytes=len(data),byte_order="little",sha256=hashlib.sha256(data).hexdigest())
            code=bytes(range(32))
            target=folder/"native.bin"
            native_image(original,target,meta,128,256,{"p":(128,code)})
            wanted=data[:128]+code+bytes(96)
            self.assertEqual(target.read_bytes(),b"".join(wanted[i:i+4][::-1] for i in range(0,256,4)))
            self.assertEqual(original.read_bytes(),data)
            with self.assertRaisesRegex(ValueError,"overwrite"):
                native_image(original,folder/"overlap",meta,0,128,{"p":(0,code)})

    def test_checkpoint_rejects_wrong_slot_or_false_cache_hit(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)
            k0,k1=bytes(range(8)),bytes([165])*8
            for slot,raw in enumerate((k0,k1)):
                (folder/f"kv-0-{slot}.bin").write_bytes(raw)
            logits=array("f",[1.0,7.0,2.0])
            if sys.byteorder!="little":
                logits.byteswap()
            raw=logits.tobytes()
            (folder/"logits-0.bin").write_bytes(raw)
            digest=lambda value:hashlib.sha256(value).hexdigest()
            step=dict(tag=1,slot=0,phase="decode",position=2,addr=128,insns=5,program_sha256="program",
                      kv_sha256=[digest(k0),digest(k1)],logits_sha256=digest(raw),output_id=1)
            plan=dict(steps=[step],slot_bytes=8,vocab=3)
            fields=[0,5,6,14,45,1,7,4,11,1]
            self.assertEqual(verify_event(folder,plan,0,fields)["output_id"],1)
            with self.assertRaisesRegex(ValueError,"loader/cache"):
                verify_event(folder,plan,0,[0,5,0,14,45,0,7,4,11,1])
            step["output_id"]=0
            with self.assertRaisesRegex(ValueError,"greedy token"):
                verify_event(folder,plan,0,fields)
            step["output_id"]=1
            (folder/"kv-0-1.bin").write_bytes(k0)
            with self.assertRaisesRegex(ValueError,"slot 1"):
                verify_event(folder,plan,0,fields)

    def test_strided_and_flat_cover_identical_valid_bytes(self):
        def marks(mode,valid):
            marked=bytearray(HEAD_BYTES)
            for vertical,base,size in descriptor_rows(mode,0,valid,256):
                for row in range(DIM if vertical else 1):
                    at=base+row*TOKENS
                    self.assertFalse(any(marked[at:at+size]))
                    marked[at:at+size]=b"\x01"*size
            return marked
        for valid in (1,3,14,49,64,127,128,129,255,256):
            flat,compact=marks("flat",valid),marks("strided",valid)
            self.assertEqual(flat,compact)
            self.assertEqual(sum(compact),valid*(2*DIM+8))

    def test_decode_follows_the_observed_output_of_its_own_slot(self):
        steps=[dict(tag=1,slot=0,phase="prefill",position=0,input_ids=[2]),
               dict(tag=2,slot=1,phase="prefill",position=0,input_ids=[3]),
               dict(tag=3,slot=0,phase="decode",position=1,input_ids=[9])]
        got=[dict(slot=0,output_id=9),dict(slot=1,output_id=7),dict(slot=0,output_id=4)]
        self.assertEqual(verify_feedback(steps,got),[dict(tag=3,slot=0,input_id=9)])
        steps[-1]["input_ids"]=[7]
        with self.assertRaisesRegex(ValueError,"preceding RTL output"):
            verify_feedback(steps,got)


if __name__=="__main__":
    unittest.main()
