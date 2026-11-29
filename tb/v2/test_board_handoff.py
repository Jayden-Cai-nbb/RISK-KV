"""Host-side failures at the production W1 board mailbox and image boundary."""
import hashlib
import json
import struct
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/v2"))
from board_accept import bridge_traffic,check_point,checkpoints,run,clock_estimate,compare,select_schedule
from board_kit import reference,work_signature
from board_preflight_report import verify
from board_readback import verify_archived
from board_service_report import verify as verify_service
from board_wide_report import verify as verify_wide,verify_bridge
from board_wide_kit import expanded_spec
from board_matrix import plan,sequence
from board_sources import stage_platform
from common import read,save,sha
sys.path.append(str(ROOT/"tools/m1"))
from board_binding import load_profile,managed_predecessor,station_arguments


class BoardHandoffTests(unittest.TestCase):
    def test_station_transfer_set_contains_the_three_qualified_archives(self):
        evidence=ROOT/"evidence/v2"
        case=json.loads((evidence/"vu440-preflight/transfer-set.json").read_bytes())
        originals=[json.loads((evidence/name/"delivery.json").read_bytes()) for name in ("vu440-preflight","vu440-wide","dag-board")]
        self.assertEqual(case["archives"],[{k:r[k] for k in ("archive","bytes","sha256","source_commit")} for r in originals])
        self.assertEqual(case["archive_bytes"],sum(r["bytes"] for r in originals))
        sums="".join(r["sha256"]+"  "+r["archive"]+"\n" for r in originals).encode()
        self.assertEqual(hashlib.sha256(sums).hexdigest(),case["sha256sums_sha256"])
        self.assertEqual(hashlib.sha256((ROOT/"platform/v2/station-transfer.md.in").read_bytes()).hexdigest(),case["guide_sha256"])

    def test_same_board_rom_consumes_eight_real_tokens_in_both_modes(self):
        result=verify_wide(ROOT/"evidence/v2/vu440-wide")
        a,b=result["runs"].values()
        self.assertEqual((a["commands"],b["commands"]),(3,2))
        self.assertEqual(a["retired_writes"],b["retired_writes"])
        self.assertLess(b["device_cycles"],a["device_cycles"])

    def test_real_bridge_accounts_for_the_readback_before_each_write_retirement(self):
        evidence=verify_bridge(ROOT/"evidence/v2/vu440-wide")
        self.assertEqual((evidence["scrub_writes"],evidence["reopened_generation"]),(473088,2))
        self.assertEqual(evidence["axi_read_beats"],evidence["native_reads"]+evidence["verified_writes"])
        start=dict(epoch=1,snapshot_sequence=4,native_verified_writes=13)
        end=dict(epoch=1,snapshot_sequence=7,native_verified_writes=16,atomic_snapshot=True,platform_error=False)
        pmu=dict(write_beats=3,retired_writes=3,read_beats=2)
        r=bridge_traffic(start,end,pmu)
        self.assertEqual((r["verification_read_bytes"],r["derived_device_axi_read_beat_bytes"]),(192,320))
        for change in ({"epoch":2},{"native_verified_writes":15},{"platform_error":True}):
            with self.assertRaisesRegex(ValueError,"retirement"):bridge_traffic(start,end|change,pmu)

    def test_wide_matrix_holds_policy_and_pairs_only_equal_logical_work(self):
        _,_,spec,_=reference()
        with self.assertRaisesRegex(ValueError,"tile"):select_schedule(spec,8)
        original=spec["schedules"]["normal"];a,b=original[1:3]
        merged=[original[0],a|{"count":a["count"]+b["count"]},*original[3:]]
        self.assertEqual(work_signature(original),work_signature(merged))
        self.assertNotEqual(work_signature(original),work_signature([*merged[:-1],merged[-1]|{"gen":100}]))
        with TemporaryDirectory() as tmp:
            root=Path(tmp);left=root/"a";right=root/"b";left.mkdir();right.mkdir()
            rows=plan({},root,"prefill")
            self.assertEqual([(r["case"],r["tile_rows"]) for r in rows],[("numeric",4),("numeric",8),("cancel",8),("perf",4),("perf",8)])
            self.assertTrue(all(r["policy"]=="auto" for r in rows))
            stage_platform(root/"base.v");stage_platform(root/"wide.v",8)
            self.assertNotIn(".MAX_ROWS(8)",(root/"base.v").read_text(encoding="utf8"))
            self.assertEqual((root/"wide.v").read_text(encoding="utf8").count(".MAX_ROWS(8)"),1)
            same=dict(status="passed",case="perf",policy="auto",work_sha256=work_signature(original),tokens=spec["tokens"],
                      messages=[24,24],read_bytes=64,write_beat_bytes=64,target_serial="rack",core_hz=50000000,
                      clock_measurement=dict(lower_hz=49900000,upper_hz=50100000,estimate_hz=50000000),
                      **{k:"paired" for k in ("bit_sha256","ltx_sha256","firmware_sha256","kit_sha256","experiment_id")})
            save(left/"summary.json",same|dict(tile_rows=4,commands=72,incarnation="first",pmu=dict(device_cycles=110)))
            candidate=same|dict(tile_rows=8,commands=42,incarnation="second",pmu=dict(device_cycles=100))
            save(right/"summary.json",candidate);pair=compare(left,right)
            self.assertEqual(pair["saved_cycles"],10)
            self.assertTrue(pair["clock_intervals_overlap"])
            self.assertLess(pair["saved_seconds_bounds"][0],pair["saved_seconds"])
            self.assertLess(pair["saved_seconds"],pair["saved_seconds_bounds"][1])
            for change in ({"policy":"flat"},{"work_sha256":"b"*64},{"commands":72},{"incarnation":"first"},{"firmware_sha256":"other"}):
                save(right/"summary.json",candidate|change)
                with self.assertRaises(ValueError):compare(left,right)

    def test_complete_board_firmware_and_cancelled_w1_retire_every_native_write(self):
        r=verify_service(ROOT/"evidence/v2/vu440-preflight")
        self.assertEqual((r["workflow"]["commands"],r["cancel"]["commands"]),(72,76))
        self.assertEqual(r["workflow"]["native_write_beat_bytes"],64*r["workflow"]["retired_writes"])
        self.assertEqual(r["cancel"]["native_write_beat_bytes"],64*r["cancel"]["retired_writes"])

    def test_offsite_sequence_uses_the_completed_previous_journal_for_each_cold_start(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);out=root/"matrix";out.mkdir()
            base=dict(state_path=str(root/"initial.json"),cold_start_receipt=str(root/"first-cold.json"),ltx="paired.ltx")
            save(base["state_path"],dict(state="new"))
            args=SimpleNamespace(qualification=root/"qualification.json",kit=root,clock_window=2,timeout=500)
            info=dict(incarnations=[]);calls=[]
            def fake(work,stage,program,*fields):
                cfg=read(work/"station.json");f=list(map(str,fields));calls.append((work.name,stage))
                if stage=="cold":
                    journal=Path(f[f.index("--previous-state")+1])
                    self.assertEqual(f[f.index("--previous-state-sha256")+1],sha(journal))
                    self.assertEqual(read(journal)["state"],"retired")
                    save(cfg["state_path"],dict(state="new"));return
                self.assertEqual(read(cfg["state_path"])["state"],"new")
                save(cfg["state_path"],dict(state="retired",case=work.name))
                case,policy=work.name.split("-");dst=work/"result";dst.mkdir()
                keys=("bit_sha256","ltx_sha256","firmware_sha256","kit_sha256","experiment_id","target_serial","core_hz","tokens","commands","messages")
                d={k:"fixture" for k in keys};d.update(status="passed",case=case,policy=policy,incarnation=work.name,
                    read_bytes=64,write_beat_bytes=64,pmu=dict(device_cycles=100 if policy=="flat" else 95))
                save(dst/"summary.json",d)
            sequence(args,out,base,info,fake)
            self.assertEqual([step for _,step in calls],["accept","cold","accept","cold","accept","cold","accept"])
            self.assertEqual((info["status"],info["pair"]["saved_cycles"]),("passed",5))

    def test_real_station_binding_survives_per_case_profile_relocation(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);file=folder/"station.json";cfg=read(ROOT/"configs/v2/vu440-station.json")
            cfg.update(target_serial="lab-B_007",jtag_hz=5000000,ltx="probes/design.ltx",state_path="first/journal.json",
                       cold_start_receipt="first/cold.json",owner_lock_path="lock/vu440.lock")
            save(file,cfg);bound=load_profile(file)
            self.assertEqual(station_arguments(bound),["lab-B_007","5000000","15000000"])
            self.assertEqual(Path(bound["ltx"]),folder/"probes/design.ltx")
            rows=plan(bound,folder/"results")
            self.assertEqual([(r["case"],r["policy"]) for r in rows],[("numeric","auto"),("cancel","auto"),("perf","flat"),("perf","auto")])
            self.assertEqual(len({r["profile"]["state_path"] for r in rows}),4)
            self.assertEqual({r["profile"]["owner_lock_path"] for r in rows},{bound["owner_lock_path"]})
            old=dict(status="QUARANTINED",identity=dict(profile="m1_experimental_board",target_serial=bound["target_serial"],ltx_sha256="old"))
            managed_predecessor(old,bound,"old")
            with self.assertRaises(ValueError):managed_predecessor(old,bound,"different")
            with self.assertRaises(ValueError):managed_predecessor(old,bound|{"target_serial":"007"},"old")

    def test_site_entry_rejections_precede_the_mock_configuration(self):
        r=read(ROOT/"evidence/v2/vu440-preflight/site-binding.json")
        self.assertEqual(r["qualification"]["script_sha256"],sha(ROOT/"platform/m1/prodigy/board_qualify.tcl"))
        self.assertEqual(r["rpc"]["source_sha256"],sha(ROOT/"platform/m1/prodigy/board_session.tcl"))
        self.assertEqual(r["target_helper_sha256"],sha(ROOT/"platform/m1/prodigy/vio_access.tcl"))
        cases={c["name"]:c["programmed_mock"] for c in r["qualification"]["cases"]}
        self.assertTrue(cases["fresh-bound"] and cases["replace-bound-board"])
        for key in ("fresh-wrong-suffix","fresh-ambiguous","fresh-configured","fresh-unknown-done","fresh-live-vio","fresh-changed-after-probe"):
            self.assertFalse(cases[key])

    def test_board_clock_measurement_retains_host_sampling_bounds(self):
        a=dict(device_cycles=10,host_begin_ns=0,host_end_ns=2000,epoch=1,snapshot_sequence=7)
        b=dict(device_cycles=100000010,host_begin_ns=2000000000,host_end_ns=2000002000,epoch=1,snapshot_sequence=8)
        r=clock_estimate(a,b)
        self.assertEqual(r["estimate_hz"],50000000)
        self.assertLess(r["lower_hz"],r["estimate_hz"])
        self.assertLess(r["estimate_hz"],r["upper_hz"])
        with self.assertRaisesRegex(ValueError,"reset"):clock_estimate(a,b|{"epoch":2})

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
                self.writes=[];self.released=False;self.retired=42;self.commands=72
            def mailbox_write(self,w,values):self.writes.append((w,tuple(values)))
            def release_cpu(self):self.released=True
            def memory_read(self,at,n):
                assert at in spec["geometry"]["message_words"] and n==4
                return struct.pack("<f",24)
            def mailbox_read(self,w,n):
                if w==1:return list(next(values for word,values in reversed(self.writes) if word==1))
                data={2:[1],18:[4099,0],50:[0x600d0001],23:[6,*spec["tokens"]],
                      30:[7,1,9,1,11,1,13,1,10,2,42,0,self.retired,0],48:[0,0],52:[self.commands]}
                assert len(data[w])==n
                return data[w]
        io=Transport()
        got=run(io,spec,1,"perf",float("inf"),0)
        self.assertTrue(io.released)
        self.assertIn((1,(9,)),io.writes)
        self.assertEqual(got["pmu"]["device_cycles"],(1<<32)+7)
        self.assertEqual(got["read_bytes"],((2<<32)+10)*64)
        with ZipFile(ROOT/"evidence/v2/vu440-wide/raw.zip") as z:
            wide=expanded_spec(json.loads(z.read("wide-plan.json")))
        io.commands=42
        alternate=run(io,wide,1,"perf",float("inf"),0,tile_rows=8)
        self.assertIn((1,(25,)),io.writes)
        self.assertEqual((alternate["commands"],alternate["work_sha256"]),(42,got["work_sha256"]))
        io.retired-=1
        with self.assertRaisesRegex(ValueError,"Incomplete board PMU"):run(io,spec,1,"perf",float("inf"),0)
