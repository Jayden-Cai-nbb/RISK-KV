"""Stage the byte-enable-preserving form of the upstream native SW gather queue."""
from common import ROOT,sha
from w1_rtl import check

ADAPTER=ROOT/"vendor/openTPU/rtl/mem/otpu_native_dram.sv"


def source():
    data=ADAPTER.read_bytes()
    # These are the physical queue bit, its registered read-point bypass and
    # the independent simulation scoreboard. In this variant a missing byte
    # does not require a read fill: the native target honors the gather strobes.
    missing=b"!(&gb[c].strb)"
    check(data.count(missing)==3,"Unexpected upstream fill eligibility")
    data=data.replace(missing,b"1'b0")
    merge=(b"for (int k = 0; k < 64; k++)\n"
           b"          n_wdata[c][8 * k +: 8] = hw[c].strb[k] ? hw[c].data[8 * k +: 8] : wr_head[c][8 * k +: 8];\n"
           b"        n_wmask[c] = '1;")
    check(data.count(merge)==1,"Unrecognized gathered write output")
    return data.replace(merge,b"n_wdata[c] = hw[c].data;\n        n_wmask[c] = hw[c].strb;")


def files(paths,out,masked,*,create=False):
    if not masked:return paths
    check(paths.count(ADAPTER)==1,"Expected one native adapter")
    target=out/"staged"/ADAPTER.name;expected=source()
    if create:target.parent.mkdir(exist_ok=True);target.write_bytes(expected)
    check(target.read_bytes()==expected,"Staged native mask implementation differs")
    return [target if p==ADAPTER else p for p in paths]


def source_hashes(paths,out):
    return {(p.relative_to(out) if p.is_relative_to(out) else p.relative_to(ROOT)).as_posix():sha(p) for p in paths}


if __name__=="__main__":
    import argparse
    from pathlib import Path
    import subprocess
    from common import manifest,save
    from n0_rtl import compile_sim
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--output",type=Path,required=True)
    p.add_argument("--jobs",type=int,default=2);p.add_argument("--threads",type=int,default=1);a=p.parse_args()
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False);r=manifest([Path(__file__)])
    r.update(status="running",scope="same aliasing, gathered byte writes, split native handshakes and subsequent scale reads",runs={});save(out/"summary.json",r)
    try:
        top="tb_native_sw_mask";rtl=[ROOT/"vendor/openTPU/rtl/tech/generic/otpu_tech_ram.sv",ADAPTER,
             ROOT/"vendor/openTPU/sim/verilator/otpu_native_mem.sv",ROOT/f"tb/v2/{top}.sv"]
        (out/"dram_0.bin").write_bytes(bytes(4096*4))
        for mode in (0,1):
            folder=out/f"mode{mode}";folder.mkdir();b={}
            exe=compile_sim(a,folder,b,top,files(rtl,folder,bool(mode),create=True))
            with (folder/"events.log").open("w") as log:
                subprocess.run([str(exe),"+dir="+str(out),f"+masked={mode}","+axi_seed=7440","+axi_stall=18","+axi_lat=12","+nat_wdl=21"],
                               stdout=log,stderr=subprocess.STDOUT,check=True,timeout=30)
            row,=[list(map(int,l.split()[1:])) for l in (folder/"events.log").read_text().splitlines() if l.startswith("NATIVE_SW_MASK_PASS ")]
            r["runs"][str(mode)]=dict(values=row,executable_sha256=b["executable_sha256"],sources=b["rtl_sources"])
        r["status"]="passed";print([v["values"] for v in r["runs"].values()])
    except BaseException as exc:r.update(status="failed",error=str(exc));raise
    finally:save(out/"summary.json",r)
