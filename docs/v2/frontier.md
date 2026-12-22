# 推理软硬件边界实验手册

[研究结论](../experiments/2026-12-13-frontier.md) · [数据目录](../../evidence/v2/frontier/) · [输入定义](../../tools/v2/frontier_traces.py) · [仿真器](../../tools/v2/frontier_sim.py) · [离线回归](../../tb/v2/test_frontier.py)

## 从仓库根目录复现

只需 Python 3.11 以上即可复核冻结数据、重建独立夹具和运行请求回放。本轮回放使用 Windows Python 3.14.0。命令使用 UTF-8。生成目录和设备测量文件必须选择尚不存在的位置，避免覆盖先前实验。

```bash
python -B -X utf8 -m unittest discover -s tb/v2 -p test_frontier.py -v
python -B -X utf8 tools/v2/frontier.py --download --verify evidence/v2/frontier
python -B -X utf8 tools/v2/frontier.py --output build/frontier/replay-a
```

首条命令完全离线，复核采样、源文件摘要、队列边界、VT 读写布局和仿真日志。第二条获取三份匿名文件到 `build/frontier/input`，核对固定 SHA-256 后计算全量分布、留存曲线、形状误差与 144 行 CSV。已有输入会校验后复用。第三条将新结果写入独立目录。其他位置通过 `--input DIR` 指定。网络出现截断时仅留下 `.part`，重试后仍不匹配就报错。原始公开数据不入库。

| 记录 | 内容 |
| --- | --- |
| [summary.json](../../evidence/v2/frontier/summary.json) | 源码、版本、命令、输入 URL 与 SHA-256、全量统计、定时子集、留出误差 |
| [sweep.csv](../../evidence/v2/frontier/sweep.csv) | 每个工作负载 72 个不同配置，配置项逐列保留。`capacity` 与 `load` 同名行由容量或到达间隔区分 |
| [gpu.json](../../evidence/v2/frontier/gpu.json) | 118 个设备窗口，含每次原始样本、逻辑 KV 和峰值张量分配 |
| [pair.json](../../evidence/v2/frontier/pair.json) | W1/W2 的四个实际三调用图、拷贝曲线、输出和前缀起点 |
| [cut.json](../../evidence/v2/frontier/cut.json) | 20 个形状各三臂的设备样本，引用 GPU 校准摘要 |
| [native.json](../../evidence/v2/frontier/native.json) | 6 种条带宽度 × 9 种缓存深度，输入档案和生成夹具摘要 |
| [rtl.json](../../evidence/v2/frontier/rtl.json) / [rtl-raw.zip](../../evidence/v2/frontier/rtl-raw.zip) | 三个写端和一个读端，原始仿真日志、Yosys 命令、综合记录与单元分类 |

`git_commit` 记录实验开始时的基线 `d076e94`。新代码的实际身份由记录内的逐文件 SHA-256 给出。归档将解释器绝对路径写作 `python`，综合日志中的工作区根路径写作 `<root>`。更换实现后另存实验，设备浮点和时钟采样不要求跨机器复现同一数字。冻结采样上的服务回放可按字节复核。

## 数据流与边界

```text
V2 traces.zip -> 原有 replay.load_trace / schedule -> 67 个 DAG 的描述统计
              -> W1/W2 两组提示变体 -> GPU 串行 / 原地复用 / Worker 合批
本机模型 -> 完整前向、分段 KV、设备与主机拷贝 -> gpu.json / pair.json
        -> 固定输入算子旁路 -> cut.json -> 每个批量、长度的干预比例
Mooncake 两份文件 -> 父链校验 -> 全长度局部性
                            -> 8K 域内的到达队列 -> 设备成本表 -> sweep.csv
TraceLab -> 提供商计数和工具延迟分位数 -> summary.json
原生掩码流 + ISA 读扇区 -> 页内双射和缓存扫描 -> 写入与读回夹具 -> RTL 仿真 / 技术映射
```

公开文件不提供等价的 token、模型和工具依赖。三条数据流各自评估，不按用户身份拼接。Mooncake 原模型和集群不等同于 Qwen3 单卡。TraceLab 的工具延迟只取非负、有限的 `tool_wall_latency_ms`。前缀比例只纳入合法的 `0 ≤ prefix_tokens ≤ input_tokens_total` 且总输入为正的行，Codex 的 12 行不符合，其他字段独立统计。

### 服务模型

- 每项请求为 `Request(arrival, prompt, output, blocks)`。到达单位 ms。按文件序保留同刻并发。输入检查需要非负整数、正输入输出、非降到达序和 `ceil(prompt/512)` 个标识。完整块 ID 对应唯一父节点，最后的部分块不进缓存。输出无块标识，不能发布为后续命中。两个文件使用独立的空池。
- `Config` 允许 1、2、4 个活动槽。每槽预留 8,192 个 token，BF16 占 896 MiB。活动槽不被淘汰。默认额外 4,096 MiB 本地留存，最多 73 个 56 MiB 块。主机容量独立，65,536 MiB 是反事实配置。模型按逻辑预算计费，不保证任意设备可同时容纳权重、运行时、临时缓冲和池。
- `lru` 把祖先放在后代之后更新，使共享根更晚被逐出。`second` 另设最多两倍块数的历史目录，见过一次才允许插入。两者发布时保护当前命中祖先，只收费实际新增块。预填充完成后写入留存池，D2H 不免费，活动和留存内容分开。后续请求在冷算、设备命中、设备加主机连续命中间选择预计时间最小项。成本按同长度连续搬移估计，碎片、哈希和分配器开销未另收费。
- 默认 FCFS。`window=16` 只在已经到达的前 16 项中挑选最接近活动平均长度的提示，队首被跳过 15 次后强制服务。决策不读未来输出长度。单设备按到达准入，prefill 独占，产生首个 token，随后最多连续执行 16 步 decode，遇到首个 EOS 提早结束当前量程并重新准入。末输出无需再读回模型。三行按四行估算，长度按最长行填充。一个量程的步时取中点插值，`quantum1` 是逐步对照。输出只有一枚 token 时，发布给用户的时间早于缓存写出，写出仍计入设备忙时和后续排队。
- 前向按实测前缀和新增长度双线性插值。新增长度小于 32 用最小档，单 token 命中走解码表。最佳解码时间取 Triton 和 cuDNN 各自插值后的较小值，按形状切换不计额外成本。算子翻倍使用 `步时 × (1 − 独立旁路比例/2)`，没有把注意力和线性层节约量相加。`instant_copy_bound` 免去本地复制时间和流量，`host_overlap_bound` 仅隐藏能与同次计算重叠的 H2D 部分。两者都是乐观界。
- `finish_s` 为首到达至末服务和写出结束，`busy_s` 为五个计费项之和。`output_tok_s` 包括空闲，`busy_tok_s` 只按忙时归一。`wait95_ms` 截止准入，`ttft95_ms` 截止首个输出，`jct95_ms` 截止最后一个输出，均从请求到达计时，取最近秩分位数。`kv_efficiency` 为解码所需逻辑 KV 字节除以填充后的逻辑字节。`h2d_ms` 为未隐藏部分。没有 DRAM PMU、功耗和端到端 SLO 实测。
- 增加实验时，在 [settings](../../tools/v2/frontier.py) 加配置，或直接传 `simulate(calls, costs, cfg)`。超出 8K 时须补三种批量的校准和活动预算，当前代码拒绝超域外推。原生 ISA 多资源模型继续由 [resource_model.py](../../tools/v2/resource_model.py) 负责，列数、外存周期和本工具的 CUDA 时钟不可混用。

## 重新采集设备窗口

实测环境为 Python 3.12.14、PyTorch 2.7.1+cu128、cuDNN 9.7.1、Transformers 4.51.3、triton-windows 3.3.1.post21、RTX 5070，驱动 610.88。使用独立虚拟环境、匹配的 CUDA PyTorch 和 [主机依赖](../../configs/v2/requirements-host.txt)。Linux 可使用兼容的 Triton，但需重新计时和校验。模型文件应与[仓库清单](../../models/Qwen3-0.6B-hf/risc-kv-model-manifest.json)逐项一致。默认位置为 `models/Qwen3-0.6B-hf`，其他位置给三个设备命令分别指定 `--model DIR`。

```bash
python -m pip install -r configs/v2/requirements-host.txt
# Windows，在已经安装兼容 CUDA PyTorch 的环境中执行
python -m pip install triton-windows==3.3.1.post21
python -B -X utf8 tools/v2/frontier_gpu.py --quick --output build/frontier/check.json
python -B -X utf8 tools/v2/frontier_gpu.py --output build/frontier/device.json
python -B -X utf8 tools/v2/frontier_pair.py --output build/frontier/workflows.json
python -B -X utf8 tools/v2/frontier_cut.py --gpu build/frontier/device.json --output build/frontier/operators.json
python -B -X utf8 tools/v2/frontier.py --gpu build/frontier/device.json --pair build/frontier/workflows.json --cut build/frontier/operators.json --output build/frontier/replay-b
```

- [设备运行器](../../tools/v2/frontier_gpu.py)使用 HF 权重及 RMSNorm/RoPE，显式下右对齐的分段因果掩码。首轮 Windows wheel 缺 FlashAttention，计时前终止，见[失败清单](../../evidence/v2/frontier/pilot-failure.json)。最终强制使用支持的 cuDNN 内核。单行解码可把两枚同 KV 头的查询作为两个独立非因果行，或由 [Triton](../../tools/v2/frontier_decode.py) 分段计算归一化结果和 log-sum-exp 后合并。
- 6 个不同形状、不同批成员的解码测试与 FP32 SDPA 比较，最大绝对误差 0.001813。W1 三提示 × 冷算、分段、单步共 9 次完整词表比较，HF eager 参考余弦最低 0.99942，首 token 全部相同。恢复前污染前缀，核对串行和双流恢复的 KV 与 logits。长输入为形状压力测试，未将重复 token 当真实长文或质量数据。
- [短图](../../tools/v2/frontier_pair.py)保留两个 Worker 的实际输入和反馈，执行三条配对图。串行冷算、前一请求原地复用和等长 Worker 合批的工作集不同，KV 分配量逐项记录。算子旁路仅在 [cut](../../tools/v2/frontier_cut.py) 捕获静态图时替换算子，已保存激活需额外显存。测量顺序循环轮换，旁路每臂 21 次，短图 15 次。样本全部来自同一设备同一采集轮，不能解释成独立机器或多种功率条件。
- 可选图表使用 Matplotlib 3.10.8。执行 `python tools/v2/frontier_figure.py --output build/frontier/crossing.svg`。

## 原生 RTL

```bash
python -B -X utf8 tools/v2/frontier_native.py --output build/frontier/native-a
python3 -B tools/v2/frontier_rtl.py --native build/frontier/native-a --output build/frontier/rtl-a
```

第二条在 Linux 或 WSL 环境中执行，`iverilog`、`vvp`、`yosys` 和与之配套的 `yosys-abc` 需可用。实测 Icarus 12.0、Yosys 0.52，使用 `synth_xilinx -family xcu -noiopad -noclkbuf`。若 Icarus 解压在非标准前缀，可设 `IVL_ROOT` 到含 `ivlpp` 的目录。归档只保留必要日志，夹具由已有 zip 重建，不需要模型或 Vivado。

[布局扫描](../../tools/v2/frontier_native.py)复用原生地址解码和旧布局独立物理映射。每个 VT 掩码必须恰好开启 1 B，地址必须属于当前 tag、正确追加位置和独占帧。记录差值基于原始尾部为零的检查点。两行理想缓存按全相联 LRU 模拟，真实写端用直接映射。读缓存深度以 64 B 行计，排序键为槽、头、64 位置块、通道。读 tile 包含 0、部分及完整 64 行。测试夹具将数据与原 ISA 结果逐拍比较。

写端的 `in_last` 封闭命令，普通 CPU 复位不会擦除状态。`wr_ready` 表示下游接收，`wr_retired` 才允许释放，未知返回或错误进入隔离，`done_valid` 持续到消费。上游必须先确认权限并保留映射。模拟以伪随机种子 `0x74401234` 检查冲突、同拍返回、迟到退休和背压。读端种子 `0xbeef7440`，启动前拒绝超过 64 行的描述符。实际 SoC 还需满足读后写顺序、被取消命令排空及跨代资源释放合同。
