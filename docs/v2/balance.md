# 投影与 P×V 共享通路实验手册

[研究报告](../experiments/2026-12-13-balance.md) · [冻结数据](../../evidence/v2/balance/) · [RTL 接口](../../rtl/v2/rkv_pv_stream.sv) · [核验与汇总](../../tools/v2/balance_report.py)

## 离线核验

在仓库根目录使用 Python 3.11 以上。下面两项只需标准库，直接从归档的原始记录重算数据。

```bash
python -B -X utf8 tools/v2/balance_report.py --verify evidence/v2/balance
python -B -X utf8 -m unittest discover -s tb/v2 -p test_balance.py -v
```

检查覆盖源文件指纹、两组旧参考的 checkpoint、程序、各步 logits 和 KV、CPU 与 RTL 输入、仿真日志和资源表、形式证明及可达记录、独立整数参考、设备原始样本和 15 个冻结预测。结果 CSV 逐字节比较。离线核验不执行 GPU、编译器或仿真器。全量 V2 回归使用 `python -B -X utf8 -m unittest discover -s tb/v2 -v`。

归档对应基线 `d076e94` 上的新增文件，各命令的实际源代码散列在其 JSON 中。数据与旧的 `frontier` 实验分开。大文件、工作站工具链和模型仅存于构建目录或外部模型目录。新运行请选新目录。命令中的 `$RUN` 为本轮路径，以下用 Bash 语法说明。Windows 端设备采集和原生 ISA 也可以用 PowerShell 运行。

## 文件与数据依赖

| 归档 | 检查内容 |
| --- | --- |
| [devices.zip](../../evidence/v2/balance/devices.zip) | 三模型 × BF16/FP16 原始计时，三份额外留出和三份 LongBench 混合批次 |
| [operators.csv](../../evidence/v2/balance/operators.csv) | 每个形状的后端、逻辑载荷、算子旁路、时间、吞吐、预判与实测方向。留出只测浮点，不填量化列 |
| [quality.csv](../../evidence/v2/balance/quality.csv)、[long.csv](../../evidence/v2/balance/long.csv) | HF 与分组内核的首 token 比较，变长批次的填充和设备用时 |
| [capture.json](../../evidence/v2/balance/capture.json)、[pv.zlib](../../evidence/v2/balance/pv.zlib) | 全层两步回放、原生数值散列和选出的 96 份真实 P、V、指数与整数金值。仅存派生操作数 |
| [pv-rtl.json](../../evidence/v2/balance/pv-rtl.json)、[pv-rtl.zip](../../evidence/v2/balance/pv-rtl.zip) | 八种构建的参数、可执行文件指纹、逐命令计数、Yosys 脚本与原始日志 |
| [bus.csv](../../evidence/v2/balance/bus.csv) | 8 个构建 × 6 个总线条件 × 34 类样本。真实组聚合各自窗口，26 类长度及 6 类密度分开 |
| [pv-live.zip](../../evidence/v2/balance/pv-live.zip)、[projections.csv](../../evidence/v2/balance/projections.csv) | 真实原生指令调用的八臂 PV 记录及共用乘法器的 W8 计数 |
| [avx.json](../../evidence/v2/balance/avx.json)、[avx.csv](../../evidence/v2/balance/avx.csv) | 单核运行环境、编译参数和按输入交错的四臂 AVX2 原始样本 |
| [formal.zip](../../evidence/v2/balance/formal.zip)、[diagnostics.json](../../evidence/v2/balance/diagnostics.json) | 52 拍 SAT 日志、完成竞态、量化边界和采集失败记录 |
| [summary.json](../../evidence/v2/balance/summary.json) | 输入身份、全层命令总数、逻辑载荷、端口占用、突发敏感性与预测符合数 |

## 设备实验

实测 Windows 11、Python 3.12.14、RTX 5070、PyTorch 2.7.1+cu128、cuDNN 9.7.1、Transformers 4.51.3、triton-windows 3.3.1.post21。环境准备见[上轮手册](frontier.md)。原始 Qwen3 文件须符合[模型清单](../../models/Qwen3-0.6B-hf/risc-kv-model-manifest.json)。另两个公开检查点的版本和摘要见[清单](../../configs/v2/balance-models.json)。`--download` 允许下载缺失的公开检查点和 LongBench，校验成功后才会使用。目录已有数据时去掉该选项即可离线采集。

```bash
RUN=build/balance-repro
QWEN=models/Qwen3-0.6B-hf
mkdir -p "$RUN"
for m in q3 smol q25
do
  python -B -X utf8 tools/v2/balance_gpu.py --qwen "$QWEN" --model "$m" --models "$RUN" --download --output "$RUN/$m-bf16.json"
  python -B -X utf8 tools/v2/balance_gpu.py --qwen "$QWEN" --model "$m" --models "$RUN" --fp16 --output "$RUN/$m-fp16.json"
  python -B -X utf8 tools/v2/balance_holdout.py --qwen "$QWEN" --model "$m" --models "$RUN" --output "$RUN/$m-holdout.json"
  python -B -X utf8 tools/v2/balance_long.py --qwen "$QWEN" --model "$m" --models "$RUN" --download --output "$RUN/$m-long.json"
done
```

- [设备运行器](../../tools/v2/balance_gpu.py)使用实际 HF 因果前向建立每层的浮点 KV，按模型处理 Q/K 归一化、RoPE 和投影 bias。后续固定位置重算最后一步，测量前后恢复原始 KV。每个 arm 捕获完整图、逐层注意力输出替换图和投影输出替换图，循环轮换，使用 CUDA Event 中位数。输入、输出与计算图形状固定。启动、首次 JIT、prefill、回放调度和重排时间在测量窗口外。
- [分组内核](../../tools/v2/balance_gqa.py)每个查询组和序列分区一个 CTA，128 或 256 个位置一段，线上累积后以 log-sum-exp 合并。对照 cuDNN 用同一 KV 头组内的查询作为独立行。V8、K8、INT8 分别量化值、键、两者，每向量 4 B 尺度。当前量化发生在已有浮点前缀上，单步追加计时，整段 KV 初次转换不计时。FP16 边界探针曾将 −63.5 舍入为 −63，现使用 `tl.div_rn` 再取最近偶数，并与独立张量量化及 FP32 SDPA 比较。
- 真实短输入来自归档 `gpu/W1`、`grounded/W2` 和 `gsm128/W3-gsm8k-0001…0010` 的两个 Worker。其余模型重新分词同一文本。规则网格为重复这些 ID 后的形状测试。批量 1/2/4 用 129、513、2,049、4,097、8,192 个位置，批量 8 的上限为 4,096。[留出](../../tools/v2/balance_holdout.py)将同一真实来源的前缀复制到不同物理槽，不共享空间。[预测计划](../../configs/v2/balance-holdout.json)指向最初三份 BF16 数据，新采样自然会有不同散列，`discovery_files` 单列报告是否仍为最初采样。
- [混合批次](../../tools/v2/balance_long.py)按固定数据集下标选取文本，将原 `context` 与 `input` 以换行连接。不截断，每个请求单独建立正确位置的 KV，在较长缓冲内右对齐。不同分区跳空只减少计算和有效读取，不回收已分配空间。逐成员内核、融合内核和 cuDNN 都共用批内投影。`ragged` 与 `separate` 要求逐位相同。使用公开文本测性能，不计算 LongBench 任务分数。

## RTL 及 CPU 快速重建

从根目录在 Linux 或 WSL 运行。工具为 Verilator 5.032、GNU Make、G++ 15.2.0、Yosys 0.52 及其配套 ABC。AVX2 程序要求 x86-64 与 Linux 亲和性接口。RTL、AVX2 和形式验证可以直接复用现有 `evidence/v2/balance`，不需要模型。

```bash
RUN=build/balance-repro
mkdir -p "$RUN"
python3 -B tools/v2/balance_rtl.py --output "$RUN/rtl" --workers 2 --jobs 3
python3 -B tools/v2/balance_cpu.py --output "$RUN/cpu"
yosys -l "$RUN/formal.log" -q -s tb/v2/pv_formal.ys
```

[向量生成器](../../tools/v2/balance_vectors.py)解析 zlib 中的小端定长头、实际 P、每行 8 个指数、有效 V 和 256 个金值。独立标量参考将指数折进每项系数，按时间累加，验证全部 96 份矩阵。追加的 32 个定向样本覆盖极值、非整块、跨页、极短和最长 8,192 位置，以及密度和单个置位。固定种子 7440。

[Verilator 驱动](../../tools/v2/balance_rtl.py)把大型预编译头放在 Linux 临时目录，保留可执行文件供回灌。[总线夹具](../../tb/v2/pv_stream.cpp)按 16 个位置一页建立非连续页，末位置预填毒值，上一代和填充字节禁止改写。命令使用 64 通道半头，双查询共享，1,024 B 帧片内按 `(通道整除 w × 16 + 页内位置) × w + 通道模 w` 布局。通道宽度 w 为 1、8、64。Act 包从独立片上口提供，物理映射和租约均由上游预先检查。地址翻译、分配器代价及 P 的生成不在端口模型中。

仿真按无序页地址发请求，要求读按发出顺序返回，写退休另有通知。每拍至多接受一个 64 B 读或写请求，允许一拍退一写和返一读。6 个条件覆盖延迟 1/8/32，额度 4/16/64，阻塞 0/10/50%。理想端口 1 个种子，其余每项 3 个种子 7440、9119、12907。同一配置使用相同标签、输入和时钟驱动的伪随机序列。每臂共 4,096 条普通命令，另有 24 条恢复对照和终端异常注入。表中 `cycles` 从命令握手之后至完成消费，`port_busy` 为接受拍除以窗口拍，`starved` 为能接收数据但上游无响应的周期，`credit` 为额度用尽的阻塞。`mac_equiv_per_cycle` 是原稠密等效工作量，跳过零后可能超过物理乘法器个数。

[AVX2 对照](../../tb/v2/pv_avx.cpp)使用一核、相同整数金值和预置的 16 位置页，计入一行追加及尺度折叠。每轮 4 条路径按轮换顺序测量，每个样本内重复 `max(8,8192/n)` 次。Linux 亲和性绑定在 WSL 的虚拟核，未锁定物理频率。CPU 不承担硬件握手或模拟外存延迟，分别报告结果。

## 用 RTL 驱动真实模型反馈

已有工作站可把下文的 `$PRIMARY`、`$HELD` 指向 `build/r2-four-agent-isa-01` 和 `build/r2-gsm-holdout-isa-01`。其他机器按[W1 输入](../experiments/2026-11-28-w1-runtime.md)和[四槽参考](../experiments/2026-11-29-four-worker-batch.md)生成。openTPU 使用 NumPy，模型 config 和分词相关文件按原工具要求放在默认模型位置。

```bash
PRIMARY="$RUN/primary"
HELD="$RUN/gsm"
python -B tools/v2/w1_fixture.py --model "$QWEN" --output "$RUN/w1-input"
python -B tools/v2/agent_batch_trial.py --fixture "$RUN/w1-input" --output "$PRIMARY"
python -B tools/v2/agent_batch_trial.py --fixture "$RUN/w1-input" --members gsm128/W3-gsm8k-0001/workload.jsonl gsm128/W3-gsm8k-0002/workload.jsonl --steps 2 --output "$HELD"
python -B tools/v2/balance_trace.py --primary "$PRIMARY" --holdout "$HELD" --rtl "$RUN/rtl" --output "$RUN/live"
```

[联仿入口](../../tools/v2/balance_trace.py)验证 checkpoint、指令二进制、模板和输入。在 Windows 上，[二进制通道](../../tools/v2/balance_live.py)通过 WSL 的 Ubuntu 发行版启动同一工作树内的八个 Verilator 可执行文件。Linux 直接启动。各通道只收到真实操作数，返回两条半头的整数和及逐条计数。八臂必须和独立整数参考相同。`shared` 的输出经原有尺度、残差和 FP32 操作后写入 ISA 的 TMEM。静态金值来自两个旧归档，不从新路径生成。单独省略 `--rtl` 时仅采集软件参考，不能当作硬件实测。

共享模式在一份可执行设计内切换。PV 使用页末私有追加。投影由模型权重视图按输出通道打包，尺度扇区先走同一端口。比较单行和双行时都执行相同四个真实输入行。仅替换采样指令首 128 个输出通道，其他通道留给原 ISA。切换发生在前一完成消费后，独立程序的外部调度及重排不计时。没有按整片运行去大范围重写模型权重。

### 所有权和故障合同

- `lease_ok` 由可信上游给出，必须保证影子页可写、权重只读、重用前旧访问已退休。映射需保持到消费。不支持一个命令中途撤走未提交的 ACT 包，取消后仍需供给剩余 ACT 以完成排空。
- `req_ready` 只表示下游接收，写义务由独立 `wr_retired` 解除。读和写返回各自计数。`result` 是私有暂存，最后一拍结果握手后完成状态冻结。相同 tag 的成功 CQ 被消费后才能发布。CPU 复位可撤销在途任务的发布资格，不清空物理责任。
- 同拍故障立即关闭结果、CQ 与新命令入口。故障进入隔离，不放回页池。恢复依赖外部静默屏障及冷复位。形式检查用[专用夹具](../../tb/v2/pv_formal.sv)与[Yosys 脚本](../../tb/v2/pv_formal.ys)。其证明范围仅为指定的两位置命令和 52 拍窗口。
- 八臂合成使用 `synth_xilinx -family xcu -noiopad -noclkbuf`。每臂验证 128 个 DSP48E2。没有时钟闭合、真实 DDR 波形或板级能耗数据。

## 汇总新结果

```bash
python -B -X utf8 tools/v2/balance_report.py --capture "$RUN/live" --rtl "$RUN/rtl" --cpu "$RUN/cpu" --formal "$RUN/formal.log" --gpu "$RUN"/{q3,smol,q25}-{bf16,fp16,holdout,long}.json --output "$RUN/results"
python -B -X utf8 tools/v2/balance_report.py --verify "$RUN/results"
python -B -X utf8 tools/v2/balance_figure.py --input "$RUN/results" --output "$RUN/results.svg"
```

图表可选，原图使用 Matplotlib 3.10.8。若只研究某一条数据流，可单独运行对应脚本。扩展到其他模型时，应先验证头宽、查询分组、位置编码和词表投影假设，再扩展形状表。扩展 RTL 时，[构建臂](../../tools/v2/balance_rtl.py)、[定向向量](../../tools/v2/balance_vectors.py)和[总线条件](../../tb/v2/pv_stream.cpp)分别控制硬件、算术与存储。
