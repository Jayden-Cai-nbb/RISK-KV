"""Host-side failures at the production W1 board mailbox and image boundary."""
import hashlib
import struct
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from board_accept import check_point, checkpoints, run
from board_kit import reference
from board_preflight_report import verify
from board_readback import verify_archived


class BoardHandoffTests(unittest.TestCase):
    def test_station_checker_matches_twenty_real_device_snapshots(self):
        result=verify_archived(ROOT/"evidence/v2/vu440-preflight/readback.json")
        self.assertEqual((result["checkpoints"],result["readback_bytes"]),(20,1218398208))

    def test_archived_board_interfaces_and_real_recovery(self):
        got=verify(ROOT/"evidence/v2/vu440-preflight")
        self.assertEqual((got["vendor_ip_interfaces"],got["port_count"],got["package_pins"]),(9,484,119))
        self.assertEqual((got["reset_outstanding_writes"],got["reopened_generation"]),(1,2))

    def test_archived_rom_contains_the_actual_deployment_table(self):
        rom,_,spec,_=reference()
        words=[int(w,16) for w in rom.splitlines()]
        self.assertEqual(words[0x8000//4:0x8000//4+4],[72,151643,151645,151936])
        self.assertEqual(len(checkpoints(spec,False)),9)
        self.assertEqual(len(spec["schedules"]["cancel"]),76)
        self.assertEqual([r["tag"] for r in checkpoints(spec,True).values() if r.get("cancelled_restore")],[31])

    def test_rejects_changed_peer_at_scrub_checkpoint(self):
        parts=[b"\0"*8,b"abcdefgh"]
        class Reader:
            def memory_read(self,at,n):return parts[at//8][:n]
        spec=dict(geometry=dict(slots=[[[0,8]],[[8,8]]]))
        row=dict(tag=3,slot=0,gen=4,status=0,op="scrub",slot_sha256=[hashlib.sha256(b).hexdigest() for b in parts])
        self.assertEqual(check_point(Reader(),spec,row,67,0)["tag"],3)
        parts[1]=b"12345678"
        with self.assertRaisesRegex(ValueError,"KV changed"):check_point(Reader(),spec,row,67,0)

    def test_performance_driver_reads_64_bit_counters_and_validates_retirement(self):
        _,_,spec,_=reference()
        class Transport:
            def __init__(self):
                self.writes=[];self.released=False;self.retired=42
            def mailbox_write(self,w,values):self.writes.append((w,tuple(values)))
            def release_cpu(self):self.released=True
            def memory_read(self,at,n):
                assert at in spec["geometry"]["message_words"] and n==4
                return struct.pack("<f",24)
            def mailbox_read(self,w,n):
                data={2:[1],18:[4099,0],50:[0x600d0001],23:[6,*spec["tokens"]],
                      30:[7,1,9,1,11,1,13,1,10,2,42,0,self.retired,0],48:[0,0],52:[72]}
                assert len(data[w])==n
                return data[w]
        io=Transport()
        got=run(io,spec,1,"perf",float("inf"),0)
        self.assertTrue(io.released)
        self.assertIn((1,(9,)),io.writes)
        self.assertEqual(got["pmu"]["device_cycles"],(1<<32)+7)
        self.assertEqual(got["read_bytes"],((2<<32)+10)*64)
        io.retired-=1
        with self.assertRaisesRegex(ValueError,"Incomplete board PMU"):run(io,spec,1,"perf",float("inf"),0)
