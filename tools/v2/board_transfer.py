"""Package a pinned Git branch and its verified VU440 payload for an offline station."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import shlex
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from board_kit import SCHEMA,verify
from common import ROOT, read, save, sha
from w1_rtl import check


def assemble(archives,out):
    records=[read(ROOT/"evidence/v2"/study/"delivery.json") for study in ("vu440-preflight","vu440-wide","dag-board")]
    base=records[0]
    check(all(r["status"]=="verified" for r in records) and all(r["base_archive_sha256"]==base["sha256"]
          and r["base_source_commit"]==base["source_commit"] for r in records[1:]),"Supplements do not match the released base")
    by_name={f.name:f for f in archives}
    check(set(by_name)=={r["archive"] for r in records},"Supply the three released archives")
    for r in records:
        file=by_name[r["archive"]]
        check(file.stat().st_size==r["bytes"] and sha(file)==r["sha256"],"Source archive differs: "+file.name)
        with ZipFile(file) as z:check(z.getinfo("START.md").file_size>0,"Missing station entry point: "+file.name)
    out.mkdir(parents=True,exist_ok=False)
    for r in records:
        name=r["archive"]
        try:os.link(by_name[name],out/name)
        except OSError:shutil.copyfile(by_name[name],out/name)
        check(sha(out/name)==r["sha256"],"Transferred archive differs: "+name)
    recheck="".join(r["sha256"]+"  "+r["archive"]+"\n" for r in records)
    (out/"SHA256SUMS").write_text(recheck,encoding="ascii",newline="\n")
    shutil.copyfile(ROOT/"platform/v2/station-transfer.md.in",out/"START.md")
    record=dict(status="verified",archives=[{k:r[k] for k in ("archive","bytes","sha256","source_commit")} for r in records],
                archive_bytes=sum(r["bytes"] for r in records),sha256sums_sha256=sha(out/"SHA256SUMS"),guide_sha256=sha(out/"START.md"))
    save(out/"transfer.json",record)
    print(json.dumps(record,indent=2))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    inputs=p.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--kit",type=Path)
    inputs.add_argument("--assemble",type=Path,nargs=3,metavar=("BASE","WIDE","DAG4"),help="Verify the three releases and assemble a single offline transfer directory")
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--branch",default="codex/v2-agent")
    variant=p.add_mutually_exclusive_group()
    variant.add_argument("--wide-delta",type=Path,help="Package the dual-plan W1 supplement against the released stable payload")
    variant.add_argument("--dag-delta",type=Path,help="Package the four-resident-context W1/W2 service against the stable payload")
    a=p.parse_args();out=a.output.resolve()
    if a.assemble:
        if a.wide_delta or a.dag_delta:p.error("Pass released ZIPs to --assemble")
        return assemble(a.assemble,out)
    kit=a.kit.resolve();out.mkdir(parents=True,exist_ok=False)
    check(read(kit/"manifest.json")["schema"]==SCHEMA,"Use the released W1 payload as the base")
    payload=verify(kit);ref="refs/heads/"+a.branch
    git=["git","-C",str(ROOT)]
    subprocess.run([*git,"check-ref-format",ref],check=True)
    revision=subprocess.check_output([*git,"rev-parse","--verify",ref],text=True).strip()
    check(subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()==revision,"Use the branch being handed off")
    changed=subprocess.check_output([*git,"status","--porcelain","--untracked-files=normal"],text=True)
    check(not changed,"Commit delivery sources before making the station bundle")
    base=read(ROOT/"evidence/v2/vu440-preflight/delivery.json") if a.wide_delta or a.dag_delta else None
    variant_name="dag4" if a.dag_delta else "wide"
    bundle=out/(f"risk-agent-v2-vu440-{variant_name}.zip" if base else "risk-agent-v2-vu440.zip")
    files=read(kit/"manifest.json")["files"]
    with TemporaryDirectory(dir=out) as tmp:
        repo=Path(tmp)/("source.bundle" if base else "repository.bundle")
        exclusions=[]
        if a.wide_delta:
            from board_wide_kit import verify_delta
            from board_wide_report import verify as verify_board_pair
            from w1_tile_report import verify as verify_full_w1
            delta=a.wide_delta.resolve();overlay=verify_delta(kit,delta)
            evidence=ROOT/"evidence/v2/vu440-wide"
            paired=verify_board_pair(evidence)
            with ZipFile(evidence/"raw.zip") as proof:
                check(proof.read("wide-plan.json")==(delta/"wide-plan.json").read_bytes() and
                      paired["deployed_hex_sha256"]==overlay["files"]["firmware.hex"] and
                      paired["native_image_sha256"]==overlay["native_image_sha256"],"Overlay differs from the tested board service")
            full=ROOT/"evidence/v2/w1-prefill-wide"
            verify_full_w1(full)
            with ZipFile(full/"raw.zip") as proof:
                plan=read(delta/"wide-plan.json")
                check(json.loads(proof.read("fixture/tile8/commands.json"))==plan["capture"] and
                      json.loads(proof.read("union/arena.json"))==plan["arena"] and
                      read(full/"summary.json")["shared_image_sha256"]==overlay["native_image_sha256"],
                      "The station supplement does not deploy the complete measured W1")
        if a.dag_delta:
            from dag_board_kit import verify_delta
            from dag_board_evidence import verify as verify_dag_proof
            delta=a.dag_delta.resolve();overlay=verify_delta(kit,delta);evidence=ROOT/"evidence/v2/dag-board"
            proof=verify_dag_proof(evidence)
            check(proof["delta_sha256"]==sha(delta/"manifest.json") and proof["native_image_sha256"]==overlay["native_image_sha256"],
                  "The archive must deploy the proven four-slot cold image")
        if base:
            subprocess.run([*git,"merge-base","--is-ancestor",base["source_commit"],revision],check=True)
            check(revision!=base["source_commit"] and a.branch==base["branch"],"Expected newer code on the release branch")
            exclusions=["^"+base["source_commit"]]
        pack_git=[*git,"-c","pack.threads=1"] if base else git
        subprocess.run([*pack_git,"bundle","create",str(repo),ref,*exclusions],check=True)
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
        if base:
            kit_tool="dag_board_kit" if a.dag_delta else "board_wide_kit"
            study="dag" if a.dag_delta else "prefill"
            title="四驻留上下文、两条冷图" if a.dag_delta else "四行、八行 prefill"
            verify_commands=("python3 -S -B tools/v2/dag_board_evidence.py verify --output evidence/v2/dag-board" if a.dag_delta else
                "python3 -S -B tools/v2/board_wide_report.py verify-bridge --evidence evidence/v2/vu440-wide\n"
                "python3 -S -B tools/v2/w1_tile_report.py verify --evidence evidence/v2/w1-prefill-wide")
            handbook="vu440-dag-handoff.md" if a.dag_delta else "vu440-handoff.md"
            start.write_text(f"""# VU440 {title}同位流配对补充包

将稳定包解压到 `base/`，将本补充包解压到同级 `{variant_name}/`。稳定包 ZIP 的 SHA-256 为 `{base['sha256']}`。从它们的父目录执行以下命令。

```bash
(cd base && sha256sum --check SHA256SUMS)
(cd {variant_name} && sha256sum --check SHA256SUMS)
git clone -b {shlex.quote(a.branch)} ./base/repository.bundle RISK-Agent-{variant_name}
git -C RISK-Agent-{variant_name} bundle verify ../{variant_name}/source.bundle
git -C RISK-Agent-{variant_name} fetch ../{variant_name}/source.bundle refs/heads/{a.branch}
git -C RISK-Agent-{variant_name} merge --ff-only FETCH_HEAD
cd RISK-Agent-{variant_name}
{verify_commands}
python3 -S -B tools/v2/{kit_tool}.py apply --base ../base/payload --delta ../{variant_name}/overlay --output build/joint
python3 -S -B tools/v2/board_station.py preflight --kit build/joint --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/preflight
python3 -S -B tools/v2/board_matrix.py plan --study {study} --kit build/joint --platform configs/v2/vu440-station.json --output build/paired-plan
```

候选源码版本为 `{revision}`。按[实验站手册](../RISK-Agent-{variant_name}/docs/v2/{handbook})构建一次候选位流、完成物理审核和 DDR 资格检查，然后使用 `board_matrix.py run --study {study}` 执行五次独立冷启动。两组性能测量共用同一位流、ROM 和模型镜像。
""",encoding="utf8",newline="\n")
            members={repo.name:repo,"START.md":start,"overlay/manifest.json":delta/"manifest.json",
                     **{"overlay/"+k:delta/k for k in overlay["files"]}}
        hashes={n:sha(f) for n,f in members.items()}
        checksum_list="".join(f"{h}  {n}\n" for n,h in sorted(hashes.items()))
        with ZipFile(bundle,"x",ZIP_DEFLATED,compresslevel=1) as z:
            if base:
                # The small supplement uses the same fixed ZIP metadata as the experiment archives.
                from rtl_report import add
                for name,src in sorted(members.items()):add(z,name,src.read_bytes())
                add(z,"SHA256SUMS",checksum_list.encode())
            else:
                for name,src in members.items():z.write(src,name)
                z.writestr("SHA256SUMS",checksum_list)
        with ZipFile(bundle) as z:
            for n,h in hashes.items():
                with z.open(n) as stream:check(hashlib.file_digest(stream,"sha256").hexdigest()==h,"Transfer mismatch "+n)
    result=dict(status="verified",archive=bundle.name,bytes=bundle.stat().st_size,sha256=sha(bundle),source_commit=revision,
                branch=a.branch,kit_sha256=sha(kit/"manifest.json"),payload=payload)
    if base:result.update(base_source_commit=base["source_commit"],base_archive_sha256=base["sha256"],
        overlay_sha256=sha(delta/"manifest.json"),expanded_native_sha256=overlay["native_image_sha256"])
    if a.wide_delta:result.update(full_w1_summary_sha256=sha(full/"summary.json"),board_pair_sha256=sha(evidence/"summary.json"))
    if a.dag_delta:result.update(personality="dag4",patch_bytes=overlay["patch_bytes"],dag_board_sha256=sha(evidence/"summary.json"))
    save(out/"receipt.json",result);print(result)


if __name__=="__main__":main()
