"""Check W1 deployment, archived device measurements and safe generation changes."""
from array import array
import csv
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from w1_rtl import device_commands, extent_bytes, physical_plan, qualify_free_slots


class WorkflowRuntimeTests(unittest.TestCase):
    def test_archived_w1_device_jct_and_six_native_outputs(self):
        directory = ROOT / "evidence/v2/w1-runtime"
        report = json.loads((directory / "summary.json").read_bytes())
        baseline = json.loads((ROOT / "evidence/v2/first-round/measurements.json").read_bytes())
        cold = {call["id"]: call for call in baseline["prefix_trial"]["cold"]}
        for name, digest in report["artifacts"].items():
            self.assertEqual(hashlib.sha256((directory / name).read_bytes()).hexdigest(), digest)
        with (directory / "commands.csv").open(encoding="utf-8", newline="") as src:
            commands = list(csv.DictReader(src))
        cases = report["measurements"]
        self.assertEqual(set(cases), {"cold", "restore", "cancel"})
        with ZipFile(directory / "raw.zip") as bundle:
            self.assertIsNone(bundle.testzip())
            for name, run in cases.items():
                with self.subTest(run=name):
                    rows = [row for row in commands if row["run"] == name]
                    self.assertEqual([int(row["tag"]) for row in rows], list(range(1, run["commands"]+1)))
                    events = [line.split() for line in bundle.read(f"runs/{name}/events.log").decode().splitlines()]
                    start, = [int(e[1]) for e in events if e[0] == "W1_START"]
                    pmu, = [list(map(int, e[1:])) for e in events if e[0] == "W1_PMU"]
                    first, final = int(rows[0]["accepted"]), int(rows[-1]["available"])
                    self.assertEqual(events[-1][0], "W1_FINISH")
                    self.assertEqual(pmu, [final-first, final-start, int(rows[-1]["consumed"])-first,
                                           int(events[-1][1])-start])
                    keys = ("device_cycles", "with_tool_release_cycles", "first_to_consume_cycles",
                            "start_to_firmware_finish_cycles")
                    self.assertEqual(pmu, [run["jct"][key] for key in keys])
                    self.assertEqual(sum(run["stage_cycles"].values()) + run["firmware_and_handoff_cycles"], pmu[0])
                    self.assertEqual(run["answer"], "9")
                    tokens = [int(e[2]) for e in events if e[0] == "W1_TOKEN"]
                    self.assertEqual(tokens, [24, 151645]*3)
                    self.assertEqual(run["token_ids"], tokens)
                    emitted = [row for row in rows if row["token"]]
                    self.assertEqual([int(row["token"]) for row in emitted], tokens)
                    for i, row in enumerate(emitted):
                        call = cold[run["calls"][i//2]["id"]]
                        digest = row["logits_sha256"]
                        self.assertEqual((digest, row["valid_kv_sha256"]),
                                         (call["logits_sha256"][i%2], call["valid_kv_sha256"][i%2]))
                        if name == "cold":
                            data = bundle.read(f"numeric/logits/{digest}.f32le")
                            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
                            logits = array("f")
                            logits.frombytes(data)
                            if sys.byteorder != "little":
                                logits.byteswap()
                            self.assertEqual(len(logits), 151936)
                            self.assertEqual(logits.index(max(logits)), int(row["token"]))
        saved = cases["cold"]["jct"]["device_cycles"] - cases["restore"]["jct"]["device_cycles"]
        self.assertEqual(report["paired"]["saved_cycles"], saved)

    def test_archived_cancel_must_retire_and_scrub_before_generation_two(self):
        directory = ROOT / "evidence/v2/w1-runtime"
        report = json.loads((directory / "summary.json").read_bytes())["measurements"]["cancel"]
        fault = report["cancel"]
        with ZipFile(directory / "raw.zip") as bundle:
            log = json.loads(bundle.read("runs/cancel/summary.json"))
            dirty = bundle.read("numeric/cancel-retired-k.bin")
        self.assertTrue(any(dirty))
        self.assertEqual(hashlib.sha256(dirty).hexdigest(), fault["dirty_descriptor_sha256"])
        self.assertGreater(fault["accepted_writes"], fault["retired_writes"])
        self.assertGreaterEqual(fault["release_cycle"]-fault["cancel_cycle"], fault["hold_cycles"])
        start = fault["tag"]-1
        cancelled, denied, scrub, reopened, retried = log["commands"][start:start+5]
        self.assertLess(fault["release_cycle"], cancelled["available"])
        self.assertLess(cancelled["consumed"], denied["accepted"])
        self.assertEqual([row["op"] for row in (cancelled, denied, scrub, reopened, retried)],
                         ["restore", "open", "scrub", "open", "restore"])
        self.assertEqual([(row["status"], row["state_after"], row["gen"]) for row in log["commands"][start:start+5]],
                         [(3, 2, 1), (1, 2, 2), (0, 0, 1), (0, 1, 2), (0, 1, 2)])
        self.assertEqual((cancelled["native_write_beats"]*64, len(dirty)), (6272, 6272))
        self.assertEqual((denied["native_read_beats"], denied["native_write_beats"]), (0, 0))
        self.assertEqual(scrub["native_write_beats"]*64, 30277632)
        self.assertEqual(scrub["consumed"]-fault["cancel_cycle"], fault["cancel_to_safe_cycles"])
        self.assertLess(scrub["consumed"], reopened["accepted"])
        self.assertEqual(reopened["consumed"], fault["reopened_cycle"])
        self.assertEqual((retried["op"], retried["committed_after"]), ("restore", 49))

    def test_free_slot_cannot_be_seeded_from_dirty_initial_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            image=Path(tmp)/"image"
            geo={"slots":[[[0,8],[16,8]],[[8,8],[24,8]]]}
            image.write_bytes(bytes(32))
            qualify_free_slots(image,geo)
            image.write_bytes(bytes(31)+b"\x01")
            with self.assertRaisesRegex(ValueError,"Slot 1"):
                qualify_free_slots(image,geo)

    def test_next_generation_is_only_requested_for_open(self):
        captured=[
            dict(op="open",slot=0,gen=0),dict(op="compute",slot=0,gen=1),
            dict(op="open",slot=1,gen=0),dict(op="restore",slot=1,gen=1,peer_gen=1),
            dict(op="scrub",slot=0,gen=1),dict(op="open",slot=0,gen=1),
        ]
        self.assertEqual([x["gen"] for x in device_commands(captured)],[1,1,1,1,1,2])
        self.assertEqual(captured[0]["gen"],0)
        captured[3]["peer_gen"]=0
        with self.assertRaisesRegex(ValueError,"stale source"):
            device_commands(captured)

    def test_cancelled_restore_has_no_direct_path_to_next_generation(self):
        def cmd(op,slot,gen,call,**kw):
            return dict(op=op,slot=slot,gen=gen,position=0,count=0,call=call,**kw)
        base=[cmd("open",0,1,0),cmd("compute",0,1,0),cmd("open",1,1,1),cmd("restore",1,1,1,peer_gen=1),
              cmd("compute",1,1,1),cmd("scrub",0,1,2),cmd("open",0,2,2),cmd("restore",0,2,2,peer_gen=1)]
        rows=physical_plan(base,True)
        self.assertEqual([(r["op"],r["gen"],r["status"]) for r in rows[3:8]],
                         [("restore",1,3),("open",2,1),("scrub",1,0),("open",2,0),("restore",2,0)])
        self.assertEqual(rows[-1]["peer_gen"],2)
        self.assertEqual(rows[8]["gen"],2)
        self.assertEqual([r["tag"] for r in rows],list(range(1,len(rows)+1)))
        self.assertEqual(base[-1]["peer_gen"],1)

    def test_effective_kv_digest_and_scatter_cross_vt_tile(self):
        cap,dim=512,8
        geo=dict(capacity=cap,head_dim=dim,layers=1,kv_heads=1)
        source=bytes((n*29+3)%251 for n in range(cap*(2*dim+8)))
        for valid in (0,1,14,49,255,256,257,511,512):
            selected=[]
            offset=0
            for width,vt in ((dim,False),(4,False),(dim,True),(4,False)):
                if vt:
                    for group in range(2):
                        for lane in range(dim):
                            for j in range(256):
                                if 256*group+j<valid:
                                    selected.append(offset+group*dim*256+lane*256+j)
                else:
                    selected.extend(range(offset,offset+width*valid))
                offset+=width*cap
            target=bytearray([0xa5])*len(source)
            desired=target.copy()
            for pos in selected:
                desired[pos]=source[pos]
            self.assertEqual(extent_bytes(source,valid,geo,target),hashlib.sha256(bytes(source[i] for i in selected)).hexdigest())
            self.assertEqual(target,desired)


if __name__=="__main__":
    unittest.main()
