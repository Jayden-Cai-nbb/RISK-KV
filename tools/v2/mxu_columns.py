"""Stage the single openTPU MCOLS binding for a V2 experiment without modifying frozen M1 sources."""
from pathlib import Path
from common import ROOT,sha

COMPUTE=ROOT/"rtl/m1/rkv_m1_compute.sv"


def select(files,out,columns,*,create=False):
    if columns==4:return files
    if columns!=8 or files.count(COMPUTE)!=1:raise ValueError("Unsupported compute wrapper or column count")
    source=COMPUTE.read_bytes();hook=b".MCOLS(CFG_MCOLS),"
    if source.count(hook)!=1 or b".ACT_ROWS(CFG_ACT_ROWS)," not in source or b".MXU_E(CFG_MXU_E)," not in source:
        raise ValueError("Unexpected frozen compute profile")
    candidate=source.replace(hook,b".MCOLS(8),");target=out/"staged"/COMPUTE.name
    if create:
        target.parent.mkdir();target.write_bytes(candidate)
    if target.read_bytes()!=candidate:raise ValueError("Staged compute differs beyond MCOLS")
    return [target if f==COMPUTE else f for f in files]


def identities(files,out):
    return {(p.relative_to(out) if p.is_relative_to(out) else p.relative_to(ROOT)).as_posix():sha(p) for p in files}
