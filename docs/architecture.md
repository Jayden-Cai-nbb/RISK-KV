# 系统架构与状态归属

## 研究原型 · 权重投影与 P×V 共享的整数归约

[共享单元](../rtl/v2/rkv_pv_stream.sv)在 ISA 操作数边界与现有 NPU 做数值联仿。双组 ACT 队列分别保存系数、偏移和预授权页地址。PV 路径追加私有 V 向量，配对的发出和消费掩码筛掉所有查询均无贡献的位置。末位转发可提前使用追加值，物理写义务仍独立保留。权重模式只读，先通过同一端口接收尺度和通道指数，再广播权重。两条路径都用 128 个 INT8 乘法器和按 32 位置分组的 48 位归约。

结果只进入私有暂存。最后一拍结果握手后固定完成状态，完成通知等待匹配消费。普通 CPU 复位不清理未退休责任。错误当拍禁止所有权交接并转隔离。[数据流、时序与复现](v2/balance.md) · [代价和适用边界](experiments/2026-12-13-balance.md)

下方独立写合并与转置实验保留作历史对照。

四槽 DAG 板级服务以 RV32 解释器、事件邮箱、退休监督和单台 openTPU 组成；双槽 W1 实现精确前缀恢复；物理页实验在独立 native 桥中运行。宽 prefill 与物理列数以完整双槽 W1 配对取数。[五张源码级架构与数据流图](report/figures/README.md)

## 实验分支的 VT 数据流

在 16-token 页内按通道分组。写端由上游保留私有帧租约并提供已检查的字节地址，[合并器](../rtl/v2/rkv_vt_pack.sv)按地址位选择两条 64 B 行，冲突、满行或命令结束时提交带掩码的写。最后物理退休和完成消费之后才允许换代。普通 CPU 复位不接入该状态机。读端按 64 个时间位置组织描述符，[转置器](../rtl/v2/rkv_vt_tile.sv)将 64 个通道分散到独立存储体，裁剪后按通道发出原 ISA 扇区。读写单元目前各自接受归档流，尚无整机一致性或时序结论。[接口和验证边界](v2/frontier.md)

## 站点交付的双槽数据通路

```mermaid
flowchart LR
    J[JTAG 主机] --> H[主机准入与邮箱]
    H -->|工具事件、匹配取消| F[PicoRV32 W1 固件]
    F --> C[上下文控制器]
    C -->|EXEC| N[程序装载与 openTPU]
    C -->|RESTORE 或 SCRUB| K[KV 维护器]
    N --> A[共享存储仲裁与 native 适配器]
    K --> A
    H -->|合格的 DDR 读写| X[AXI 互连]
    A -->|双通道命令和写数据| B[64 B 单拍 AXI 桥]
    B -->|设备读写或写后验证读| X
    X --> D[AXI CDC · MIG · DDR4]
    D -->|R 返回与 B 响应| X
    X -->|R 和 B 响应| B
    B -->|读返回或写验证通过后的退休通知| A
    A -->|退休与失效屏障满足| C
    C -->|匹配的 CQ| F
```

启动时主机可以装入并读回镜像，ARM 关闭主机写权限，保留已接受请求的责任。数值模式允许主机在稳定 CQ 上读取 logits 和两个槽；放行后等待已接受的主机读完成，再由固件消费。普通 CPU 复位触发监督器接管和清理，新的运行代从退休屏障之后开始。正常性能用例使用连续设备 PMU 窗口。[板级交付与验收](v2/vu440-handoff.md)

主机在 ARM 前选择四行或八行计划，候选固件在启动时读取。两种计划共用四列 MXU、相同权重和同一退休路径。写后读回属于板桥流量，站点单独核对桥的验证写计数和服务侧退休数。完整 W1 的 L2 权重与停顿数据取自 native 接口。[W1 全流程配对](experiments/2026-11-29-prefill-tile.md) · [AXI 退休验收](../evidence/v2/vu440-wide/bridge.json)

## 四上下文计算与软件分页

四个已预填充的 Worker 共用一台物理 NPU。解码程序以连续行组织不同上下文的激活，跨行消费同一权重块。各行从 token 表和运行时步号加载输入，写入各自的 logits、贪心结果与 28 层私有 KV。程序区、输入检查点、计算量及终止条件对齐后，两个工作流的四个 Worker 已在 RTL 上完成逐槽和合批对照。[四槽数据流](experiments/2026-11-29-four-worker-batch.md)

软件分页参考在相同原生 ISA 下替换 KV 字节及矩阵行的寻址。逻辑页表持有物理帧引用，部分尾页在写入前复制有效前缀；转置 V 的移动按通道和页内位置完成。一次工作命令固定相关物理帧，存储子事务固定运行身份、帧和字节位置，取消后的迟到写在旧帧退休。两轮解码的完整数值与连续布局一致。[物理页容量与退休](experiments/2026-11-29-paged-attention.md)

## V2 完整 W1 运行时

PicoRV32 从两条工具释放事件启动两个 Worker，逐条提交计算或 KV 维护命令，并在消费双方的 EOS 后启动 Reducer。Worker 把原生贪心 token 直接写入 Reducer 的 DDR 输入表。计算程序装载、28 层 openTPU 和 KV 维护共用双通道 native 存储。控制器串行占用源槽与目的槽，设备 PMU 记录首条命令接收到 Reducer 最终 CQ 的周期。[运行时合同](contracts/w1-runtime.md)

RESTORE 可以由 PicoRV32 提交平面区间、由 PicoRV32 提交二维描述符，或由维护器自动遍历层和头。固件提交的偏移驱动实际复制地址，维护器检查长度、顺序和槽边界。三条路径共用同一复制器、写退休和最终失效应答。被动观测器在同一时钟域采集真实 RV32I 指令数、设备 MMIO 背压及 DDR 读写掩码。[完整 W1 对照](experiments/2026-11-28-w1-restore-ablation.md)

取消先阻止本次逻辑提交，存储适配器继续承担已接收的命令、数据和返回。通知退休并消费取消 CQ 后，目的槽进入 DIRTY。固件用原代际发起整槽清理，匹配消费清理 CQ 后发布 FREE，成功 OPEN 的消费再发布新代际。[工作流实验及复现](experiments/2026-11-28-w1-runtime.md)

## V2 原生通道 RTL

prefill 观测器从 MXU 实际消费与 B 口接受沿计数，用部署分配器导出的物理地址区分 DDR 矩阵、量化尺度、增益/embedding 和其他读取。完整 W1 的 250 个 prefill token 消费 28,212,068,352 B 矩阵块；对应 native 通道实际读取矩阵地址 28,224,712,704 B。队列深度改变了发行等待和片上缓冲占用。[计算与访存测量](experiments/2026-11-28-w1-prefill.md)

计算路径为受信任描述符 → `rkv_n0_dispatch` → M1 的 `rkv_m1_compute` / openTPU slice → `rkv_m1_native_memory` → 两路 64 B native 通道。程序装载、八参数、HALT 与退休屏障均在 RTL 中运行，外存由带背压、读延迟和延迟写退休通知的上游模型提供。一个 tag 对应一条完整计算命令与一条可背压的 CQ。[接口与状态归属](contracts/n0-native.md)

复制路径复用 M1 内存仲裁器的 128 B 服务端口。软件可逐段提交，也可把一个头的 128 行转置 V 表示成一个二维描述符。复制器在每笔写响应后推进位置，末尾不足整字时通过读改写保留未选字节。独立微基准同时包含真实 PicoRV32 与理想描述符源，W1 运行时沿用二维展开引擎。[测量与物理实现边界](experiments/2026-11-28-native-rtl.md)

## V2 已运行的软件路径

MAServeBench 把工作流展开为具有数据和控制依赖的调用。本地检索工具读取冻结的工程记录，Worker 和 Reducer 经 Qwen3 聊天模板取得 token。主机后端可选择 Hugging Face BF16 或 openTPU 原生 INT8 ISA。前者产生独立的模型行为对照，后者复用 28 层计算程序、量化和连续 KV 描述符。每个已完成的操作都有输出或工具快照，回放随目标执行中的前驱完成释放后继。

ISA 纵切面每次只发一个计算任务。两个槽各有自己的位置和 K/KS/VT/VS，按槽选择序列地址；槽重新分配前同步清理。输出 EOS 或达到长度限制便结束请求。宿主负责编排、分词、贪心选择和事件记录。ISA 访问同步完成，板上 AXI、CQ 和控制复位另按下文的 M1 协议处理。详见[源码审计](v2/baseline_audit.md)和[实验结果](experiments/2026-11-28.md)。

## M1 板级系统边界

当前服务配置为完整Qwen3-0.6B、28层、原生INT8权重与激活/KV尺度，一个对象、一个在途计算任务、256-token共享前缀、两个查询及每查询三步续算。PicoRV32为RV32I控制处理器，openTPU承担模型计算。控制/core与fast域为同源50/100 MHz，DDR用户域约192 MHz。

![System](figures/system.svg)

图1为源码级职责图，省略逐位总线。蓝色为项目控制/适配模块，灰色为复用组件，橙色为验证与观察路径。图中箭头表示命令、数据或状态通道，具体信号以源文件为准。

## 状态所有者

| 状态 | 唯一所有者 | 更新依据 |
| --- | --- | --- |
| session、epoch、sequence、generation、对象、绑定、CQ、逻辑进度 | `rkv_m1_control` | 命令接收、匹配消费和受控恢复 |
| 程序装载、ARM/RUN、结果收集 | `rkv_m1_executor` | 装载握手、NPU结束与退休屏障 |
| 清理范围、复制数据、清理计数 | `rkv_m1_cleaner` | 请求接收、响应退休及缓存失效应答 |
| native预取/写聚合与在途责任 | `rkv_m1_native_memory`、`rkv_m1_native_retirement`及平台桥接 | 实际读写接收、返回、退休 |
| 主机请求责任 | `rkv_m1_host_ingress`、`rkv_m1_host_ddr` | 请求接收后保持至完成或隔离 |
| 时钟健康与持久隔离 | `rkv_m1_clock_guard`及监督路径 | 失锁、校准撤回、协议错误与超时 |
| 启动DDR检查/正常服务归属 | `rkv_m1_boot_mux` | 检查成功且完全排空后单向移交 |

CPU复位不清除存储在途责任。整链冷启动重新建立运行身份，作废既有镜像资格并要求完整装载校验。

## 生命周期

![Lifecycle](figures/lifecycle.svg)

图2是业务生命周期抽象，绑定状态与对象状态分开实现；`QUARANTINE`为监督执行状态，不是第五种对象编码。实际对象编码为EMPTY、BUILDING、SEALED、FAILED。

REGISTER建立新代际。每次BUILD成功消费增加4 token，64次后允许SEAL。BIND建立固定双查询引用；DECODE成功消费推进一步。RELEASE清理双尾与工作区、保留前缀，允许再次绑定。RETIRE和RECOVER清理整对象与工作区；消费后进入EMPTY。

## 四个事务边界

```mermaid
sequenceDiagram
 participant CPU as RISC-V / MMIO
 participant C as Lifecycle controller
 participant N as Executor / openTPU
 participant M as Memory / retirement
 CPU->>C: cmd_valid && cmd_ready: capture identity
 C->>N: Work request and eight runtime arguments
 N->>M: Native reads / writes
 M-->>N: Responses and retirement
 N-->>C: Result after HALT and drain
 C-->>CPU: CQ visible; logical progress unchanged
 CPU->>C: Matching completion ACK
 C->>C: Commit successful BUILD / DECODE
```

1. 接收沿冻结session/epoch/sequence/context/generation与运行参数。
2. DDR写入实际退休后，结果具备后续读取可见性。
3. CQ发布后保持稳定，等待软件读回与消费。
4. 身份匹配的成功消费沿推进逻辑状态。取消或错误任务增量为零。

同沿优先级、身份耗尽和完整清理条件见[协议合同](m1/contract.md)。

## 地址布局与清理

![Memory](figures/memory.svg)

图3由`configs/m1/layout.json`生成关键地址标签，区域长度按实际字节列出，图形不按比例绘制。2 GiB为逻辑地址空间，内存实物组织采用当前实验配置。

| 项目 | 字节数 |
| --- | ---: |
| 共享前缀 | 15,138,816 |
| 两个私有尾部 | 30,277,632 |
| 整对象 | 45,416,448 |
| 工作区恢复模板 | 5,290,368 |
| RELEASE写入量 | 35,568,000 |
| RETIRE/RECOVER写入量 | 50,706,816 |

清理器每次只保持一笔128-byte请求；模板恢复先读后写，另产生5,290,368 B读取。以上为布局推导的请求量，板级时延由实测确定。非零工作区恢复初值；缓存失效和连续空闲屏障共同决定复用资格。

## 板级接入

48 MHz差分输入只经过一个IBUFDS，分别驱动MIG内部MMCM和计算时钟MMCM。MIG为M=20、D=1、VCO=960 MHz、相关输出分频5；计算域50/100 MHz经正规AXI CDC连接DDR域。

启动测试器是初始DDR独占主机。测试、peek及存储通道全部排空后，boot mux单向转入正常服务。JTAG主机通过独立控制窗口和DDR准入路径访问，禁止装载期间并发计算。VIO提供核心域序号快照及独立DDR域状态；跨域采样不合并成同一时刻。

## 图与源码对应

图源、来源摘要和可编辑导出见[图件索引](figures/README.md)。图为技术报告的系统抽象；模块端口、状态更新及周期合同分别由RTL、协议文档和验证记录支撑。
