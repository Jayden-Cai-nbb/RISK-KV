# RISK-Agent · V3 软硬件协同研究

**[V3 新会话入口](docs/v3/start.md)** · [实验计划与验收](docs/v2/next-experiments.md) · [研发状态](docs/status.md) · [V2 研究交接](docs/v2/research-handoff.md)

当前研发分支为 `codex/v3-codesign`。`codex/v2-agent` 保留可复核的研究基线，`main` 保留 M1。第一项任务是在四行原生 NPU 上测量 KV 读优化实际减少的存储等待。先从仓库根目录运行 `python -B -X utf8 tools/v3/workspace.py` 检查本机缓存，无需 GPU 或下载。

## 已完成的 V2 研究

**[最新研究 · 权重与 KV 的瓶颈迁移](docs/experiments/2026-12-13-balance.md)** · [实验手册](docs/v2/balance.md) · [共享乘加通路](rtl/v2/rkv_pv_stream.sv) · [完整证据](evidence/v2/balance/summary.json)

三个真实模型的 GPU 测量显示，批内 KV 载荷与投影权重之比可以用来初筛瓶颈，15 个预先冻结的留出形状中符合 12 个。128 个 DSP 的共享 RTL 已在原生 ISA 回放中接收实际操作数并返回计算结果。两组负载的 P×V 命令周期相对带预取原页下降 26.52% / 27.20%。该数字仅覆盖模块窗口。现有四行 NPU 和板级交付不变。

```bash
python -B -X utf8 tools/v2/balance_report.py --verify evidence/v2/balance
python -B -X utf8 -m unittest discover -s tb/v2 -p test_balance.py -v
```

**[哪些推理问题值得做成硬件](docs/experiments/2026-12-13-frontier.md)** · [复现实验](docs/v2/frontier.md) · [144 个服务配置](evidence/v2/frontier/sweep.csv)

在 Qwen3-0.6B 的 RTX 5070 设备实验中，注意力可节省时间超过线性投影的区间，从单请求的 8K–16K 历史 token 移至四请求的每行 2K–4K。四个真实短图中，Worker 合批相比串行原地复用减少 16.78%–22.84% 的模型设备时间。原生 VT 追加和读转置已有独立 RTL 与综合数据，尚未接入整机。M1 和现有 V2 交付路径保持不变。

无需 GPU 即可复核归档，或下载已锁定的公开轨迹重做服务回放。

```bash
python -B -X utf8 -m unittest discover -s tb/v2 -p test_frontier.py -v
python -B -X utf8 tools/v2/frontier.py --download --verify evidence/v2/frontier
```

**[报告取材入口](docs/report-guide.md)** · [结论与证据索引](docs/report/claims.csv) · [性能、资源与正确性表](docs/report/results.md)

12 月 13 日归档了四槽数字服务的综合报告、分页读直通和字节掩码对照，以及 256-token 粗页结果。五组原生冷图仿真已中断。逐槽与四行组均已发布 W1 消息，首个 W1 工具事件到发布的时间缩短 3.60%。完整 W1/W2 联合完成时间仍缺实测。[研发状态与归档入口](docs/status.md)

本项目在 RISK-KV M1 的基础上研究单设备、多智能体的推理与 KV 管理。MAServeBench 可在本地运行真实 Qwen3-0.6B，保存应用 DAG 与完整 token。V2 的 PicoRV32 固件、openTPU 计算和跨槽 KV 恢复共用一套存储仲裁与退休路径。完整 W1 的设备 PMU 在 RTL 上测得冷算 403,515,972 个周期，恢复驻留前缀后为 332,416,146 个周期，降低 17.62%。取消组在旧写退休和整槽清理完成后成功重新分配，三组均返回答案 `9`。

| 入口 | 当前用途 |
| --- | --- |
| [VU440 实验站交付](docs/v2/vu440-handoff.md) | 一个离线目录包含稳定 W1、宽 prefill 及四槽 DAG 三个包。站点可逐包核对 SHA-256。[交付清单与版本](evidence/v2/vu440-preflight/transfer-set.json) |
| [四槽 DAG 板级候选](docs/v2/vu440-dag-handoff.md) | 同一位流运行两条冷图，支持真实工具、条件复核、按任务取消与受控复位。已验证离线镜像和两代恢复。[站点增量包校验](evidence/v2/dag-board/delivery.json) |
| [四槽物理 KV 读写](docs/experiments/2026-11-29-native-paged.md) | 四个 Worker 两轮解码的六组原生 RTL 对照。16-token 共享页节省 19.44% 帧容量，较相同页格式的私有组节省 0.166% 服务周期 |
| [冷图计时与中断边界](docs/experiments/2026-11-29-cold-native.md) | 四槽 RV32/NPU 实际发布窗口、五组命令记录及四种调度宽度的模型预测 |
| [W6 FPGA 资源选型](docs/experiments/2026-11-29-placement.md) | 实际 BF16、原生 INT8 对两个预算的选型及四槽任务描述符。两个 Worker 在高预算下共同选错，结果和复核依据均保留 |
| [完整 W1 物理 MXU 列数配对](docs/experiments/2026-11-29-mxu-columns.md) | 固定八行计划、固件和 DDR 流量，四列到八列使 42 条命令的设备 JCT 从 305,860,628 降至 214,638,024 拍（−29.82%），另有独立布线与 SRAM 扫描 |
| [空 KV 启动的两条完整图](docs/experiments/2026-11-29-cold-dag.md) | 固件根据真实 Worker 分歧追加第三轮复核，7 个模型任务、14 次输出与独立冷算一致 |
| [物理分页读端](docs/experiments/2026-11-29-paged-reader.md) | 真实 K/KS/VT/VS 扇区的逐页/extent、共享读、长度裁剪与独立 VU440 布线 |
| [完整 W1 的宽 prefill](docs/experiments/2026-11-29-prefill-tile.md) | 等算术、等数值的四行与八行 RTL 配对，整机 JCT 减少 7.99%，实际 native 读取减少 41.21% |
| [资源模型与独立留出](docs/experiments/2026-11-29-resource-model.md) | 真实 GSM8K 与 N0 核级预测误差、共享 DDR/CPU/NPU/DMA 和 32 个冷 DAG 配置 |
| [RV32 通用 DAG 候选](docs/experiments/2026-11-29-dag-runtime.md) | 四个真实工具事件、两条并发图、实际生成消息、就绪行合批与独立工作流取消 |
| [W1 Q/K/V 访存扫描](docs/experiments/2026-11-29-qkv-native.md) | 52 个短 RTL 对照，区分单侧满、对侧空闲和对侧仍在服务的周期 |
| [跨工作流四行解码](docs/experiments/2026-11-29-four-worker-batch.md) | 两个 W1、两个 W2 Worker 的热上下文，等 MAC 的两轮 RTL 服务周期提速 3.46062 倍 |
| [原生分页 Attention 参考](docs/experiments/2026-11-29-paged-attention.md) | 五组 ISA 配对/粒度测量，固定 16-token 页时共享减少 7 个活跃物理帧 |
| [W1 prefill 与队列深度](docs/experiments/2026-11-28-w1-prefill.md) | 固定 250 个 prefill token、数值与 DDR 流量，QD16→32 节省整机 1,584,830 拍（0.47676%），独立布线增加 755 LUT、40 FF |
| [W1 固件与二维硬件对照](docs/experiments/2026-11-28-w1-restore-ablation.md) | 固定相同命中和退休条件，9 次完整 W1 测得自动恢复的设备 JCT 降低 0.03685%，整工作流固件指令减少 86.76% |
| [W1 统一运行时](docs/experiments/2026-11-28-w1-runtime.md) | 完整工作流设备计时、跨槽前缀恢复、迟到写退休与取消后再分配 |
| [N0 计算与 KV 复制 RTL 实验](docs/experiments/2026-11-28-native-rtl.md) | 全模型逐步数值与退休、真实固件消融、VU440 控制器资源和未闭合时序 |
| [首轮实验与复现](docs/experiments/2026-11-28.md) | 真实负载、数值对照、保留的失败样本、测量命令和结果 |
| [源码与容量审计](docs/v2/baseline_audit.md) | M1 身份、可复用模块、NPU 动态参数、DDR 分区与移植关口 |
| [Trace 合同](docs/contracts/agenttrace.md) | 依赖释放、token 身份、计时和前缀计数口径 |
| [工程状态](docs/status.md) | 下一次开发从哪里接续 |

以下两项在仓库根目录使用 Python 3.11 以上即可运行。数值试验另需冻结的模型文件与推理依赖。

```bash
python -X utf8 -m unittest discover -s tb/v2 -v
python -X utf8 tools/v2/baseline.py --output build/v2-audit
```

安装 GNU Make 时，`make v2-check` 一次运行快速回归、生成文件检查及开发树完整性检查。Windows 可传入 `V2_PYTHON=python`。已配置 Verilator 的 Linux 环境可运行 `make v2-rtl-quick` 检查命令协议、末字节保护和错误退休。

## RISK-KV M1 历史基线

**面向共享前缀推理的 RISC-V 与硬件协同 KV 生命周期管理。**

RISK-KV 将前缀构建、封存、查询绑定、任务提交、取消与回收组织为设备侧可验证的服务协议。项目复用 PicoRV32 与 openTPU，以完整 Qwen3-0.6B 为计算负载，面向 VU440 与真实 DDR 实现持续服务。

核心问题是：共享资料被反复查询、任务可能中途取消时，如何减少重复构建，并保证失败任务留下的物理写入不会影响后续服务？

![RISK-KV system architecture](docs/figures/system.svg)

### 实物协作版本

冻结的 M1 基线采用 **2026-11-08 实物验证协作版**，实验配置标识为 `M1-experimental-demo`。

| 验证层级 | 已取得的结果 |
| --- | --- |
| 完整模型 RTL 仿真 | 64次冷构建、256-token前缀、两组双查询各三步续算及中间清理；有效KV、全部logits和不可变区与参考一致 |
| 独立 DDR 实物 | 10次配置级冷启动、完整2 GiB读写、112轮持续压力（1837.498秒）、84处独立主机读回 |
| 完整 NPU＋MIG 实物 | 同一最终位流DDR检查、完整模型四-token、256-token前缀、100批查询、10次重建通过；异常恢复阶段结果见 [实物验证报告](docs/board-validation.md) |
| 应用形态 | 固定负载的KV管理演示台；完整资料问答列入下一阶段 |

新增：[实物验证报告](docs/board-validation.md) · [token文本对照](docs/m1/token-results.md) · [录制步骤](docs/m1/record-now.md) · [原始数据附件](https://github.com/Jayden-Cai-nbb/RISK-KV/releases/tag/v0.2.0-board-evidence)。

## 设计贡献

1. **消费后提交的生命周期协议。** 计算完成、存储退休、完成可见和身份匹配消费分别定义；逻辑进度仅在成功消费时推进。
2. **具有退休依据的安全回收。** 取消后的物理写入通过排空、整区清理、工作区恢复和缓存失效处理；失联进入持久隔离。
3. **RISC-V与硬件职责分离。** 固件组织操作流程，硬件控制器维护对象、身份及回收资格，计算模块执行完整模型。
4. **可追溯的实现与验证体系。** 同源布局、独立连续布局参考、定向协议测试、完整模型仿真和真实DDR检查共同支撑系统评价。

研究定位、已有工作和待检验假设见 [贡献与相关工作](docs/research.md)。

## 阅读与协作入口

| 目的 | 文档 |
| --- | --- |
| 理解系统、接口与关键时序 | [架构说明](docs/architecture.md) · [协议合同](docs/m1/contract.md) |
| 撰写技术报告 | [报告材料索引](docs/report-guide.md) · [图源与导出图](docs/figures/README.md) |
| 核对成果与设计取舍 | [里程碑](docs/milestones.md) · [设计决策](docs/decisions.md) · [证据清单](evidence/README.md) |
| 构建、验证与上板 | [复现指南](docs/reproduce.md) · [当前状态](docs/status.md) |
| 组织实物展示 | [展示与验收](docs/demo.md) |
| 开展后续研究 | [应用与路线](docs/roadmap.md) · [贡献指南](CONTRIBUTING.md) |

## 目录

- `rtl/m1/`：当前生命周期控制器、执行器、清理器及服务系统。
- `platform/m1/`：native→AXI、主机控制、CDC/复位、监督器及VU440整机。
- `firmware/m1/`：RV32I邮箱服务固件。
- `tools/m1/`、`scripts/m1`：参考构建、验证、主机与演示入口。
- `tb/m1/`：当前模块与平台验证夹具。
- `configs/m1/`：布局、ABI、主机寄存器与平台配置。
- `vendor/`：固定提交的第三方源码，保留许可证与必要依赖。
- `assets/`：冻结负载、小型程序/参考和固件；大数据获取见复现指南。
- `docs/`、`evidence/`：正式说明、图源和精选里程碑记录。

根目录旧ABI源码与`tb/full_model`用于冻结基线和参考工具依赖；新开发入口为`rtl/m1`。本仓库不包含工作区的逐轮构建目录、工具安装包、凭据、服务器配置或生成的厂商IP实现缓存。

## 冻结 M1 标签的快速检查

Python 3.11以上用于主机工具，NumPy版本按依赖锁定。编译器与Vivado版本见复现指南。

```bash
python3 tools/release/verify_snapshot.py
M1_PYTHON=python3 ./scripts/m1 generate_layout --check
M1_PYTHON=python3 ./scripts/m1 generate_host_control --check
M1_PYTHON=python3 ./scripts/m1 board_transport_test --output build/transport-test
```

第三方许可与项目原创部分的使用条款见 [THIRD_PARTY.md](THIRD_PARTY.md)。
