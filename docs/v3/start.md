# V3 研究工作区

**当前任务是测量四行原生 NPU 在实际突发条件下的 KV 读等待。** 先做不参与控制的观测，取得同版本开关探针的配对结果。保留四行权重广播、原始量化和退休语义。详细的工作顺序、控制变量与退出条件见[下一轮实验计划](../v2/next-experiments.md)。

| 版本 | 用途 |
| --- | --- |
| `main` · [48bc778](https://github.com/Jayden-Cai-nbb/RISK-KV/commit/48bc778423cf7e66eb7ee96fbcfcff228338f036) | M1 实物协作基线 |
| `codex/v2-agent` · [1c695f9](https://github.com/Jayden-Cai-nbb/RISK-KV/commit/1c695f9048c216e4255afb3c2befd3ed24ad73ff) | [两轮研究快照、复现与交接](../v2/research-handoff.md) |
| `codex/v3-codesign` | 从上述 V2 基线继续开发。新增本机自检、Linux 工具入口和四行连续路径的构建修复 |

## 新会话先做什么

从仓库根目录运行。检查脚本使用 Python 3.11 以上的标准库。它不下载数据、不编译、不启动仿真。

```bash
git status -sb
python -B -X utf8 tools/v3/workspace.py
```

- `present` 表示路径及必要的元数据存在。`verified` 表示已核对相应文件的 SHA-256，仍需按任务验证运行行为。
- `missing` 表示本机缺少可选资产。新克隆没有模型、检查点或编译器时，先运行[离线核验](#离线核验)即可。`invalid` 表示已有资产不符合基线，应检查摘要或在新目录中重建。
- 若有 `.local/workspace.md`，它是本机上次检查的快照。更换环境或改过 RTL 后用下方命令重新核验。`--require` 仅指定本次必需的资产，`--probe` 另检查 Python/CUDA、Linux 工具与 RISC-V 编译器。

```bash
python -B -X utf8 tools/v3/workspace.py --verify --probe --save --require native workers-pack gsm-pack
```

`--save` 只写入 Git 忽略的 `.local/workspace.md`。工具检测会启动本机 Python、WSL Ubuntu 和编译器的版本命令，只在可信工作区使用。默认连续构建目录是 `build/v3/native-8c6108f`。另有构建时用 `--native DIR` 或 `--pv DIR` 显式指定。检查脚本比较源码和二进制与清单的对应关系，不能替代工具链版本匹配或数值测试。

## 文件位置

| 入口 | 用途和使用边界 |
| --- | --- |
| [`tools/v3/workspace.py`](../../tools/v3/workspace.py) | 检查模型、公开轨迹、两组检查点、配套原生包和 RTL 构建 |
| [`tools/v3/rtl.sh`](../../tools/v3/rtl.sh) | 从根目录启动一条 Linux 命令。优先使用 `.local/tools/linux/usr`，否则沿用系统 PATH。只改变子进程环境 |
| `.venv/`、`models/Qwen3-0.6B-hf/` | 项目虚拟环境和默认模型。Windows 用 `.venv\Scripts\python.exe`，无需引用其他项目或设置全局 PYTHONPATH |
| `.local/tools/rv32/` | 本机的 RV32 工具链。Windows 固件命令传 `--toolchain .local/tools/rv32`。该副本不适用于原生 Linux |
| `build/r2-four-agent-isa-01/`、`build/r2-gsm-holdout-isa-01/` | W1/W2 与 GSM8K 两步检查点。编译程序、请求和金值配套使用 |
| `build/r2-batch-hw-input-01/`、`build/r2-gsm-holdout-input-01/` | 对应的原生 RTL 镜像包。只能作为输入 |
| `build/balance/pv6/`、`build/frontier/input/` | 共享单元八臂可执行文件、三份公开轨迹。缺失时按[共享通路](../v2/balance.md)和[请求回放](../v2/frontier.md)手册重建 |
| `build/v3/runs/<实验名>-<编号>/` | 本轮新增运行目录。构建、输入、原始结果与汇总分开。旧的 `build/` 子目录可能绑定早期提交，不能仅按文件名判断可复用性 |
| `.local/`、`build/history/` | 本机资料和历史目录，仅需追溯时访问。若存在 `.local/README.md`，先查其中的归档与恢复说明 |

**不要对本工作目录执行全量清除忽略文件的命令。** 本机有冻结镜像和多路径硬链接。修改镜像前复制到新的独立文件，确认副本与来源的文件标识不同。不要在旧镜像上原地打补丁，也不要将离线安装包、原始模型、工具链和本机路径提交到 Git。

## 离线核验

按改动范围选择。资料调整只需检查链接和工作区。改动自检或构建入口时先运行第一条，跨模块变更再做 V2 回归。无 NumPy 时 V2 的两项页身份测试会跳过。

```bash
python -B -X utf8 -m unittest discover -s tb/v3 -v
python -B -X utf8 tools/v2/balance_report.py --verify evidence/v2/balance
python -B -X utf8 -m unittest discover -s tb/v2 -v
```

有 CUDA 条件时，下面的小样本检查只验证本机加载、注意力数值与计时流程。请使用新的文件名。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 tools/v2/balance_gpu.py --model q3 --quick --repeats 3 --output build/v3/runs/gpu-check-01.json
```

## RTL 启动与回归

在 PowerShell 中运行下列命令，Linux 下去掉 `wsl -d Ubuntu --exec`。首条只检查环境。第二条只验证上下文控制、取消和退休，不需要模型。第三条用于首次构建或源码失配时，已有可复用构建则跳过。每次选择不存在的输出目录。

```powershell
wsl -d Ubuntu --exec bash tools/v3/rtl.sh --check
wsl -d Ubuntu --exec bash tools/v3/rtl.sh python3 -B tools/v2/w1_rtl.py protocol --jobs 3 --output build/v3/runs/context-01
wsl -d Ubuntu --exec bash tools/v3/rtl.sh python3 -B tools/v2/agent_batch_rtl.py build --jobs 4 --threads 1 --output build/v3/native-next
```

[四 Worker 测试台](../../tb/v2/tb_agent_batch.sv)的分页统计引用了模块内部信号。Verilator 5.032 即使在生成条件为假时也会先解析这些引用。V3 的[构建入口](../../tools/v2/agent_batch_rtl.py)给两种配置都提供分页模块定义，是否启用仍由 `WITH_PAGER` 决定。旧编译目录不能据此视为新源码的构建。

正式四行实验按[基线命令](../v2/next-experiments.md)选择 `--arm batch`，明确记录实际构建、输入、计时窗口和探针开关。先用短片段定位问题，阶段性再跑完整图。不要把初始化通过、历史模型回放或单模块计数写成新的整机吞吐。

## 可直接交给下一会话的任务

> 在当前 V3 分支继续研究。先检查本地资产和现有结果，不遍历整个 build。以四行原生基线为对照，先加只读计数，找出权重、K、V、尺度和退休等待各占多少。验证计数器不改变握手、周期与数值，再判断哪些逻辑跳读在 64/128/256 B 突发下真正省掉物理访问。保持四行广播、取消和物理退休语义。先做局部和短路径验证，昂贵实验先估时并说明会改变什么决策。
