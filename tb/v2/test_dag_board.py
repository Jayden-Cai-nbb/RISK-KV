import json
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import zlib

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from board_matrix import plan
from dag_board_accept import run
from dag_board_kit import ABI,ENTRY,patches,reference
from dag_board_evidence import verify as verify_preflight
from dag_board_evidence import verify_elaboration
from dag_board_readback import RecordedStation


class DagBoardTests(unittest.TestCase):
    def test_replayed_ddr_uses_recorded_physical_addresses_and_output_lane(self):
        command=dict(tag=2,slots=[1],op=9,binding=0,owners=[dict(input_ids=[31])],accepted=10,available=18,consumed=20)
        data=b"".join(i.to_bytes(4,"little") for i in range(28));digest=hashlib.sha256(data).hexdigest()
        tr=SimpleNamespace(commands=[command],numerics=[dict(tag=2,slot=1,slot_sha256=digest,token=31)],
                           start=[5,0],finish=[1,25,8,12,3,2,30])
        payload="0 1 20 24 28 100 4000\n"
        for s in range(4):
            payload+="4 1 31\n"+"".join(f"{0x1000*(l+1)+0x100*s:x} 4\n" for l in range(28))
        with TemporaryDirectory() as name:
            path=Path(name);(path/(digest+".z")).write_bytes(zlib.compress(data))
            io=RecordedStation(tr,{2:[0x41f80000]},path,payload.encode(),True,2)
            self.assertEqual(io.memory_read(0x1c100,4),data[-4:])
            self.assertEqual(io.memory_read(0x28,4),bytes.fromhex("0000f841"))
            with self.assertRaisesRegex(ValueError,"span"):io.memory_read(0x1c200,4)
            with self.assertRaisesRegex(ValueError,"output word"):io.memory_read(0x2c,4)

    def test_offsite_payload_and_recovered_physical_owners_are_bound_together(self):
        r=verify_preflight(ROOT/"evidence/v2/dag-board")
        self.assertEqual((r["contexts"],r["programs"],r["vendor_ports"]),(4,35,484))
        self.assertEqual((r["rearmed_epoch"],r["rearmed_generation"],r["retry_token"]),(2,2,1372))
        top=verify_elaboration(ROOT/"evidence/v2/dag-board")
        self.assertEqual((len(top["hierarchy"]),top["critical_warnings"],top["errors"]),(8,0,0))

    def test_malformed_relocation_cannot_overwrite_an_earlier_range(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"patch.bin"
            path.write_bytes(ENTRY.pack(7,2)+b"xy"+ENTRY.pack(8,1)+b"z")
            with self.assertRaisesRegex(ValueError,"overlapping"):list(patches(path,4096))
            path.write_bytes(ENTRY.pack(4095,2)+b"xy")
            with self.assertRaisesRegex(ValueError,"Malformed"):list(patches(path,8192))

    def test_physical_driver_stages_every_real_tool_and_checks_both_workflows(self):
        _,oracle,_,_,gold,_,geo=reference()
        start,finish=100,2000000
        sink_times={"10":1400000,"11":1600000,"15":1900000}
        class Mailbox:
            def __init__(self):
                self.mem={};self.event=None;self.events={};self.view=self.index=self.stat=0;self.broken=False
            def mailbox_write(self,w,words):
                for k,v in enumerate(words,w):
                    self.mem[k]=v
                    if k==16:self.event=v;self.events[v]=[]
                    if k==18:self.events[self.event].append(v)
                    if k==24:self.view=v
                    if k==25:self.index=v
                    if k==43:self.stat=v
            def release_cpu(self):self.released=True
            def mailbox_read(self,w,n):
                if (w,n)==(0,3):return [ABI,0,1]
                if (w,n)==(31,4):return [start,0,finish,0]
                if (w,n)==(36,2):return [start+oracle["events"][self.view]["cycles"],0]
                if (w,n)==(29,2):return [sink_times[str(self.view)],0]
                if (w,n)==(44,16):
                    counters=[2**32+3,19,18 if self.broken else 19,finish-200000,finish-start-5,finish-199990,finish-start,231]
                    return [h for c in counters for h in (c&0xffffffff,c>>32)]
                assert n==1
                if w==28:return [gold["sinks"][str(self.view)][self.index]]
                if w==43:return [[0,sum(len(p)-1 for p in gold["model_inputs"].values()),14,3,0][self.stat]]
                return [{3:3|(1<<13),20:self.mem[20],26:(1<<10)|(1<<11)|(1<<15),27:1,35:0x600d0002,63:0}[w]]
        with TemporaryDirectory() as tmp:
            root=Path(tmp);(root/"layout.json").write_text(json.dumps({"slots":[]}))
            io=Mailbox();r=run(io,root,1,"perf",float("inf"),0)
            self.assertEqual(io.events,{e["event"]:e["tokens"] for e in oracle["events"]})
            self.assertEqual([io.mem[i] for i in range(4,11)],geo)
            self.assertEqual(r["first_tool_to_last_sink"],1900000-start-124765)
            self.assertEqual(r["sink_tokens"],gold["sinks"])
            self.assertEqual(r["read_bytes"],64*(2**32+3))
            self.assertEqual([(c["case"],c["rows"]) for c in plan({},root,"dag")],
                [("numeric",1),("numeric",4),("retry",4),("perf",1),("perf",4)])
            io.broken=True
            with self.assertRaisesRegex(ValueError,"PMU"):run(io,root,1,"perf",float("inf"),0)
