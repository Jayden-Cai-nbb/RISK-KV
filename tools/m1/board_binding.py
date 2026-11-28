"""Bind qualification and reconfiguration to the station selected by the V2 host profile."""
import re
import json
from pathlib import Path


def load_profile(file):
    file=Path(file).resolve();cfg=json.loads(file.read_text(encoding="utf8"))
    if cfg.get("design")=="rkv-v2-board":
        for key in ("vivado","bit","ltx","physical_review","session_script","owner_lock_path",
                    "state_path","cold_start_receipt","session_output"):
            if cfg.get(key):
                path=Path(cfg[key])
                cfg[key]=str((file.parent/path).resolve()) if not path.is_absolute() else str(path)
    return cfg


def station_arguments(cfg):
    if cfg.get("design")!="rkv-v2-board":return []
    serial=cfg.get("target_serial")
    poll=cfg.get("jtag_hz");program=cfg.get("program_jtag_hz",15000000)
    if not isinstance(serial,str) or not re.fullmatch(r"[A-Za-z0-9_-]+",serial):
        raise ValueError("Bind the station's exact JTAG serial")
    if type(poll) is not int or poll not in (1000000,5000000,15000000):
        raise ValueError("Choose an operational frequency supported by the board RPC")
    if type(program) is not int or program<=0:raise ValueError("Invalid station programming clock")
    return [serial,str(poll),str(program)]


def managed_predecessor(old,cfg,ltx_sha256):
    identity=old.get("identity",{})
    if (identity.get("profile")!="m1_experimental_board" or identity.get("target_serial")!=cfg["target_serial"] or
            identity.get("ltx_sha256")!=ltx_sha256 or old.get("status") not in ("NEW","READY","PENDING","QUARANTINED","RECOVERING")):
        raise ValueError("Previous full-board journal, probes or device identity mismatch")
