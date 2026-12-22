# RISK-KV 推理研究开发交接

**接手分支为 `codex/v2-agent`。** 默认分支 `main` 保留 M1 的板级协作版本。两轮实验代码、报告和数据固定在 [`ecb44385fa3ea9ba902c9cd082dd295b9188bf1a`](https://github.com/Jayden-Cai-nbb/RISK-KV/commit/ecb44385fa3ea9ba902c9cd082dd295b9188bf1a)。本页和[下一阶段实验计划](next-experiments.md)在后续文档提交中加入。

**第一项开发任务是测量跳过零贡献位置后，原生存储桥实际少发了多少读请求。** 在四行权重广播、原始量化规则和事务退休语义都不变的条件下，先取得可复现的原生基线，再让新掩码旁路观测同一批请求。暂不替换现有 NPU。完成这项工作后，团队才有依据决定是否投入完整集成。

## 1　拿到正确版本并独立复核

在空目录执行。Windows 可使用 Python 3.11 以上，Linux 上按环境将 `python` 改为 `python3`。归档核验和源码检查只需标准库。完整运行 85 项测试需 NumPy。纯标准库环境会跳过两项页身份测试，不影响归档重算。

```bash
git clone --branch codex/v2-agent --single-branch https://github.com/Jayden-Cai-nbb/RISK-KV.git RISK-KV-v2
cd RISK-KV-v2
git merge-base --is-ancestor ecb44385fa3ea9ba902c9cd082dd295b9188bf1a HEAD
python -B -X utf8 tools/v2/balance_report.py --verify evidence/v2/balance
python -B -X utf8 -m unittest discover -s tb/v2 -v
python -B -X utf8 tools/release/verify_snapshot.py --source-check
```

| 检查 | 交接时的结果 | 若不一致，先查什么 |
| --- | --- | --- |
| 共享通路归档 | 两个原网格各 56/57，独立留出 12/15 | `summary.json` 中的源文件和输入散列。12/15 是瓶颈预判符合数，三个误判保留在表内 |
| V2 回归 | 装有 NumPy 时 85 项全部通过 | 先定位首个失败及其依赖文件。测试包括数值、归档、总线、取消与复用 |
| 历史开发树完整性 | `passed`，1,253 个文件，425 份证据 | 检查分支、换行和历史清单。这个检查的范围不覆盖全部新研究数据，需同时运行前两项 |

如果显示 `OK (skipped=2)`，先在测试虚拟环境执行 `python -m pip install numpy`，再重复单元测试。原生模型和 GPU 采集使用各自锁定的环境，详见下方说明。

需要重算服务回放时再执行下列命令。首次会下载约 61 MB 的三份匿名公开轨迹到 `build/frontier/input`，校验 SHA-256 后复用。期望看到 `Verified 144 rows.`。如果已有同名文件，可去掉 `--download` 并用 `--input DIR` 指向其目录。

```bash
python -B -X utf8 tools/v2/frontier.py --download --verify evidence/v2/frontier
```

如果研发分支后续已变化，可在另一目录重新克隆并执行 `git switch --detach ecb44385fa3ea9ba902c9cd082dd295b9188bf1a`，重现基线。实验清单中的 `d076e94` 是采集开始时的父提交。只检出该提交会缺少当时尚在工作树中的新脚本和证据。

## 2　先看结论，再决定复跑范围

| 问题 | 已有证据 | 可以据此做出的决定 |
| --- | --- | --- |
| 何时优先优化注意力 | 同为四请求、每请求 8,192 个可见位置，Qwen3 和 Qwen2.5 的 BF16 注意力旁路降幅分别为 59.03% 和 20.54%。[设备形状表](../../evidence/v2/balance/operators.csv) | 用整批有效 KV 字节与一遍投影权重字节之比初筛，接近 1 时实测两类算子 |
| 软件还能省多少 | 9 个实际混合批次，变长融合相对逐成员分段调用少 7.77%–15.09% 的设备时间，分段两臂 logits 逐位一致。[变长结果](../../evidence/v2/balance/long.csv) | 保留强变长基线。低精度方案单列首 token 偏差和多步质量 |
| 原型节省发生在哪 | 等 128 DSP 和一个 64 B 端口，带预取的原页到共享实现，W1/W2 的 P×V 从 823,448 降至 605,066 拍，GSM8K 从 632,185 降至 460,235 拍。[全层结果](../../evidence/v2/balance/summary.json) | 局部周期降低 26.52% 和 27.20%。历史热解码窗口的总流量反事实降幅只有 3.62%，暂不主张整机加速 |
| 是否另加计算单元 | 同一实现处理两行投影，相对单行减少 49.64% 周期。只覆盖八类采样投影各自的前 128 个输出通道。[投影表](../../evidence/v2/balance/projections.csv) | 原生阵列已经能四行复用权重。下一轮必须固定有效广播宽度和资源预算 |
| 系统性能缺什么 | [中断清单](../../evidence/v2/cold-native/interrupted.json)记录五组未完成的原生冷图。两组已有 W1 发布，缺 W2 最终发布及完整结束标记 | 原日志只能证明局部窗口。冷图联合完成时间、板级频率和能耗均待测 |

研究脉络按时间整理在[专用硬件收益边界](../experiments/2026-12-13-frontier.md)和[权重、KV 与共享乘加](../experiments/2026-12-13-balance.md)。前者有文献、请求级回放、回载临界条件和独立转置原型，后者有跨模型反例、精度误差、投影与 P×V 的联合数值验证。论文取数时保留两者各自的设备、精度、时间窗口和对照组。

## 3　按任务接手

| 接手方向 | 先读或修改的位置 | 原始数据、方法和验收入口 |
| --- | --- | --- |
| GPU 与推理软件 | [分组读与归约](../../tools/v2/balance_gqa.py)、[真实变长输入](../../tools/v2/balance_long.py)、[算子计时](../../tools/v2/balance_gpu.py) | [设备采样](../../evidence/v2/balance/devices.zip)、[质量表](../../evidence/v2/balance/quality.csv)、[冻结留出](../../configs/v2/balance-holdout.json) |
| 请求回放 | [输入合同](../../tools/v2/frontier_traces.py)、[成本与队列](../../tools/v2/frontier_sim.py)、[扫描入口](../../tools/v2/frontier.py) | [全量和子集统计](../../evidence/v2/frontier/summary.json)、[144 个服务配置](../../evidence/v2/frontier/sweep.csv)。输入加输出超过 8,192 的请求只做局部性统计 |
| RTL 与存储 | [共享实现](../../rtl/v2/rkv_pv_stream.sv)、[原生分页桥](../../rtl/v2/rkv_native_kv_pager.sv)、[读端](../../rtl/v2/rkv_paged_reader.sv) | [逐条计数和综合日志](../../evidence/v2/balance/pv-rtl.zip)、[1,632 行参数表](../../evidence/v2/balance/bus.csv)、[单核 AVX2](../../tb/v2/pv_avx.cpp) |
| 数值与联仿 | [指令截获及回灌](../../tools/v2/balance_trace.py)、[Verilator 通道](../../tools/v2/balance_live.py)、[独立整数参考](../../tools/v2/balance_vectors.py) | [原生采集](../../evidence/v2/balance/capture.json)、[逐命令记录](../../evidence/v2/balance/pv-live.zip)、[归档核验](../../tools/v2/balance_report.py) |
| 安全与恢复 | [闭环夹具](../../tb/v2/pv_stream.cpp)、[形式夹具](../../tb/v2/pv_formal.sv)、[求解脚本](../../tb/v2/pv_formal.ys) | [首个故障与量化边界](../../evidence/v2/balance/diagnostics.json)、[52 拍证明和可达记录](../../evidence/v2/balance/formal.zip)。证明仅覆盖指定两位置控制场景 |
| 整机与固件 | [四 Worker 入口](../../tools/v2/agent_batch_rtl.py)、[冷图驱动](../../tools/v2/dag_rtl.py)、[发布与事务跟踪](../../tools/v2/dag_native.py) | [热解码基线](../experiments/2026-11-29-four-worker-batch.md)、[冷图记录](../experiments/2026-11-29-cold-native.md)、[板级交接](vu440-dag-handoff.md) |

## 4　什么随仓库提供

- **可直接运行**。冻结的本地 DAG、逐项计时和数值摘要、派生的 P×V 真实向量、CPU 与 RTL 原始计数、综合和形式日志、模型版本与输入散列都已纳入 Git。首次做独立 RTL 实验时可直接使用 [`pv.zlib`](../../evidence/v2/balance/pv.zlib)，不必先生成 1.36 GB 的检查点。
- **需要另取**。模型权重和外部数据集保留在构建目录之外或 `build/`。Qwen3 按[固定版本清单](../../models/Qwen3-0.6B-hf/risc-kv-model-manifest.json)从[模型发布页](https://huggingface.co/Qwen/Qwen3-0.6B/tree/c1899de289a04d12100db370d81485cdf75e47ca)补齐。另两个模型、LongBench 和请求轨迹有带摘要校验的下载入口。来源见[第三方说明](../../THIRD_PARTY.md)。
- **需要重建**。原生镜像、Verilator 可执行文件、工具链、模型缓存和 FPGA 厂商产物不入库。命令中的旧 `build/...` 路径仅记录来源。按[共享通路手册](balance.md)重建独立 RTL、两组检查点和模型回灌，按[服务手册](frontier.md)重采集拷贝曲线与服务回放。复用旧数据不会重跑设备。
- **启动条件**。GPU 采集使用 RTX 5070、PyTorch 2.7.1+cu128、Transformers 4.51.3 和 triton-windows 3.3.1.post21。RTL 使用 Linux 或 WSL、Verilator 5.032、G++、Yosys 0.52 及配套 ABC。Windows 联仿默认调用 WSL 的 Ubuntu 发行版。避免把这些依赖装到只做归档核验的环境。

## 5　提交下一轮实验

从通过核验的版本创建个人分支，例如 `git switch -c codex/pv-burst-measurement`。用新的 `build/` 子目录保存每次运行。记录基线 SHA、实际改动的文件摘要、编译开关、输入 SHA、种子、原始计数、失败现场和结果表。旧归档会核对源文件散列，修改已绑定实现后应保留可检出的旧快照，并为新方案生成独立证据。不要只改旧摘要来让测试通过。

首个任务、消融顺序、停止条件和交付字段见[下一阶段实验计划](next-experiments.md)。变更提交时附上可执行命令、首个差异或配对结果，并明确是否改变模型语义、物理写责任或计时范围。
