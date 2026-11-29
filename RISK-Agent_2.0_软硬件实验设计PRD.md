# RISK-Agent 2.0 软硬件实验设计 PRD

> **面向端侧多智能体协同推理的 RISC-V 异构 SoC：从负载建模到微架构、性能验证与实物证据**
>
> v0.3 研究与工程实施规格 · 2026-11-29 · 双槽完整 W1 已取得 L2，四槽冷 DAG 已完成 RV32/ISA 功能验证；M5、M7、M8 有分机制实测，上板交付进入站点签核阶段。
>
> 目标读者：系统架构、RTL、固件、模型部署、验证与实验报告开发者。本规格可作为 Codex 的项目级需求输入。文中新增模块、参数、目标及里程碑均为设计提案，实验数据以实际运行结果为准。

## 0. 执行摘要与研究边界

M8 已取得固定八行 W1 的四列与八列物理 MXU 整机 L2 配对。相同的 42 条命令、数值、DDR 字节和固件开销下，设备 JCT 从 305,860,628 降至 214,638,024 拍（−29.82%）。阵列提速后，prefill 数据块等待由 8,442,011 增至 24,595,090 拍。独立时间归纳及迟到写回归另覆盖了 M5 四槽物理页的写权限。W6 则用相同的四槽计算程序和 CPU 代码，验证新应用的任务表与真实工具输入。[M8 整机证据](docs/experiments/2026-11-29-mxu-columns.md) · [M5 证据](evidence/v2/paged-native/leases-formal.json) · [W6 证据](evidence/v2/placement-admission/runtime.json)

M5 已在四个实际 Worker 的两轮 NPU 解码中接通物理页读写。在 16-token 页内，前缀共享减少 19.44% 活跃帧和 0.166% 设备服务周期。共享页的服务仍比连续旁路慢 6.51 倍，后续验收分别报告容量、写前核对和转换停顿。M8 的完整 W1 地址流在 8 MiB 全相联 LRU 中仍无跨命令权重命中，宽 tile 和物理列数继续做等算术对照。八列 MXU 的 VU440 独立布线比四列多用 61,446 LUT、32 DSP。[原生分页与同条件布线](docs/experiments/2026-11-29-native-paged.md) · [计算列数与 SRAM 扫描](docs/experiments/2026-11-29-mxu-columns.md)

四槽通用板级候选已完成上板前的工具消息、核对检查点、跨代受控复位和在途取消重试验收。四槽独立程序的完整冷 W1/W2 已进入连续 RTL 计时；原生输入、计算和实际消息的预测与实测分别归档。M5 的真实 NPU 写回验证表明，满 64 B 掩码中属于私有追加的字节只占 3.125%。分页写入需要保护既有前缀并等待物理子事务退休。[四槽板级验收](docs/v2/vu440-dag-handoff.md) · [原生写回](docs/experiments/2026-11-29-native-paged.md)
M8 的八行 prefill 已在完整 W1 取得 L2 配对。种子 7440、QD16、相同前缀命中及写退休下，设备 JCT 减少 7.99%，实际 native 读量减少 41.21%。两组的 115,101,671,424 次 INT8 MAC、六份 logits 和九个 KV 检查点一致。M9 的站点候选用同一 ROM 选择行宽，实际 AXI 桥已验证取消写和最后清理写的读回退休。远端还需记录实物资源、最终时序、实测时钟和同位流 JCT。[完整 W1](docs/experiments/2026-11-29-prefill-tile.md) · [站点交付](docs/v2/vu440-handoff.md)

B3 现以同一解释器执行两个冷启动应用、变量长度的工具和下游消息、真实 EOS 与基于输出分歧的追加审查。M5 的逐扇区实测把分页容量收益和转置 V 的带宽代价分别量化。M7/M8 比较相同工作量的请求调度、行合批和宽 prefill。独立留出包含两个 GSM8K 工作流的核级 RTL 与既有 N0 组合，完整冷图的资源扫描仍属预测。[冷图验收](docs/experiments/2026-11-29-cold-dag.md) · [页读端](docs/experiments/2026-11-29-paged-reader.md) · [独立留出](docs/experiments/2026-11-29-resource-model.md)

M8 已有四个真实 Worker 在同一 NPU 上跨工作流合批的 RTL 阶段对照。M3/B2 的分页参考能够直接从共享物理帧执行原生 Attention，包含部分页 COW 和迟到写退休。后续通用 B3 应以相同的任务释放时刻、实际消息、算术、数值和安全条件分别比较逐槽与合批，并给出从首个工具事件到下游应用完成的计时。[计算候选](docs/experiments/2026-11-29-four-worker-batch.md) · [分页参考](docs/experiments/2026-11-29-paged-attention.md)

完整 W1 的同策略恢复硬件化将设备 JCT 降低 0.03685%，prefill 占基线 JCT 的 91.82%。QD16/32 的单种子配对使 JCT 降低 0.47676%，实际矩阵权重读取字节数相同。计算主线先验证单 NPU 的跨上下文权重复用与动态内核，再将通过数值与周期核验的候选接入通用 DAG 固件。板级路径分为本机的设计、镜像、退休验证及构建移交，和 VU440 站点的 MIG、STA、同位流实测。M4 的 L3 与 M9 的退出条件仍以实际设备为准。[W1 全流程数据](docs/experiments/2026-11-28-w1-prefill.md)

**核心命题：** 在端侧共享 DDR、有限计算与有限 SRAM 条件下，多 Agent 的动态工作流、上下文驻留、分支执行和异步事件如何共同影响系统性能？如何通过可编程控制、KV 存储虚拟化、事务安全及数据通路协同，优化整个工作流的完成时间，而不只是优化单条推理请求？

本项目以单设备、多逻辑 Agent、单共享模型为主线；允许一个 NPU 以时间复用或批处理方式服务多个逻辑 Agent。首版不要求分布式多设备、视觉大模型、多个独立 NPU 或在硬件内执行 LLM Agent 的自然语言规划。多 Agent 的通信是应用层消息或 token 序列传递，KV 不具有任意语义拼接能力。

**三条研究主线：**

1. 执行面：工作流就绪事件、任务队列、上下文切换、优先级与可取消执行，比较软件和硬件机制。
2. 存储面：可变长上下文、分页共享、写时复制、驻留决策、映射/预取及 DDR 调度。
3. 可靠性面：多对象事务提交、异常隔离、精细粒度回收、复位及迟到响应，确保跨上下文数据正确。

**旗舰创新方向：** 工作流感知的调度与 KV 驻留联合优化，并探索共享前缀感知的 attention/权重数据通路。将软件策略与可并行硬件机制分离，形成可切换、可测量、可替换的架构。

**交付形态：** Python/C++ 工作负载与参考模型 + RISC-V 固件 + 可参数化 RTL IP + VU440 FPGA 原型 + 实验自动化 + 原始证据与报告图表。保留可选的独立 IP 综合目标，以便分析 ASIC 迁移成本；FPGA 实测不直接等同于量产芯片 PPA。

## 1. 现有项目基线与迁移约束

依据 RISK-KV `main` 分支 2026-11-08 协作快照的文档（见参考资料 R0）：

| 维度 | 已有 M1 能力 | M2/M3 必须完成的变化 |
|---|---|---|
| 模型与后端 | 完整 Qwen3-0.6B、28 层、原生 INT8 权重及激活/KV 尺度；PicoRV32 + openTPU | 可变 token 输入、位置、序列长度、动态输出、计算边界及 KV 地址绑定 |
| 执行形态 | 单对象、单在途计算任务、256 token 前缀、双查询、每查询三步续算；构建粒度 4 token | 多对象、异步任务、上下文切换、可变长度及任务图；先支持实测可行的安全边界 |
| 存储 | 2 GiB 逻辑布局，50/100 MHz 计算相关域，DDR 用户域约 192 MHz | 区域重规划、页表、动态分配、可测量内存总预算；保持正确 CDC 与响应退休 |
| 生命周期 | session/epoch/sequence/generation、CQ 消费后提交、清理器、监督隔离 | 分任务/页/上下文退休与发布，避免全局排空成为常态 |
| 实物记录 | 100 批固定双查询复用、10 次对象重建；取消 10 次、可控错误 10 次、受控复位 9 次记录 | 收尾现有验收；建立同条件性能对照与真实多 Agent 负载；确认 MIG 输入、器件速度级及实现条件 |

现有文档显示：冷镜像与工作区模板装载约 1.616 GB（十进制），装载通过 JTAG，约 5778 s 的记录属于主机传输成本；不能直接作为 DDR 性能。M1 的前缀占用 15,138,816 B / 256 token = 59,136 B/token。RELEASE 清理写入约 35.57 MB，RETIRE/RECOVER 写入约 50.71 MB；另有模板读取。这些数值是现有布局推导的流量，不是已测吞吐。

**先冻结 M1：** 将已通过的源码、bit/ltx、DCP、模型、布局、测试、参考输出及开放验收项绑定到不可变提交或标签。新增 `v2-agent`（建议名称）独立开发；不覆盖现有竞赛证据。优先补齐 M1 的复用/重建对照、剩余异常用例和平台资格确认，作为历史基线。现有板级报告的部分实验尚未完成整体验收，不能直接标为全部通过。

## 2. 研究问题、判定指标与目标

| ID | 研究假设 | 必须比较 | 主指标 | 接受/决策规则 |
|---|---|---|---|---|
| H1 | 多 Agent 中存在可复用的有效 token 前缀 | 独立上下文 vs 软件前缀共享 | 前缀 token 命中率、避免的 Prefill token、峰值 KV | 真实 trace 中量化复用机会；零共享负载也必须报告 |
| H2 | 工作流关键路径和工具事件能指导调度 | FCFS/RR、缓存感知与 DAG 感知 | JCT、SLO goodput、NPU 空闲原因 | 在相同 token/任务和资源预算下改善至少一种主指标，且报告公平性 |
| H3 | KV 硬件管理较同能力固件实现有收益 | 软件分页/引用计数 vs 硬件机制（同策略） | CPU cycles、元数据耗时、设备端 JCT、面积 | 以净端到端收益及资源代价决定保留；仅元数据快但 JCT 不变也应记录 |
| H4 | 上下文/前缀感知的数据通路降低流量 | 普通 DMA/attention vs 新机制 | 实际 DDR 字节、访问效率、stall、JCT | 同工作负载、同峰值带宽；计入复制、索引和预取流量 |
| H5 | 局部退休、回收与安全切换降低阻塞 | 全局 drain/整区清理 vs 页级回收 | cancel-to-safe、清理字节、恢复耗时、错误数 | 正确性同等或更强；在途访问未退休时禁止复用 |
| H6 | 执行、存储与计算协同具有组合收益 | 主效应、交互效应及完整设计 | JCT、goodput、Energy/task、资源/吞吐比 | 通过消融区分策略、硬件、计算变化的独立贡献 |

### 2.1 初始工程验收门槛（可根据 DSE 结果修订，修订必须记录）

- P0：真实 Qwen3-0.6B 在板上完成任意合法 token 序列的 prefill、decode、EOS/限长和取消；至少两个独立上下文交替执行，并完成一条包含依赖、分支/汇合和本地工具事件的真实工作流。
- P0：在实测内存预算允许时，支持 4 个逻辑 Agent、至少 2 条独立工作流、4 个驻留上下文；每上下文初始验证目标 512 token（含输出，具体上限由配置决定）。8/16/32 上下文优先在模拟器中探索，不要求全部落在当前板卡。
- P0：相同算术与参考模型逐步校验，功能与协议测试零错误；故障与压力矩阵全部记录并通过设定的安全性条件。发现错误应停止相关性能统计并定位。
- P1：硬件化候选目标：相对强软件基线，预先选定的代表性 trace 上 JCT 改善 ≥15% 或同 SLO 下 goodput 改善 ≥15%；其余工作负载的退化单独披露。H1/H5 等机制可设独立指标（如共享率、回收字节降低）。15% 是研究门槛提案，不是预期实测结论。
- P1：DSE 模型在留出工作负载上的 JCT 中位数相对误差目标 ≤10%，P90 误差 ≤20%；不足则补校准、报告误差并减少外推。
- P2：在资源满足前提下增加批内权重复用、共享前缀 attention 或第二计算引擎，对比单位资源性能；记录 FPGA LUT/FF/BRAM/DSP、时序、能耗。无需为冲击指标牺牲正确性。

## 3. 软件系统与真实工作负载

### 3.1 软件分层

| 层 | 组件 | 具体职责 |
|---|---|---|
| 应用层 | Local multi-agent runtime | Planner、Retriever、Worker、Verifier、Aggregator；离线工具；业务结果与质量评价 |
| Trace 层 | trace recorder / replay / generator | 记录真实调用、动态依赖、token、工具等待、取消、模型身份；支持确定性回放与合成负载 |
| 推理层 | inference engine API | tokenizer/template、prefill/append、decode、sampling、EOS；统一 CPU/GPU/模拟器/FPGA backend |
| 策略层 | RISC-V runtime & scheduler | 请求准入、优先级、工作流策略、驻留/驱逐策略、映射管理（软件基线）、异常恢复 |
| 驱动层 | HAL + driver | SQ/CQ、门铃、共享内存、IRQ/polling、DMA 提交、内存屏障、时钟同步与 PMU |
| 验证层 | independent reference | 独立页表模型、事件调度参考、连续 KV 布局参考、数值与事务检查、错误注入 |

首版主机负责 UI、tokenizer、真实工具及高级工作流逻辑；RISC-V 负责设备侧命令/资源管理与调度策略，FPGA NPU 执行模型前向。应用层工具仍可运行在主机；报告明确系统边界及主机参与程度。第二阶段可选择可运行 RTOS/Linux 的嵌入式主机或更强 RISC-V 核，作为控制面敏感性实验，不将不同 CPU 的优势误归因于硬件 IP。

统一 API（建议 C ABI；Python wrapper 调用同一语义）：

```text
create_context(model_id, isolation_domain, limit) -> ctx_handle
append_tokens(ctx, token_ids[], expected_position) -> task_id
fork_context(parent_ctx, committed_length) -> child_ctx
submit(task_id, ctx, PREFILL|DECODE, max_tokens, priority, deps[], deadline)
notify_event(workflow_id, event_id, generation, status)
cancel(task_id, expected_generation)
poll_completion() / wait_event()
consume_completion(task_id, identity)
release_context(ctx) / query_stats(scope)
```

上下文 ID 是不透明句柄，非 DDR 裸指针；工作流任务与单步计算命令分离；共享 prefix 只允许引用已经提交的长度。模型 ID、量化格式、tokenizer/template、RoPE/position/mask、adapter 等必须匹配。对不同模型、不同历史或不同位置的文本，即使语义相同也不可直接共用 KV。

### 3.2 真实应用负载套件

| Workload | 工作流拓扑 | 实现与数据 | 测量意义 |
|---|---|---|---|
| W1 工业文档故障诊断 | Planner → Retriever → 并行 2~4 个分析 Agent → Verifier → 汇总 | 本地设备手册、固定测试故障、可验证引用及离线检索工具 | 公共资料前缀、工具等待、fork/join、长尾 |
| W2 本地代码/日志审查 | 分解 → 独立检查 → 动态复查 → 汇合 | 小型公开代码/日志、确定性 grep/规则检查、固定答案标注 | 不规则 DAG、短任务、动态生成依赖、共享度较低 |
| W3 候选答案与投票 | 公共任务 → N 路独立生成 → 校验器选择 | 可确定性验证的数学/结构化问答/约束任务；满足约束时取消其余分支 | 分支共享、早停、取消与回收开销 |
| W4 多会话混合负载 | 多条 W1/W2/W3 并发进入 | 不同资料、长短上下文、不同优先级 | 容量压力、跨任务公平性、饥饿、带宽竞争 |
| W5 低共享/对抗性压力 | 互不相关提示、热冷混合、随机工具等待与取消 | 合成可控 trace；不代替真实任务 | 揭示负优化、碎片、失效和最坏情况 |
| W6 FPGA 资源选型 | 两个独立 Worker 读取器件实测结果并交给 Reducer | 相同 VU440 布线和真实八-token prefill，分别给定 80,000 和 140,000 个 LUT 的区域预算 | 复核模型能否在资源约束内选出最快设计，验证较长工具消息和相同运行时对新负载的支持 |

建议 W1 作为板级展示主线，W2/W3 作为研究对照。资料、Prompt、工具版本、问题集、预期答案、许可证和哈希一并冻结。每类真实任务起步采集 30 条不同输入（建议 50+），不以同一输入重复数十次冒充独立样本。小模型若无法稳定自行规划或调用工具，则使用确定性工作流编排加真实模型前向，清楚标记为受控 Agent 工作流；较大模型生成的 trace 可以用于性能重放，不能宣称该大模型已经在板上运行。

### 3.3 三类测试模式必须同时存在

1. **真实闭环（Native）**：工具返回和模型生成决定后续节点。测业务成功率、错误率、格式遵从、引用正确性、端到端 JCT。固定采样配置（优先 greedy）、随机种子、模型及任务集；不同策略若改变结果，单独报告质量差异。
2. **固定工作量回放（Replay）**：冻结真实运行得到的 token 序列、依赖、取消触发条件、工具服务时间；各方案使用相同输入和 token 预算。节点的 release time 由前驱完成和事件决定，而非冻结原系统的所有绝对完成时间。通过 teacher-forced token 序列或真实相同 token 计算，禁止用零计算模拟为实物推理。
3. **合成压力（Synthetic）**：独立控制共享比例、图拓扑、上下文长度、到达间隔、工具时间及失败率，寻找机制边界。区分 open-loop 外部到达与 closed-loop 固定并发；过载测试记录拒绝、超时和积压。

### 3.4 Workload trace 格式（JSONL 提案）

```json
{"schema":"agenttrace.v1","run_id":"W1-0001","workflow_id":"w0","node_id":"n1","agent_role":"worker","ctx_id":"c1","model_id":"qwen3-0.6b@hash","event":"LLM_CALL","parents":["n0"],"token_ref":"sha256:...","prompt_tokens":512,"output_tokens":32,"shared_prefix_tokens":256,"priority":1,"arrival_ns":0,"tool_delay_ns":0,"seed":7}
```

实际 trace 还要包含依赖释放事件、工具开始/结束、消息字节数、采样参数、取消原因与触发时刻、模型 token ID 引用、绝对时间基准、初始 KV 状态、隔离域、结果质量以及 trace digest。保留真实 token 序列或可校验引用；不能只记录长度就宣称重放了真实 prefix 命中。记录应用 DAG 与硬件 command/task trace 两套 ID 映射。

报告 workload 分布：每 workflow 节点数、并行宽度、关键路径长度、依赖类型、工具延迟 CDF、prompt/output/context token CDF、prefix 共享率、reuse distance、并发/到达分布、取消率及活跃/驻留时长。计算共享率时按照严格的实际 token 前缀，而非文本相似度。

## 4. 目标 SoC 架构

```mermaid
flowchart TB
  APP[Local Agent Runtime / Tool Engine] -->|token · DAG · events| DRV[Runtime API / Driver]
  DRV <-->|SQ / CQ / IRQ| CPU[RISC-V Control Plane]
  CPU -->|policy · commands| AEC[Agent Execution Controller]
  AEC <-->|handles · ownership · retire| KMMU[KV Memory Management Unit]
  AEC -->|context · dispatch| NPU[NPU Backend + Context Adapter]
  KMMU -->|translation · descriptors| DMA[Context-aware DMA / Prefetch]
  KMMU -->|block maps| NPU
  NPU <-->|weights · KV · workspace| FAB[AXI Fabric + QoS + PMU]
  DMA <-->|copy · gather · scrub| FAB
  FAB <--> DDR[DDR: weights / KV pool / workspace / queues]
  PMU[Timestamp / Event Trace / Fault Monitor] -.-> AEC
  PMU -.-> KMMU
  PMU -.-> FAB
```

图为逻辑设计；实际 RTL 框图须从确定的接口、时钟域、状态所有者与 data/control 流生成。保持模块可独立合成和特性可旁路，避免一个 feature 打开必须更换全部 RTL。优先复用已有 NPU、平台桥、时钟复位、监督器和成熟 DMA/AXI IP；对 IP 依赖锁定版本和许可证。

### 4.1 Agent Execution Controller（AEC）

**责任：** 命令接收与身份冻结、任务状态表、就绪队列、依赖/事件检测、上下文选择、任务分发、完成队列、取消与退休协调。软件提供 DAG 和策略，不要求硬件解析自然语言或任意动态程序。

初始规模（DSE 参数）：contexts=4/8/16，task descriptors=16/32/64/128，SQ/CQ=16/32/64，优先级=4；实际实物先小规模。参数是逻辑配置，不代表每项均能在现有 FPGA 同时满足。

任务状态：`FREE → WAIT_DEP → READY → ISSUED → RUNNING → DRAINING → COMPLETE_PENDING → COMMITTED`；异常路径 `CANCEL_PENDING / FAILED / QUARANTINED`。工具等待可表示为 `WAIT_EVENT`；等待工具时不占 NPU 执行槽，但可能保留 KV。任务与上下文生命周期独立。所有状态迁移有唯一所有者及原因码。

硬件依赖机制先实现有界 dependency counter、event ID+generation、就绪 FIFO、优先级/RR 和软件 bypass。动态 DAG 修改、复杂 critical-path 预测、淘汰决策由固件处理。实现 per-context scoreboard；不同上下文可在队列中同时存在。按端口真实支持程度逐步增加计算并行，初始可以是单 NPU 串行执行，不将多上下文驻留等同于多 NPU 并行。

**调度策略比较：** FCFS、RR、shortest remaining work（使用合法估计）、critical-path-aware、cache-aware、deadline/slack-aware、联合策略。建议优先级包含剩余路径收益、避免重复 prefill 的估计收益、截止期紧迫度、预取/切换代价、老化项；所有权重记录并在训练/校准集上调整，测试集冻结。Oracle 仅作为离线理论上界，不能当可部署策略。

### 4.2 KMMU：动态 KV 存储管理

核心结构：Context Table、Block Map Table、Physical Block Metadata、Free List、Refcount、Generation/Owner/Domain、Pending Write/Read Tracking、可选 Block TLB。

逻辑地址：`{context_id, layer_id, K_or_V, token_block, token_offset, head, dim}`。以 token block 为逻辑页组，每组包含各层 K/V 及量化尺度；在物理布局上可以是每层独立连续片段或页组内分层排列。映射输出 DMA 可用的对齐物理地址/长度，并支持可突发访问。页组分配方式必须与 openTPU 的实际寻址、张量布局和 burst 对齐一致。

推荐扫 block_tokens = 4/8/16/32/64；起点 16 token。单纯数据容量（Qwen3-0.6B 原生 INT8 KV 布局，现有 M1 观察值）为：

```text
KV_base = 2 × 28 layers × 8 KV heads × 128 head_dim × 1 B = 57,344 B/token
KV_native = 59,136 B/token（M1 的 K/V + 尺度等布局；具体按生成器核算）
16-token block group = 946,176 B = 924 KiB（未计新页表和额外对齐）
```

示例：单上下文 2048 token 占 115.5 MiB；4 个独立上下文占 462 MiB。若四者共享精确一致的 1024 token 前缀，各有 1024 私有 token，则理论占 288.75 MiB，减少 37.5%。这是容量推导，不代表实际 DDR 流量或端到端加速。

**必须先执行容量审计：** 分别统计模型权重、程序、激活、工作区、只读恢复模板、SQ/CQ/页表、KV pool、对齐/保留和 host window，产生 `memory_map.json` 与区间无重叠检查。2 GiB 逻辑空间不是可用 KV 容量；不得简单用镜像文件长度推导物理连续空闲区。软件配置与 RTL 布局使用同一生成源。建议模型/工作区不变时先用小上下文验证分页，再扩容量或重规划镜像。

**分配与共享：**

- 写入使用独占、预留、未发布页；成功提交后才推进逻辑有效长度。完整 sealed 页允许共享；尾部未满页优先做私有复制或细粒度 COW，不能直接修改共享页。
- 软件负责精确 token 前缀索引（radix/hash + token 校验/可信完整身份），硬件负责页映射、引用计数、权限、地址生成、分配与回收执行。硬件先支持软件提供已验证的共享句柄，避免第一版将 radix tree 全部 RTL 化。
- 引用计数更新必须原子；同时发生 fork/release/cancel/evict 时，保证所有权与计数一致。处理满表、计数上溢、代际耗尽、重复释放及页表访问越界。
- 驻留策略先在软件实现 LRU、FIFO、reuse-distance 或 workflow-aware（参照 KVFlow 思路）。驻留是保留或丢弃可重算 KV；若设备只有一个 DDR 层级，不虚构 HBM↔DDR swap。片上 SRAM 或真实第二层存储存在时才测试跨层预取/迁移。
- 地址转换实现两种可比较路径：A）固件生成 block descriptor / 物理段表，NPU 或 DMA 直接执行；B）硬件 KMMU lookup/小 TLB/自动 segment walker。保持数据布局、策略与 NPU 算术相同。先测 lookup stall，再决定是否做 TLB 与并行端口。

### 4.3 NPU 动态执行适配与激进数据通路

**先完成 NPU 可编程性审计：** 静态程序中哪些地址、位置、序列长度、token 数、attention mask、工作区和累加状态被编译固定？现有 4-token build、双查询与固定尾部如何解耦？列出每项所需的程序/指令/寄存器/RTL 改动，建立 golden program test。仅在地址层增加 KMMU 而后端仍只能读取固定 KV 地址，不构成真正动态分页。

- N0：保留原生数值、连续地址与当前算术，支持可变输入、位置、单上下文完整生成；先实现安全上下文切换。
- N1：实现 segmented gather/scatter 适配；作为功能过渡及对照，计入 staging SRAM/DDR 副本、复制延迟和流量。
- N2：实现直接分页 attention（按层/块访存），避免不必要的连续化；验证不同页顺序、尾页、mask、数值误差和 DDR burst 效率。
- N3（激进）：多上下文 decode 分组，尝试一次加载权重服务多个 token；记录批形成等待、weights bytes/token、有效 MAC 利用率、带宽、尾延迟。
- N4（激进）：共享前缀感知 attention，跨查询复用共同 KV 读取或 tile。若对 prefix 与 private suffix 分段计算 softmax，必须使用正确的全局归一化/在线 softmax 合并；比较独立计算、共享存储但独立读取、共享读取/计算优化三种情况。验证量化及累加顺序变化。
- N5（远期）：第二执行 lane、prefill/decode 分工、KV 量化 INT4/INT8、可编程 vector/attention engine、SRAM 分层。改变算术精度的实验独立开展，并报告质量与硬件成本，不混入主线公平性能对照。

**切换粒度：** 优先选择 NPU 已验证可停止并退休的命令或 token/chunk 边界；若现有程序只能四 token 或整段执行，则如实测量并逐步细化。层级/算子级抢占属于 P2，需要保存/恢复指令 PC、流水/累加器、scratchpad 与未完成事务，不能简单在任意周期拉 reset。分别测 context switch、abort acknowledgment 和 cancel-to-safe。

### 4.4 AC-DMA、互联与 DDR

复用现有 AXI 桥/MIG；参考 PULP iDMA 的 frontend/midend/backend 分层（R8）。前端处理 context/operation/priority；中间层展开页段、二维/分层搬运和 burst 切分；后端发起 AXI 读写并追踪 ID、长度、响应与错误。

必要功能：4 KiB 边界约束、burst 长度与对齐、AXI outstanding scoreboard、读写独立背压、跨时钟 CDC、per-client admission/仲裁、统计和取消后的退休。已接收事务不得因 CPU reset 被忘记。读退休基于最后一个返回 beat，写退休基于匹配响应及平台合同规定的可见性；必须确认下游缓存/桥接器的语义，不能单凭 AW/W 握手认定完成。

资源类别至少区分 weights、KV read、KV write、activation/workspace、metadata、copy/prefetch/scrub、host；支持按类别/上下文计数。AXI burst 从 4/8/16/32/64 beats 等合法值选择；outstanding 1/2/4/8/16/32（以实际端口能力为上限）；数据宽度与时钟以平台为准。可比较 RR、静态优先级、WRR、期限感知、读写分队列；清理/预取不应饿死正常推理，也不能无限饿死低优先级任务。

**硬件预取候选：** 根据就绪/即将激活 context 和软件提供的块列表预取 block metadata 或 KV 到真实片上缓冲；允许撤销尚未发出的预取，已发事务正常退休。统计 useful/polluting/late prefetch、预取占用带宽及需求读延迟。若没有足够 SRAM 或预取无法覆盖等待，则保留简单方案。

### 4.5 提交、取消、回收与隔离合同

继承 M1 四个边界，扩大到多任务：**接受身份 → 存储可见性/计算退休 → CQ 可见 → 合法消费与逻辑提交。**

```text
identity = {session, epoch, workflow_id, context_id, generation, task_id, sequence}
```

- SQ descriptor 发布前写完参数并进行适当内存排序；门铃不能先于 descriptor 可见。设备接收后冻结字段；CQ 有效且未消费时内容稳定。多条 CQ 允许按身份匹配，禁止旧 epoch/generation 的完成推进新上下文。消费后对成功任务原子发布有效 KV 长度/页映射。生产者与消费者的指针、相位位、索引所有权和跨域规则必须有接口合同。
- 相同上下文上的追加命令按提交依赖有序；其他上下文可以独立运行。CQ 积压不能无界占用所有资源；设计 per-context credits / admission 与超时处理。对比 IRQ/polling/批量消费的成本；若试验设备自动提交方案，作为独立语义变体验证，不默认取消原有 ACK 合同。
- 取消只改变逻辑执行资格，不意味着已经发出的 AXI 事务消失。禁止失败任务增加已提交长度；未发布的私有写区不得被其他上下文读取。完成发布之后的 cancel 按明确定义拒绝或新操作处理；取消/错误/完成同沿优先级固定并测试。
- 页可重新分配的必要条件：引用计数为零、无有效读取 pin、所有关联写/读事务已退休、未发布数据处理完成、必要的 cache invalidate/fence/清理完成。复位保持或隔离未退休责任；永久失联不得让旧页重新分配。实现分上下文或分页的回收，不要求每次正常结束全系统 drain。
- 先保留整区清理基线，再探索 dirty range 清理、generation-tagged valid length + lazy scrub、后台 scrub。仅在验证未初始化数据永不被访问、预定威胁模型允许、跨隔离域数据不会泄露时复用不清零页。安全隔离与容量利用是独立评价维度。

### 4.6 寄存器/描述符及性能监控合同

建议独立生成 `csr.yaml` / `abi.yaml`，包含版本、对齐、字段宽度、复位值、访问权限、时钟域、W1C/RO/RW、保留位、结构大小、错误码及内存序。SQ/CQ descriptor 可从 64/128 B 对齐起步；具体尺寸由字段和总线推导。关键寄存器：ID/version、capabilities、SQ/CQ base/depth/head/tail、doorbell、IRQ mask/status、fault identity、global/context status、timestamp、counter snapshot、reset/quarantine status。

PMU 应可 snapshot、清零、溢出标记、按 run_id/context 分组；跨域计数采用合法同步/握手和时钟换算，不把不同时钟域快照当作同一时刻。支持低开销计数器常开、详细事件 trace 可开关；计数器本身的面积与性能开销也纳入实验。

## 5. 四级实验平台及建模方法

| Level | 工具/产物 | 目的 | 必须标注 |
|---|---|---|---|
| L0 功能参考 | Python/NumPy/C++、独立连续 KV 布局参考、真实 Agent trace | 任务图、cache policy、数值、页表、状态机正确性 | 功能模型，不是硬件性能 |
| L1 性能模型 | 离散事件模拟器（Python/SimPy 或 C++），可接 DRAM 模型 | 大规模 DSE，工作流/存储/计算排队、反事实上界 | 模拟、参数来源及校准误差 |
| L2 RTL 周期验证 | Verilator + cocotb 或已有 Questa；必要时 formal/SVA | 精确协议周期、backpressure、故障、真实 NPU 片段或完整模型 | RTL 实测周期，仿真频率假设 |
| L3 FPGA | Vivado、同 NPU/DDR 平台、计数器/ILA、板级日志 | 完整模型、真实应用、性能与物理资源 | 位流身份、实际时钟、设备边界、实物证据 |

性能模型不能只设置 `hardware_speedup=2` 来比较。实现模型服务时间表 `service(op, new_tokens, context_len, batch, layout, backend)`、可争用 DDR server、CPU 控制服务队列、DMA server、NPU execution slots、事件依赖与 cache residency。模型支持不同阶段重叠和排队；记录每项输入是实测、RTL 周期、解析上界或假设。

校准方法：先对单独 NPU、DMA、KV 管理 microbench 校准，随后用独立的混合负载核对 JCT/DDR bytes/stall；按不同上下文长度、batch、并发、操作类型分层留出测试，不用测试结论反向拟合。对于尚未实现的功能，报告参数敏感性区间或 oracle，不将预测等同于 L3。

## 6. 瓶颈定位 PRD（先 profile 再决定 RTL）

### 6.1 建立端到端时间线

每条 workflow 记录：外部到达、依赖就绪、软件排队、descriptor 入队、硬件接收、NPU dispatch/start/end、DMA 开始/结束、AXI 退休、CQ 发布/消费、tool start/end、首 token、每 token 输出、最终结果、取消和页回收。所有节点用统一 workflow/task/context/sequence 关联。

拆分单任务的 wall time 为依赖等待、就绪队列、控制管理、计算执行、存储阻塞、完成消费和工具服务；重叠区间使用时间线或 mutually-exclusive stall reason 分类。工作流 JCT 取整体墙钟，并计算 DAG 的观测关键路径及资源等待，不把并行 Agent 的耗时相加当作 JCT。

记录三个时间边界：① 应用端含 tokenizer/工具/host 传输；② 设备从命令接收到最终结果可消费；③ NPU 核心计算。冷模型装载与 warm steady-state 分开，JTAG 读回/完整数值 dump 走独立 correctness run；性能 run 保留必要的输出/hash/计数器，不能用 JTAG 慢速全量读回来推断 NPU 性能。

### 6.2 硬件 Microbench

| ID | 测试 | 控制变量 | 必记数据/判断 |
|---|---|---|---|
| MB01 | DDR 顺序读/写/混合、随机跨块 | burst、outstanding、地址跨度、读写比、访问对齐 | 真实 bytes/s、p50/p95 请求延迟、burst 效率、在途占用、饱和点 |
| MB02 | 完整 NPU prefill / decode 单上下文 | 新 token、历史长度、batch、精度、布局 | cycles、MAC 有效利用、weights/KV/activation bytes、stall |
| MB03 | 单独 metadata 操作 | ctx/block 数、页命中、fork/free 比例 | SW cycles/op、RTL cycles/op、lookup stall、queue depth |
| MB04 | 动态切换 | 上下文数、可安全暂停粒度、workspace 大小 | dispatch-to-resume、保存/恢复字节、切换时间 |
| MB05 | 清理与取消 | 全区/局部、dirty bytes、outstanding、取消时点 | cancel-to-CQ、cancel-to-safe、清理读写、失败/恢复、旁路任务 stall |
| MB06 | DMA gather/scatter/预取 | 页大小、随机性、预取距离、带宽占用 | copy bytes、useful prefetch、late/polluting、需求读延迟 |
| MB07 | 队列与中断 | queue depth、polling/IRQ/batch、CPU 时钟 | submit/consume cycles、P95 queue wait、IRQ 数、CPU 利用率 |
| MB08 | 多上下文、混合 prefill/decode | 并发、调度、内存预算、到达率 | JCT/TTFT/TPOT/goodput、DDR 与 NPU utilization、公平性 |

### 6.3 Roofline 与 Amdahl 推导

以**同一任务实际 MAC/FLOP 口径**计算算术强度 `AI = ops / measured_DRAM_bytes`；`P_bound = min(P_peak, B_sustained × AI)`，`T_compute ≥ ops/P_peak`，`T_mem ≥ bytes/B_sustained`。持续带宽来自 MB01 相近读写/地址模式，不能只用 AXI 位宽×频率作为实际 DDR 带宽。对每个 prefill/decode/context length 绘制点，区分 NPU 吞吐、DDR 受限及控制/空闲导致的 roofline 下方损失。

Amdahl：若管理占比为 f、局部加速 s，且其余不变、没有重叠与新开销，则理论总加速为 `1/((1-f)+f/s)`。例如 f=2%，即使管理无限快，单独上限约 1.0204×。若预取/调度/共享能够改变关键路径、计算量或 DDR 流量，则重新测量系统而不是套用同一 f。

### 6.4 诊断树与反事实实验

| 实测特征 | 下一步实验 | 可能设计动作 |
|---|---|---|
| NPU idle 但存在 READY 任务 | 核对 queue wait、CPU cycles、CQ 满、依赖错误；模拟零控制开销 | 批量 SQ/CQ、硬件 ready/event、减少门铃/IRQ |
| NPU busy 且 AXI R wait 高 | 对比 DDR 真实带宽、outstanding、访问局部性、读写竞争；扫带宽和 burst | DMA、prefetch、布局、QoS、共享读 |
| DDR 带宽低但请求延迟高 | 检查在途数、burst 碎片、桥/CDC 背压、随机地址；不能直接判定 DDR 饱和 | 增加在途、合并 burst、页布局与桥接优化 |
| NPU busy 且计算利用率低 | 检查数据供给、有效 MAC、padding、流水间隙与算子剖面 | 改计算调度、tile、batch/权重复用 |
| KV 容量满、驱逐/重建频繁 | 分析 prefix hit、reuse distance、有效页/碎片、驱逐原因；扫容量 | 分页共享、驻留策略、量化、精确预算 |
| 工具等待占关键路径，算力空闲 | 检查是否还有可执行其他任务；用固定延迟和零工具延迟两组 | event-driven 调度；没有并行机会则优先工具优化 |
| cancel 导致全系统阻塞 | 按页/任务统计未退休责任与 scrub 流量 | 局部隔离、dirty 清理、后台回收 |
| 页映射耗时上升/不规则读退化 | 对比 SW descriptor、硬件 lookup、TLB 及 staging | 选择直接分页或局部连续化；考虑放弃昂贵机制 |
| 吞吐提高但 P99 变差 | 区分 batch 形成等待、饥饿、KV eviction、队列积压 | deadline/slack、admission、aging、限制 batch |

反事实模拟至少包含理想零管理开销、无限 KV 容量、理想 DDR 带宽、零切换、零工具延迟、oracle 驻留、oracle DAG 调度；一次替换一个条件，报告潜在上界与互相重叠的收益。只有对应实物/RTL 证据才能作为实际改进。

## 7. Baseline 与消融实验（核心）

### 7.1 比较对象

| 组 | 执行/管理 | KV 与存储 | 用途 |
|---|---|---|---|
| B0 | 冻结 M1 固定负载 | 固定前缀与整区清理 | 历史复现；仅在共同支持的负载上对比 |
| B1 | RISC-V 软件 FCFS/RR + 同 NPU | 独立连续 KV、无跨请求共享 | 功能基线、量化共享潜力 |
| B2 | RISC-V 软件调度 | 软件分页+精确 prefix reuse+COW，NPU 使用同一页布局/段描述符 | 证明已有软件技术收益 |
| B3 | **强软件基线**：相同 DAG/cache-aware policy、异步工具事件、局部回收 | 软件维护 metadata/refcount，使用相同 DMA、NPU 与数值路径 | 隔离硬件化本身的收益 |
| B4 | B3 + AEC 硬件就绪/队列/事件 | KV 管理仍由软件 | AEC 的独立收益 |
| B5 | B3 + KMMU 硬件映射/引用/分配 | 调度仍由软件 | KMMU 的独立收益 |
| B6 | AEC + KMMU 联合；与 B3 相同 policy | 普通 DMA/存储机制 | 管理硬件联合收益 |
| B7 | B6 + AC-DMA/预取/仲裁 | 同算术、相同 KV 预算 | 数据通路优化收益 |
| B8 | B7 + 共享前缀 attention/权重复用 | 数值校验、对齐工作量 | 旗舰设计，另测计算数据通路贡献 |

B3 是最重要的对照；不能用 B1→B8 的总提升证明 KMMU 本身有价值。B3 应使用高效 C 固件、批量操作、可行的缓存/IRQ 机制，并使用与 B6 同能力的安全语义和 KV 页格式；若当前 NPU 无法实现某个组合，标为不可执行并记录差异。可以在 host/GPU 上运行 vLLM/SGLang 等作为外部参考验证 trace 行为，不直接将 GPU 对 FPGA 的吞吐比解释为架构加速。

### 7.2 机制消融（可切换 feature）

| Exp ID | 固定条件与变化 | 主指标 | 可证实的结论 |
|---|---|---|---|
| A01 | B1 vs B2，固定调度/执行/容量；连续独立 vs 分页无共享 vs 分页共享 | peak KV、prefill tokens、JCT、碎片 | 分页及共享各自贡献 |
| A02 | B2 同布局；FCFS/RR/LRU vs DAG policy vs cache-aware vs 联合 | JCT、critical-path delay、eviction/rebuild、公平性 | 软件策略价值 |
| A03 | B3 vs B4，完全同策略 | CPU cycles、就绪/提交开销、JCT | AEC 机制收益 |
| A04 | B3 vs B5，完全同策略/页/数据路径 | alloc/free/translate cycles、DDR meta bytes、JCT | KMMU 机制收益 |
| A05 | B3、B4、B5、B6 组成 2×2 因子设计 | JCT、控制时间、面积 | AEC/KMMU 主效应及交互 |
| A06 | B6 vs B7，逐项开启 outstanding/仲裁/预取 | DDR bytes、stall、goodput、tail latency | 访存机制的收益/代价 |
| A07 | 全区清理、dirty range、lazy scrub（同安全合同） | cancel-to-safe、清理 bytes、旁路任务等待、故障正确性 | 退休驱动细粒度回收 |
| A08 | chunk/token 调度粒度，切换 on/off；同工作量 | switch cost、tool overlap、JCT、P99 | 细粒度切换的真实收益 |
| A09 | SW 段描述符 / staging / HW translation / direct paged attention | bytes、lookup stall、attention cycles | 动态布局数据通路代价 |
| A10 | B7 vs N3 / N4 / N3+N4；batch cap 固定对照，再扫 cap | weights/KV bytes/token、NPU util、JCT、质量 | 共享读和权重复用各自价值 |
| A11 | 完整设计逐个关闭 feature；重复 A05 关键点 | 交互、P99、goodput、资源 | 完整系统各部分贡献 |
| A12 | 固定机制，换低共享/工具长等待/不同模型或容量（另立配置） | 退化、敏感性、质量 | 适用边界与可迁移性 |

因子效应可以在固定工作量的 JCT 上计算：`interaction = JCT11 - JCT10 - JCT01 + JCT00`；符号结合“JCT 越小越好”解释，同时报告置信区间与实际四个组数据。不要只展示总加速的乘积。

### 7.3 公平性约束

固定 model/weights/precision/tokenizer、输入 token 和目标 token 序列、工具事件及依赖语义、工作负载到达、cache 初态、模型和 KV 容量、NPU 计算配置、DDR 时钟/带宽、CPU 频率、host 路径和输出检查策略。用相同 seed 配对实验；区分 cold/warm run。

RTL feature 有旁路模式时优先同一 bitstream 进行周期对照；若不同实现造成 Fmax 或 DDR 频率差异，分别给出等频比较与各自布线后可运行频率下的比较。资源开销以独立综合/实现和实际整机结果核对，报告新增面积和带宽预算。不能以缩减参考功能、减少输出 token 或改用更小模型制造性能优势。

## 8. DSE 实验矩阵与运行预算

| 维度 | 探索取值（建议） | 主线用途 |
|---|---|---|
| 逻辑 Agent 数 | 1/2/4/8/16/32 | 1 为低并发对照，8+ 先 L1 |
| 并发工作流 | 1/2/4/8/16 | 准入和队列饱和 |
| Prompt/context | 128/256/512/1024/2048/4096 token | 长度敏感性，超过实物容量用 L1 |
| 输出长度 | 8/32/64/128 token | 固定 replay 与真实 EOS 分开 |
| 可共享前缀占比 | 0/25/50/75/90% | 合成敏感性；真实分布另报 |
| DAG 类型 | chain、fork-join、tree、动态分支、混合 | 依赖与并发宽度 |
| 工具时间 | 0、0.1×、1×、10× 典型 LLM 调用时延 | 实测工具分布为基准；绝对时间也保留 |
| KV 预算 | 0.5×/1×/2× 参考工作集；换算实际 MiB | 容量/驱逐边界，板级受真实空闲限制 |
| token/page | 4/8/16/32/64 | 碎片、映射、burst |
| DDR sustained BW | 0.5×/1×/1.5×/2× 校准值 | 主要 L1 模拟；L3 只测合法实物频率/节流 |
| outstanding/burst | 1/2/4/8/16/32；合法 4~64 beat | MB01/MB06/AXI 审查 |
| 取消率 | 0/5/10/25/50% | 业务早停及异常，不混淆 |
| offered load | 0.25/0.5/0.75/0.9/1.0/1.1× 基线饱和率 | saturation curve，记录实际到达率 |
| cache warmness | cold、warm、混合热点/冷点 | 不混用统计 |

避免全参数笛卡尔积。执行顺序：① 单参数/微基准定位瓶颈；② 对真实 trace 的代表场景做小型全因子（AEC/KMMU 2×2）；③ 对高影响的 4~6 个参数做分层/部分因子采样，保留边界与负收益点；④ 用 Pareto 规则选 3~5 个候选；⑤ L2/L3 复现关键点及低共享/故障边界。每个实验 run 都必须有唯一 manifest。

统计建议：L1 每配置多个独立 seed 和足够多独立 workflow 样本（P99 至少建议千级，并报告区间）；L3 每个主要对照起步 30 次配对 workload 运行，随机化/交错执行顺序；独立 workload 数与重复次数分别记录。板上长尾样本不足时优先报告 P50/P95、最大值和样本数，不将少量样本 P99 当稳定结论。用 paired bootstrap 或按 workflow/run 聚类的 bootstrap 给出 95% CI，保留原始分布而不是只报最优值。性能实验前固定 warmup、测量窗口、超时与 SLO，不丢弃失败/拒绝；另报成功样本延迟与失败率。

## 9. 数据采集、性能计数器与报告指标字典

### 9.1 主指标（结果层）

| 指标 | 定义/口径 | 数据来源 |
|---|---|---|
| JCT / E2E latency | workflow 最终结果完成 − 外部到达；含工具与依赖 | 应用 trace |
| Device service time | 设备接收至结果可消费；另记消费与提交时刻 | 设备事件 |
| TTFT | LLM 调用提交至首个输出 token；分别记录 host/device | token 事件 |
| TPOT / ITL | 首 token 后每 token 间隔及均值/分布；TPOT 分母为 N−1 | token 事件 |
| Goodput | 测量窗口内成功且满足既定 SLO 的 workflow 数 / 秒 | workflow records |
| Throughput | 成功 workflow/s、输出 tokens/s，分别计；区分 total/accepted | trace |
| Peak KV | 物理分配峰值、有效 payload 峰值、共享节省、碎片/metadata | KMMU/allocator |
| Prefix hit | 复用 prompt token / eligible prompt tokens（同时报告全部 prompt token 口径）；request hit 单独 | cache events |
| Prefill avoided | 相同 replay 负载相对无复用基线少计算的 token 数；计入重算 | NPU/task records |
| Cancel-to-safe | cancel 接收到目标资源可合法复用的时间；与 cancel-to-CQ 分开 | retire/reclaim events |
| Fairness | per-class/agent slowdown 或吞吐分布、饥饿次数；可加 Jain 指数（明确对象） | workflow/queue |
| Quality | 完成率、正确率、引用准确率、结构合法率、取消结果正确性 | 闭环任务评价 |
| Energy/task | 能量积分 / 成功任务数，同时报告失败消耗及测量边界 | 板卡/外部功率计 |

### 9.2 PMU 必备计数器

| 单元 | Counters（建议 64-bit 或明确扩展与溢出） |
|---|---|
| RISC-V/driver | cycle/instret（核实际支持时启用）、busy/idle cycles、submit/consume/alloc/free/schedule cycles、MMIO 次数、IRQ/poll 次数、批大小 |
| AEC | task accepted/issued/completed/cancelled/failed、ready/wait_dep/wait_event cycles、queue occupancy histogram、SQ full/CQ full、context switch count/cycles、dispatch stall reason |
| KMMU | alloc/free/fork/COW/evict 次数与延迟、live/peak pages、refcount updates、TLB hit/miss、lookup stall、metadata accesses、page fault/denied、fragmentation、recompute tokens |
| NPU | prefill/decode cycles、active/idle、MAC valid/peak 或可观测 proxy、per-layer cycles、input/output starvation、workspace stall、weight/KV/activation request bytes |
| AXI/DMA | AR/AW/W/R/B handshake、R/W 有效字节（写 strobe；物理 beat bytes 与有效 payload 分开）、burst length histogram、outstanding histogram、各通道 stall、请求到退休 latency、per-client bytes、错误、prefetch issued/useful/late/wasted |
| 回收/监督 | pending read/write、retire barriers、dirty bytes、scrub/copy read/write bytes、cancel-to-CQ、cancel-to-safe、flush wait、timeout/quarantine、stale response |
| 平台 | 各域时钟、DDR 校准/错误、reset reason、采样时间；若 MIG 无真实 DRAM 命令级 PMU，标注 AXI 侧测量边界，不把 AXI payload 等同于 DRAM 内部流量 |

每个 counter 定义：名称、单位、位宽、时钟域、触发条件、scope、reset/snapshot/overflow 语义、是否允许重叠。NPU utilization 至少区分 `active cycles/window cycles` 与 `valid ops / peak ops during window`；两者不能互换。DDR 理论峰值、实际持续带宽、AXI 有效 payload 分开。

功耗：优先读取可靠板载传感器或外部仪器记录时间戳、采样频率、测量 rail；可报告整板总能量和明确基准下的动态能量。Vivado 功耗估计与实测分表，说明活动率和条件。若无可靠仪器，报告估计/代理指标，Energy/task 暂不可实测。

### 9.3 每次实验必须持久化的文件

```text
runs/<run_id>/
  manifest.yaml            # 唯一实验配置与环境，创建后不可静默修改
  status.json              # pass/fail/timeout、失败阶段、退出码
  workload.jsonl           # 实际或合成 trace，含 trace hash
  events.jsonl.zst         # 全链路事件（含时间基准与时钟域）
  workflow_metrics.csv     # 每条 workflow 一行，含失败与质量
  task_metrics.csv         # 每个 LLM/工具/硬件 task 一行
  token_metrics.csv        # TTFT/ITL 所需原始 token 事件或引用
  pmu.csv                  # counter delta/snapshot，scope 与单位
  memory_stats.csv         # 分配/有效长度/共享/碎片/驱逐/回收
  correctness.json         # golden hash、数值误差、首个差异、测试结论
  power.csv                # 若可测，原始采样及边界
  logs/                    # stdout/stderr/RTL/board 原始日志
  reports/                 # synth/impl/timing/CDC/DRC 等
  summary.json             # 自动生成的统计、样本数、CI、派生指标
  sha256sums.txt           # 对归档原件生成校验摘要
```

manifest 例（值仅为建议，不是已测配置）：

```yaml
schema: risk_agent.run.v1
experiment: A05
variant: B6
level: L3
run_id: W1-A05-B6-s007-r01
seed: 7
workload: {id: W1, trace_sha256: REQUIRED, replay: true, warm: false}
model: {id: Qwen3-0.6B, weights_sha256: REQUIRED, kv_format: native_int8, tokenizer_sha256: REQUIRED}
features: {aec: true, kmmu: true, sharing: true, policy: joint, dma_prefetch: false, prefix_attention: false}
limits: {contexts: 4, workflows: 2, block_tokens: 16, max_context_tokens: 512, kv_budget_bytes: REQUIRED}
platform: {backend: vu440, device: REQUIRED, core_hz: REQUIRED, npu_hz: REQUIRED, ddr_user_hz: REQUIRED}
identity: {git_commit: REQUIRED, config_sha256: REQUIRED, bit_sha256: REQUIRED, firmware_sha256: REQUIRED, program_sha256: REQUIRED}
protocol: {version: REQUIRED, timing_boundary: device_and_e2e, dump_mode: counters_and_output}
measurement: {warmup: REQUIRED, sample_count: REQUIRED, slo_ms: REQUIRED, timeout_ms: REQUIRED}
```

另外记录编译器、Vivado、IP commit、OS、DRAM/板卡配置、温度/电压（若可测）、测量工具与命令行、原始资料许可证、参考模型版本、未完成项。`REQUIRED` 是阻止正式运行的占位，执行器必须拒绝缺项的正式实验。

事件最小字段：`run_id, workflow_id, task_id, context_id, generation, seq, source, clock_domain, cycle, timestamp_ns, event, reason, bytes, status`。通过锚点同步不同域，保留原始 cycle 并记录误差；避免把任意域周期直接相减。

## 10. RTL 与系统验证计划

### 10.1 分层正确性

- **软件模型：** 独立 Python 页表/引用计数/生命周期模型，C/RTL 的每次接受、提交、释放与参考状态比较。独立数值参考尽量不复用同一错误来源；可用 M1 连续布局参考加 Hugging Face/PyTorch 小样本检查量化误差和模型输出。固定点相同算术顺序时优先 bit-exact；改变 attention 分块/累加顺序时先约定误差容限并报告 max/mean/relative error、token 一致率与任务质量。
- **单元：** AEC、KMMU、allocator、block walker、DMA、retirement、cleaner、PMU，定向与 constrained-random。快速协议测试可设置 ≥10,000 次有效事务起步，覆盖错误输入和满表，记录 seed 及覆盖点。
- **集成：** 2~4 上下文不同 prompt、不同长度、fork/COW、并发提交、乱序完成（若支持）、工具事件、持有共享页、局部取消、重复释放、正常恢复；逐 token 比对有效 KV、logits/输出、未修改保护区。数值 dump 在 correctness run 内完成。
- **实物：** 先 DDR 与时钟/复位/CDC 验收，再单模型数值，再多上下文，最后应用闭环。至少一次持续混合压力（目标 ≥30 min），验证错误计数、回收守恒、进度及实际工作量；受控温度/供电，记录冷配置与断电重启差异。

### 10.2 关键安全属性（SVA/形式验证候选）

| 属性 | 要求 |
|---|---|
| ownership | 非共享页最多一个合法 owner；共享页只读，写前 COW/独占 |
| conservation | free + allocated + quarantined = managed blocks；引用数与合法映射/保留引用一致 |
| retire-before-reuse | 页有在途访问、pin 或未完成必要清理时不得分配给新代际 |
| commit | 只对身份匹配且成功完成的合法消费提交一次；失败/取消增量为零 |
| handshake | VALID 未被 READY 接收时 payload 稳定；接受与响应配对，不重复计数 |
| stale/ABA | 旧 session/epoch/generation/sequence 不能更改新对象状态 |
| isolation | 未授权或越界访问被拒绝，不产生外存副作用 |
| liveness | 在明确定义的公平仲裁及响应有界假设下，就绪任务最终推进；超时进入规定隔离 |
| reset | 普通控制复位不得清空未退休存储责任；失联不允许静默恢复 |

形式验证的深度、环境假设、proved/bounded/failed/unknown 分开记录，不将有限仿真当形式证明。AXI 需要合法的测试从设备和协议检查器，随机延迟、乱序（允许的 ID 规则）、背压与跨边界合法性测试；故障注入通过可控代理，不能凭不合规从设备行为推断正常 AXI 性能。

### 10.3 故障注入矩阵

注入点：before dispatch、prefill early/mid/late、decode、COW、DMA pending、write response pending、CQ 已发布未消费、释放/新分配竞争、等待工具、CPU reset、CDC/DDR 校准故障、超时/永久失联。分别注入取消、可控计算错误、AXI 错误响应、受控背压、迟到返回、合法环境下的长延迟、故意响应丢失（隔离测试）。

每个用例记录：初始身份、注入时刻、事务数、commit delta、被影响页/任务、未退休责任、隔离/清理/恢复过程、后续正确输出及独立参考。验证正常的其他上下文是否可继续，若只能全局隔离则明确记录范围。首个反例保留波形、trace、最小化复现与源码版本。永久失联隔离测试最后进行，避免干扰其他实物实验。

## 11. 研发里程碑与 Gate

里程碑按工程依赖而非固定日历排序；冻结参赛版并行推进。任何性能结论必须通过相应正确性 Gate。

| Milestone | 主要工作 | 必交付与退出条件 |
|---|---|---|
| M1-freeze | 冻结原项目、补齐历史性能/异常/平台开放条件 | 可复现原位流及证据；原项目与新分支隔离 |
| M2-Workload | 本地应用、真实 trace、固定回放、质量指标；采集 MB01/02/05/07 | W1~W3 的初始 trace 与分布；至少一条可重复闭环；性能计数器合同 |
| M3-Reference | 软件强基线、离散事件模型、容量审计、动态执行审计 | B1/B2/B3 软件参考；硬件瓶颈排名；DSE 模型在留出集的误差报告 |
| M4-Dynamic | 任意 token、位置、EOS/限长、连续 KV 多上下文、完成与取消 | L2/L3 两独立上下文；N0 数值与安全；MB02/04 |
| M5-KMMU | 页分配、映射、共享、COW、页级退休，SW/HW 两条路径 | 独立页表参考；A01/A04/A07/A09；支持至少目标小规模上下文 |
| M6-AEC | SQ/CQ、任务依赖、event、调度/取消、固件与旁路 | A02/A03/A05/A08；W1 工作流运行；2×2 对照 |
| M7-Memory | AC-DMA、在途数、优先级与预取候选，PMU | MB01/06，A06；决定保留的机制及带宽/面积开销 |
| M8-Compute | 直接分页 attention、共享读、权重复用的一个或多个候选 | A09/A10；数据通路改动的数值验证和独立性能证据 |
| M9-Evidence | FPGA 同条件对照、闭环质量、压力、异常、物理报告 | A11/A12、PPA/能耗（如可测）、原始数据、自动制图、报告和 Demo |

**关键决策 Gate：** M3 后由实际瓶颈确定 M5/M6/M7 的优先级；若控制面仅占关键路径很小比例且无法影响 DDR/计算，则优先 NPU 动态访存和共享读，而不是扩大 AEC。若前缀共享率低，优先调度与存储竞争。若 DDR/工作区无法容纳目标上下文，先减少实物规模并在 L1 探索，不静默压缩模型或改精度。M8 属激进研究分支，前序 P0 应独立可交付。

## 12. 报告与论文证据链

### 12.1 计划输出图表（绘图脚本读取 runs/，禁止手填结论数字）

| Figure/Table | 数据 | 回答的问题 |
|---|---|---|
| F1 应用工作流 + 真实时间线 | W1~W3 trace、LLM/工具/依赖与共享 | 为什么不是传统独立请求 |
| F2 负载统计 CDF/热图 | context 长度、共享率、reuse distance、DAG width、tool delay | 瓶颈是否普遍存在 |
| F3 基线时间/关键路径分解 | AEC/CPU/NPU/DDR/工具 trace、JCT | 主要时间消耗与 idle 原因 |
| F4 Roofline / bandwidth sweep | MB01/02，实际 ops 和字节 | 算力还是访存受限 |
| F5 架构图、数据流与时序 | 真实 RTL/ABI、owner、clock domain、retire | 原创模块、路径与职责 |
| F6 KV 容量与重复计算 | A01、共享率、page size、峰值/重建 | 内存虚拟化与共享的贡献 |
| F7 调度 Gantt + JCT CDF | A02/A03/A08 | 工具等待、依赖和切换的效果 |
| F8 消融柱图 + 2×2 交互 | A03~A11，CI、同条件对照 | 哪些机制产生净收益 |
| F9 吞吐-延迟曲线 | offered load、goodput、P95/P99、失败率 | 饱和点与服务能力 |
| F10 DDR 分类流量及 stall | A06/A09/A10 | 优化是否减少真实数据搬运 |
| F11 回收安全与成本 | A07，cancel-to-safe、scrub bytes、fault cases | 可靠性与精细回收价值 |
| F12 DSE Pareto | area/latency/energy/memory、模拟与实测标识 | 架构设计空间和选择依据 |
| F13 FPGA 资源与时序 | LUT/FF/BRAM/URAM/DSP（按器件支持项）、WNS/TNS/Fmax 约束、功耗边界 | 工程可实现性和新增代价 |
| T1 同能力相关工作比较 | PagedAttention、SGLang、KVFlow、Hydragen、Agent benchmark 等 | 研究差异与范围，不跨平台硬比 speedup |
| T2 正确性/故障/质量汇总 | 样本、覆盖、golden、失败与未完成 | 可复现、可验证、可靠性 |

### 12.2 结论-证据映射

每条报告 claim 都要绑定 `claim_id → experiment_id → run_ids → manifest/hash → raw file → processing script → figure/table`。区分 **实物测量、RTL 周期、校准模拟、解析理论、假设**。例：C01“分页降低物理 KV 占用”对应 A01/peak pages；C02“硬件管理降低 JCT”对应 A03/A04/A05 与 B3；C03“共享前缀 attention 降低 KV 读流量”对应 A10 的同算术/同工作量对照。未达到预期的实验同样入库，报告收益的适用条件、代价和失败机制。

正文建议：问题与真实 trace → 瓶颈 → 架构与机制 → 实验方法/强软件基线 → 消融与敏感性 → 实物与 PPA → 应用质量/可靠性 → 相关工作与范围。摘要中的每个定量数字须由最终脚本生成或从已签名汇总核对。

### 12.3 实物 Demo

一个离线工业故障诊断终端：用户输入故障，Planner 分派多个 Agent，检索本地资料，Worker 输出候选，Verifier 校验并触发提前结束；展示实际上下文状态、公共页/私有页、工具等待期间的其他任务执行、任务取消与安全回收、实时 PMU。允许切换 B3/B6/B7，在同一受控 trace 上展示实测差异。演示 UI 不作为核心测量源；所有结果可在 CLI 复现。明确哪些计算发生在主机，哪些由板卡完成。

## 13. 建议仓库结构与自动化

```text
RISK-Agent/
  docs/                  # PRD, architecture, contracts, decisions, report
  configs/               # model, layout, csr, workload, features, sweep
  workload/              # applications, prompts, tools, trace recorder/replay
  runtime/               # host API, tokenizer, reference serving adapter
  firmware/              # RISC-V HAL, scheduler, software allocator, driver
  model/                 # independent functional and performance models
  rtl/                   # aec/, kmmu/, npu_adapter/, dma/, fabric/, pmu/, guard/
  platform/              # board/MIG/CDC/constraints, external IP integration
  tb/                    # unit, integration, formal, fault, full-model
  scripts/               # build, test, profile, sweep, reproduce, collect
  experiments/           # versioned run manifests, analysis and plot scripts
  evidence/              # manifests/checksums, curated immutable evidence
  vendor/                # pinned IP and licenses
  runs/                  # local or external artifact storage (gitignored)
```

复用旧仓库已验证模块，通过 adapter 接入；冻结的 M1 文件可以保留在独立 tag/branch，而非在新目录重复维护整份上游源码。所有接口文档、结构布局和 RTL/固件常量使用单一配置源生成或检查。每个功能新增必须同时提交 reference、RTL/FW、测试和必要 counter，默认支持 bypass。大规模 trace/波形/bitstream 放可校验的 artifact 存储；Git 保留配置、索引、哈希、关键小样本和复现命令，不提交海量逐轮 build 目录。

建议 CLI（待实现，不是当前仓库已存在命令）：

```bash
make workload-record WORKLOAD=W1
make trace-validate TRACE=...
make ref-test
make microbench LEVEL=L2 TEST=MB03
make run EXP=A05 VARIANT=B3 LEVEL=L1 SEED=7
make sweep SPEC=configs/experiments/a05.yaml
make compare RUNS=...                   # 检查公平性约束再统计
make board-smoke BIT=...
make verify-evidence RUN=...
make report-figures                      # 仅消费已校验数据
```

CI 分级：commit 运行 lint、单元与配置检查；合并运行集成/回归；定期运行长 trace、完整模型仿真；手动受控板级执行。每个 Gate 以机器可读 PASS/FAIL 状态及证据路径确认，未运行、失败、超时与通过状态不可混同。

## 14. 第一轮具体工作包（交给 Codex 的执行顺序）

| WP | 工作 | 验收交付物 |
|---|---|---|
| WP-00 | 审计 M1：实际代码、地址布局、模型格式、编译器、计算启动/结束及退休边界、计数器、实物条件 | `docs/v2/baseline_audit.md`、源文件/端口对应、内存区间审计、历史 commit 与测试记录 |
| WP-01 | 实现 W1/W2/W3 应用与统一 trace/replay、质量判定 | 真实输入及 token trace、固定回放正确性、workload summary/figure |
| WP-02 | 在现有平台增加 MB01/MB02/MB05/MB07 与最小 PMU；分离 JTAG 与核心测量 | 原始 CSV/JSON、时钟与 bit hash、基线瓶颈报告 |
| WP-03 | 软件基线 B1/B2/B3、独立动态页表及事件模型；性能模拟器校准 | 同条件 feature 矩阵、留出误差、参数 sweep、瓶颈排序 |
| WP-04 | NPU 动态执行 N0，连续 KV 多上下文、API 与 ABI | 任意合法 token/长度、切换、EOS、参考验证、实物 smoke |
| WP-05 | 根据 M3 瓶颈确定第一原创 RTL IP；先实现可对照的最小机制并加 PMU | RTL/FW、SVA、reference、消融及资源报告 |
| WP-06 | 开展后续 M5~M9，按实测 DSE 决定优先级 | 每个 feature 完整对照和可复现实验，报告自动化 |

执行原则：先阅读真实代码再定具体模块名、接口与实现方式；允许主动重构和选择更适合的 IP。任何改变架构假设的决策写入 ADR，包含数据证据、备选方案、实际影响和下一步实验。当前报告无法确认的参数通过审计或 microbench 实测；不要伪造可运行命令、计数器、时序或性能结果。

## 15. 参考资料与定位

- R0：当前项目原始文档：[架构](https://github.com/Jayden-Cai-nbb/RISK-KV/blob/main/docs/architecture.md)、[协议合同](https://github.com/Jayden-Cai-nbb/RISK-KV/blob/main/docs/m1/contract.md)、[当前状态](https://github.com/Jayden-Cai-nbb/RISK-KV/blob/main/docs/status.md)、[板级验证](https://github.com/Jayden-Cai-nbb/RISK-KV/blob/main/docs/board-validation.md)、[后续路线](https://github.com/Jayden-Cai-nbb/RISK-KV/blob/main/docs/roadmap.md)。本 PRD 查阅的是分支文档快照，未重新运行源码、RTL、Vivado 或板卡；正式实验必须冻结 commit。
- R1：Kwon et al., *Efficient Memory Management for Large Language Model Serving with PagedAttention*, SOSP 2023. [DOI](https://doi.org/10.1145/3600006.3613165)。软件分页与共享基线。
- R2：Zheng et al., *SGLang: Efficient Execution of Structured Language Model Programs*, NeurIPS 2024. [论文](https://proceedings.neurips.cc/paper_files/paper/2024/hash/724be4472168f31ba1c9ac630f15dec8-Abstract-Conference.html)。结构化语言程序执行及 radix prefix cache。
- R3：Pan et al., *KVFlow: Efficient Prefix Caching for Accelerating LLM-Based Multi-Agent Workflows*, NeurIPS 2025. [论文](https://proceedings.neurips.cc/paper_files/paper/2025/hash/b7971d31a7d5eb0f1eed2f8f6f368195-Abstract-Conference.html)。工作流感知驻留和预取策略。
- R4：*Hydragen: High-Throughput LLM Inference with Shared Prefixes*, [arXiv:2402.05099](https://arxiv.org/abs/2402.05099)。共享前缀 attention 及数据通路候选；原 M1 项目亦引用。
- R5：*From LLM Inference to Agentic Workloads: Characterization and Implications for Serving Systems*, 2026 预印本，[arXiv:2608.15127](https://arxiv.org/abs/2608.15127)。真实 Agent 负载、工具与系统级瓶颈测量。
- R6：*MAServeBench: Benchmarking Multi-Agent LLM Serving Systems with Hierarchical Collaboration Workloads*, 2026 预印本，[arXiv:2610.40293](https://arxiv.org/abs/2610.40293)、[代码](https://github.com/ShengxuanQiu/MAServeBench)。协作拓扑、语义 trace 及固定工作量回放。
- R7：NVIDIA TensorRT-LLM, [Evaluating Agentic Serving with Trace Replay and Job-Level Metrics](https://github.com/NVIDIA/TensorRT-LLM/blob/main/docs/source/blogs/tech_blog/blog27_Evaluating_Agentic_Serving_with_Trace_Replay_and_Job_Level_Metrics.md)。Job-level 指标与 trace replay 的工程实践。
- R8：PULP Platform，[iDMA](https://github.com/pulp-platform/iDMA)。模块化、参数化数据搬运 IP，选择性复用或比较。
- R9：Qwen，[Qwen3-0.6B config](https://huggingface.co/Qwen/Qwen3-0.6B/blob/main/config.json)。层数、KV head 数与 head dim；实际 KV 容量使用冻结原生布局核算。
- R10：LLMServingSim，[项目](https://llmservingsim.ai/)。可参考校准式全栈性能建模方法，不要求直接移植数据中心模拟器。

本 PRD 将已有研究中的软件机制作为基线，并将研究重点放在端侧资源限制、动态 NPU 数据通路、设备内事务生命周期以及控制/存储/计算协同。相关工作需要在正式报告阶段补充全文比较和专利/架构检索，尤其是已有硬件页表、GPU/NPU command processor、共享 attention 与近存储优化；当前不能据此认定学术首创性。
