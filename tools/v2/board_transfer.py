"""Package a pinned Git branch and its verified VU440 payload for an offline station."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import shlex
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from board_kit import verify
from common import ROOT, read, save, sha
from w1_rtl import check


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    p.add_argument("--branch",default="codex/v2-agent")
    a=p.parse_args();kit=a.kit.resolve();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    payload=verify(kit);ref="refs/heads/"+a.branch
    git=["git","-C",str(ROOT)]
    subprocess.run([*git,"check-ref-format",ref],check=True)
    revision=subprocess.check_output([*git,"rev-parse","--verify",ref],text=True).strip()
    check(subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()==revision,"Use the branch being handed off")
    changed=subprocess.check_output([*git,"status","--porcelain","--untracked-files=normal"],text=True)
    check(not changed,"Commit delivery sources before making the station bundle")
    bundle=out/"risk-agent-v2-vu440.zip";files=read(kit/"manifest.json")["files"]
    with TemporaryDirectory(dir=out) as tmp:
        repo=Path(tmp)/"repository.bundle";subprocess.run([*git,"bundle","create",str(repo),ref],check=True)
        subprocess.run([*git,"bundle","verify",str(repo)],check=True,stdout=subprocess.DEVNULL)
        check(subprocess.check_output([*git,"bundle","list-heads",str(repo)],text=True).split()==[revision,ref],"Wrong handoff ref")
        start=Path(tmp)/"START.md"
        start.write_text(f"""# RISK-Agent V2 · VU440 离线交付

从解压目录执行以下命令。源码固定于 `{revision}`；模型、118 个 NPU 程序与 64 KiB W1 ROM 已随包提供。

```bash
sha256sum --check SHA256SUMS
git clone -b {shlex.quote(a.branch)} ./repository.bundle RISK-Agent
cd RISK-Agent
python3 -S -B tools/v2/board_kit.py verify --kit ../payload
python3 -B tools/v2/board_station.py preflight --kit ../payload --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/preflight
```

在 Vivado 2022.2 实验站，`board_station.py build` 从工程源、MIG 和时钟配置生成配对的 bit/ltx。需要先复跑 native 仿真时，`board_kit.py restore` 可从本包还原原始仿真镜像、命令表和固件。站点器件绑定、最终时序与 DDR 资格检查及同位流验收步骤见[实验站手册](RISK-Agent/docs/v2/vu440-handoff.md)。
""",encoding="utf8",newline="\n")
        members={"repository.bundle":repo,"START.md":start,
                 "payload/manifest.json":kit/"manifest.json",**{"payload/"+k:kit/k for k in files}}
        hashes={n:sha(f) for n,f in members.items()}
        with ZipFile(bundle,"x",ZIP_DEFLATED,compresslevel=1) as z:
            for name,src in members.items():z.write(src,name)
            z.writestr("SHA256SUMS","".join(f"{h}  {n}\n" for n,h in sorted(hashes.items())))
        with ZipFile(bundle) as z:
            for n,h in hashes.items():
                with z.open(n) as stream:check(hashlib.file_digest(stream,"sha256").hexdigest()==h,"Transfer mismatch "+n)
    result=dict(status="verified",archive=bundle.name,bytes=bundle.stat().st_size,sha256=sha(bundle),source_commit=revision,
                branch=a.branch,kit_sha256=sha(kit/"manifest.json"),payload=payload)
    save(out/"receipt.json",result);print(result)


if __name__=="__main__":main()
