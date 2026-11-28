"""Independent checks for deployment identity, generation repair and partial native KV observations."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from w1_rtl import device_commands, extent_bytes, physical_plan, qualify_free_slots


class WorkflowRuntimeTests(unittest.TestCase):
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
