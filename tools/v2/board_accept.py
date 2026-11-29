"""Run W1 acceptance through the V2 mailbox of a physically reviewed VU440 station."""
import argparse
import hashlib
import struct
import sys
import time
from pathlib import Path

from board_kit import ABI, verify, work_signature
from common import ROOT, read, save, sha
from w1_rtl import check, extent_bytes


def checkpoints(spec,cancel):
    return {p["tag"]:p for p in spec["schedules"]["cancel" if cancel else "normal"]
            if p.get("emit") or p["op"] in ("restore","scrub")}


def check_point(io,spec,p,word,token):
    g=spec["geometry"];slot=p["slot"];opcode={"compute":1,"restore":2,"scrub":3}[p["op"]]
    check(((word&3),(word>>2)&3,(word>>4)&1,(word>>5)&1,(word>>6)&1)==
          (opcode,p["status"],slot,int(bool(p.get("emit") and p["status"]==0)),1),"Wrong completion identity")
    slots=[b"".join(io.memory_read(a,n) for a,n in parts) for parts in g["slots"]]
    hashes=[hashlib.sha256(data).hexdigest() for data in slots]
    check(hashes==p["slot_sha256"],f"KV changed at tag {p['tag']}")
    result=dict(tag=p["tag"],op=p["op"],slot=slot,generation=p["gen"],status=p["status"],slot_sha256=hashes)
    if p.get("emit"):
        logits=io.memory_read(p["logits_addr"],151936*4)
        got=hashlib.sha256(logits).hexdigest()
        value=struct.unpack("<f",struct.pack("<I",token))[0]
        check(got==p["logits_sha256"] and value==p["output_id"] and
              extent_bytes(slots[slot],p["position"]+p["count"],g)==p["valid_kv_sha256"],"Incorrect NPU output")
        result.update(logits_sha256=got,token=int(value))
    if p["op"]=="restore" and p["status"]==0:
        target=bytearray(len(slots[slot]))
        valid=extent_bytes(slots[1-slot],p["count"],g,target)
        check(valid==p["restored_kv_sha256"] and target==slots[slot],"Restored bytes differ from live source")
    if p["op"]=="scrub" and p["status"]==0:check(not any(slots[slot]),"Old generation still has KV bytes")
    return result


def open_station(cfg,kit):
    # M1's reviewed clock/DDR shell and 64-bit transport remain the physical boundary.
    # V2 supplies the production mailbox and a different model image qualification.
    sys.path.insert(0,str(ROOT/"tools/m1"))
    from board_driver import BoardDriver
    from board_binding import station_arguments
    check(cfg.get("design")=="rkv-v2-board" and cfg["firmware_sha256"]==read(kit/"manifest.json")["files"]["firmware.hex"],"Wrong physical personality or ROM")
    station_arguments(cfg)
    io=BoardDriver(cfg)
    try:
        check(io.control.mailbox_read(0,1)==[read(kit/"manifest.json")["abi"]],"Wrong live V2 ABI")
        io.hold_cold_boot()
        image=kit/"ddr-le.bin";digest=hashlib.sha256()
        with image.open("rb") as f:
            at=0
            for chunk in iter(lambda:f.read(1<<20),b""):
                io.memory_write(at,chunk)
                returned=io.memory_read(at,len(chunk))
                check(returned==chunk,f"DDR read-back differs at byte {at}")
                digest.update(returned);at+=len(chunk)
        h=read(kit/"manifest.json")["files"]["ddr-le.bin"]
        check(digest.hexdigest()==h and at==image.stat().st_size,"Invalid full image read-back")
        io.transport.state["image"]=dict(status="VERIFIED",bytes=at,sha256=h,incarnation=io.receipt["incarnation"])
        io.transport.image_verified_in_session=True;io.transport._save()
        return io
    except BaseException:
        io.close();raise


def clock_estimate(first,last):
    ticks=last["device_cycles"]-first["device_cycles"]
    shortest=last["host_begin_ns"]-first["host_end_ns"]
    longest=last["host_end_ns"]-first["host_begin_ns"]
    check(ticks>0 and shortest>0 and longest>=shortest and first["epoch"]==last["epoch"] and
          first["snapshot_sequence"]!=last["snapshot_sequence"],"Clock sample crossed a reset or lacked distinct snapshots")
    return dict(estimate_hz=2e9*ticks/(shortest+longest),lower_hz=1e9*ticks/longest,upper_hz=1e9*ticks/shortest,
                elapsed_core_cycles=ticks,first=first,last=last)


def measure_clock(io,seconds):
    def sample():
        start=time.monotonic_ns();v=io.observe();stop=time.monotonic_ns()
        check(v["atomic_snapshot"] and v["clock_locked"] and not v["platform_error"] and v["boot_waiting"],
              "Clock reference requires a healthy, held board")
        return dict(host_begin_ns=start,host_end_ns=stop,device_cycles=v["device_cycles"],
                    snapshot_sequence=v["snapshot_sequence"],epoch=v["epoch"],
                    native_verified_writes=v["native_verified_writes"])
    first=sample();time.sleep(seconds)
    return clock_estimate(first,sample())


def bridge_traffic(before,after,pmu):
    """Account for the board bridge's single-beat readback after every write B."""
    verified=after["native_verified_writes"]-before["native_verified_writes"]
    check(after["atomic_snapshot"] and not after["platform_error"] and before["epoch"]==after["epoch"] and
          before["snapshot_sequence"]!=after["snapshot_sequence"] and verified==pmu["retired_writes"]==pmu["write_beats"],
          "Board bridge and service disagree on verified write retirement")
    return dict(bridge_verified_before=before["native_verified_writes"],bridge_verified_after=after["native_verified_writes"],
                verified_writes=verified,verification_read_bytes=64*verified,
                derived_device_axi_read_beat_bytes=64*(pmu["read_beats"]+verified),
                derived_device_axi_write_beat_bytes=64*pmu["write_beats"])


def select_schedule(spec,tile_rows):
    check(tile_rows in (4,8) and (tile_rows==4 or "wide_schedules" in spec),"Selected tile exceeds board payload")
    return spec if tile_rows==4 else spec|{"schedules":spec["wide_schedules"]}


def run(io,spec,policy,case,deadline,poll,tile_rows=4):
    spec=select_schedule(spec,tile_rows)
    rd=lambda w,n=1:io.mailbox_read(w,n)
    def wr(w,*values):io.mailbox_write(w,values)
    g=spec["geometry"];arena=spec["arena"];epoch,=rd(2)
    check(epoch==1,"Fresh qualified image required for paired W1")
    pending=checkpoints(spec,case=="cancel");seen=[]
    wr(12,arena["base"],arena["limit"],g["logits"],g["feedback"],g["first"],g["stride"])
    wr(10,*spec["tool_delays"])
    policy_word=8 | (4 if case in ("numeric","cancel") else 0) | (16 if tile_rows==8 else 0) | policy
    wr(1,policy_word)
    check(rd(1)==[policy_word],"Live board did not retain the requested restore and prefill selection")
    if case=="cancel":
        target=next(p for p in pending.values() if p.get("cancelled_restore"))
        wr(4,target["tag"],target["gen"],target["slot"],epoch,1)
    wr(2,epoch);io.release_cpu()
    while time.monotonic()<deadline:
        flags,err=rd(18,2)
        check(not (flags&64) and not err,f"Board isolation or firmware failure {err:#x}")
        if flags&512 and not flags&1024:
            tag,gen,meta=rd(20,3)
            check(tag in pending and pending[tag]["gen"]==gen,"Unexpected checkpoint or generation")
            seen.append(check_point(io,spec,pending.pop(tag),meta,rd(51)[0]))
            wr(9,tag)
        if flags&7==3 and flags&4096:break
        time.sleep(poll)
    else:raise TimeoutError("Timed out waiting for the physical W1 receipt")
    check(rd(50)==[0x600d0001] and rd(23,7)==[6,*spec["tokens"]],"Missing EOS or failed firmware result")
    if case!="perf":check(not pending,"Missing numerical checkpoint")
    raw=rd(30,14)
    keys=("device_cycles","with_tools_cycles","through_consume_cycles","firmware_cycles","read_beats","write_beats","retired_writes")
    pmu=dict(zip(keys,[lo+(hi<<32) for lo,hi in zip(raw[::2],raw[1::2])],strict=True))
    check(pmu["device_cycles"]>0 and pmu["write_beats"]==pmu["retired_writes"]>0 and pmu["read_beats"]>0,"Incomplete board PMU")
    debt,ncancel=rd(48,2)
    check(ncancel==int(case=="cancel") and (ncancel==0 or debt>0),"Cancellation did not meet an outstanding write")
    late=[struct.unpack("<f",io.memory_read(a,4))[0] for a in g["message_words"]]
    check(late==[24,24],"Reducer message slots differ from actual Worker output")
    commands=spec["schedules"]["cancel" if case=="cancel" else "normal"]
    expected=len(commands)
    check(rd(52)==[expected],"Incomplete descriptor sequence")
    return dict(checkpoints=seen,tokens=spec["tokens"],messages=late,cancel_count=ncancel,cancel_outstanding_writes=debt,
                commands=expected,work_sha256=work_signature(commands),tile_rows=tile_rows,pmu=pmu,
                read_bytes=64*pmu["read_beats"],write_beat_bytes=64*pmu["write_beats"])


def compare(left,right):
    a,b=[read(p/"summary.json") for p in (left,right)]
    widths=[r.get("tile_rows",4) for r in (a,b)];vary_width=widths[0]!=widths[1]
    check(all(r["status"]=="passed" and r["case"]=="perf" for r in (a,b)) and vary_width!=(a["policy"]!=b["policy"]) and
          all(a[k]==b[k] for k in ("bit_sha256","ltx_sha256","firmware_sha256","kit_sha256","experiment_id",
                                    "target_serial","core_hz","tokens","messages")),"Changed multiple factors or different physical workload/build")
    check(all(w in (4,8) for w in widths) and a.get("work_sha256")==b.get("work_sha256"),"Different logical W1")
    if vary_width:
        check(len(a.get("work_sha256",""))==64 and all(r["commands"]=={4:72,8:42}[w] for r,w in zip((a,b),widths)),
              "Prefill pairing requires qualified mathematical work and complete command counts")
    else:check(a["commands"]==b["commands"],"Different descriptor count")
    check(a["incarnation"]!=b["incarnation"],"Paired performance runs need independent cold image loads")
    x,y=[r["pmu"]["device_cycles"] for r in (a,b)]
    labels=widths if vary_width else [a["policy"],b["policy"]]
    result=dict(factor="tile_rows" if vary_width else "restore_policy",baseline=labels[0],candidate=labels[1],baseline_cycles=x,candidate_cycles=y,
                saved_cycles=x-y,saved_fraction=(x-y)/x,read_byte_delta=b["read_bytes"]-a["read_bytes"],
                write_beat_byte_delta=b["write_beat_bytes"]-a["write_beat_bytes"])
    if "bridge" in a and "bridge" in b:
        result["device_axi_read_beat_byte_delta"]=b["bridge"]["derived_device_axi_read_beat_bytes"]-a["bridge"]["derived_device_axi_read_beat_bytes"]
    if "clock_measurement" in a and "clock_measurement" in b:
        clocks=[r["clock_measurement"] for r in (a,b)]
        duration=[cycles/c["estimate_hz"] for cycles,c in zip((x,y),clocks)]
        bounds=[(cycles/c["upper_hz"],cycles/c["lower_hz"]) for cycles,c in zip((x,y),clocks)]
        result.update(baseline_seconds=duration[0],candidate_seconds=duration[1],saved_seconds=duration[0]-duration[1],
                      saved_seconds_bounds=[bounds[0][0]-bounds[1][1],bounds[0][1]-bounds[1][0]],
                      clock_intervals_overlap=max(c["lower_hz"] for c in clocks)<=min(c["upper_hz"] for c in clocks))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    r=sub.add_parser("run");r.add_argument("--platform",type=Path,required=True);r.add_argument("--kit",type=Path,required=True)
    r.add_argument("--case",choices=("numeric","cancel","perf"),required=True)
    r.add_argument("--tile-rows",type=int,choices=(4,8),default=4)
    r.add_argument("--policy",choices=("auto","flat","strided"),required=True)
    r.add_argument("--timeout",type=float,default=7200);r.add_argument("--output",type=Path,required=True)
    r.add_argument("--clock-window",type=float,default=2.0,help="Seconds between two atomic counter snapshots before ARM")
    c=sub.add_parser("compare");c.add_argument("--baseline",type=Path,required=True);c.add_argument("--candidate",type=Path,required=True)
    a=p.parse_args()
    if a.action=="compare":print(compare(a.baseline,a.candidate));return
    check(a.timeout>0 and a.clock_window>0,"Timing windows must be positive")
    check(read(a.kit/"manifest.json")["abi"]==ABI,"Use the four-slot DAG driver for a DAG personality");verify(a.kit)
    spec=read(a.kit/"expected.json");select_schedule(spec,a.tile_rows)
    sys.path.insert(0,str(ROOT/"tools/m1"))
    from board_binding import load_profile
    cfg=load_profile(a.platform);out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    report={k:cfg[k] for k in ("bit_sha256","ltx_sha256","firmware_sha256","experiment_id","target_serial","core_hz")}
    if "mxu_columns" in cfg:
        report.update(mxu_columns=cfg["mxu_columns"],bound_compute_sha256=cfg["bound_compute_sha256"])
    report.update(status="running",policy=a.policy,case=a.case,tile_rows=a.tile_rows,kit_sha256=sha(a.kit/"manifest.json"))
    save(out/"summary.json",report);io=None
    try:
        io=open_station(cfg,a.kit);report["incarnation"]=io.receipt["incarnation"]
        report["clock_measurement"]=measure_clock(io,a.clock_window)
        report.update(run(io,spec,("auto","flat","strided").index(a.policy),
                          a.case,time.monotonic()+a.timeout,.05,a.tile_rows))
        cycles=report["pmu"]["device_cycles"];clock=report["clock_measurement"]
        report["bridge"]=bridge_traffic(clock["last"],io.observe(),report["pmu"])
        report["device_seconds"]=cycles/clock["estimate_hz"]
        report["device_seconds_bounds"]=[cycles/clock["upper_hz"],cycles/clock["lower_hz"]]
        report["status"]="passed"
    except BaseException as exc:report.update(status="failed",error=str(exc));raise
    finally:
        if io:io.close()
        save(out/"summary.json",report)


if __name__=="__main__":main()
