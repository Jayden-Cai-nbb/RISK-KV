"""Binary Verilator co-simulation of issued openTPU PV instructions."""
from contextlib import ExitStack
import io
import os
from pathlib import Path
import struct
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

from balance_rtl import ARMS, TOP
from common import ROOT, read, sha


class Engines:
    """Every arm sees only operands. Compare its output before forwarding to the next operator."""
    def __init__(self, directory):
        self.directory = directory.resolve()
        self.report = read(self.directory / "pv-rtl.json")
        self.counters = {}
        self.procs = {}
        self.stack = ExitStack()
        self.operations = 0
        self.mm_count = 0
        self.mm_log = io.BytesIO()

    def __enter__(self):
        try:
            for f, expected in self.report["sources"].items():
                if sha(ROOT / f) != expected:
                    raise ValueError(f"Stale RTL source {f}")
            for name, (width, _, bypass) in ARMS.items():
                binary = self.directory / name / "obj" / ("V" + TOP)
                if sha(binary) != self.report["arms"][name]["exe_sha256"]:
                    raise ValueError("Wrong Verilator binary")
                cmd = ["wsl.exe", "-d", "Ubuntu", "--exec", "./" + binary.relative_to(ROOT).as_posix()] \
                    if os.name == "nt" else [str(binary)]
                proc = self.stack.enter_context(subprocess.Popen(
                    [*cmd, "live", str(width), str(bypass), "-", str(int(name in ("row_skip", "shared")))], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, cwd=ROOT))
                self.procs[name] = proc
                self.counters[name] = io.BytesIO()
                if proc.stdout.read(4) != b"PV01":
                    raise ValueError(f"Bad RTL greeting for {name}")
            return self
        except BaseException:
            self.abort()
            raise

    def exchange(self, key, p, shifts, value, n, expected):
        groups = (n+31)//32
        packet = (struct.pack("<H", n) + p[:, :n].tobytes() + shifts[:, :groups].astype("u1").tobytes()
                  + value[:n].tobytes())
        for proc in self.procs.values():
            proc.stdin.write(packet)
            proc.stdin.flush()
        self.operations += 1
        for name, proc in self.procs.items():
            data = proc.stdout.read(2048)
            if data != expected:
                raise ValueError(f"RTL accumulator mismatch: {name}, {key}")
            prefix = (",".join(map(str, key)) + ",").encode("ascii")
            for half in range(2):
                line = proc.stdout.readline().strip().split(b",")
                if len(line) != 19 or int(line[2]) != self.operations*2-1+half or int(line[9]) != n:
                    raise ValueError("Wrong live owner")
                self.counters[name].write(prefix + b",".join(line[8:18]) + b"\n")
            if name == "shared":
                result = data
        return result

    def projection(self, key, p, shifts, value, scales, expected):
        proc = self.procs["shared"]
        n = len(value)
        packet = (struct.pack("<H", n | 32768) + p.tobytes() + shifts.astype("u1").tobytes()
                  + value.tobytes() + scales)
        proc.stdin.write(packet)
        proc.stdin.flush()
        self.mm_count += 1
        data = proc.stdout.read(2048)
        if data != expected:
            raise ValueError(f"Shared projection mismatch: {key}, length={n}, got={len(data)} bytes")
        prefix = (",".join(map(str, key)) + ",").encode("ascii")
        for half in range(2):
            line = proc.stdout.readline().strip().split(b",")
            if len(line) != 19 or int(line[2]) != self.mm_count*2-1+half or int(line[9]) != n:
                raise ValueError("Wrong projection owner")
            self.mm_log.write(prefix + b",".join(line[8:18]) + b"\n")
        return data

    def save(self, path):
        header = b"corpus,step,slot,layer,head,half,n,cycles,writes,reads,stalls,credit,starved,last_retire,first_output\n"
        with ZipFile(path, "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
            z.writestr("projection.csv", header.replace(b"slot,layer,head", b"op,rows,first") + self.mm_log.getvalue())
            for name, rows in self.counters.items():
                z.writestr(name + ".csv", header + rows.getvalue())

    def abort(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
        self.stack.close()

    def __exit__(self, kind, value, tb):
        if kind is not None:
            self.abort()
            return
        try:
            for proc in self.procs.values():
                proc.stdin.write(b"\0\0")
                proc.stdin.flush()
                if proc.wait(timeout=30) != 0:
                    raise ValueError("Verilator did not exit successfully")
        finally:
            self.abort()
