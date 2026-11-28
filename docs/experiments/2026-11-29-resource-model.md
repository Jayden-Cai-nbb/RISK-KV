# 资源事件回放与独立留出

事件模型为 CPU、NPU、DMA、工具和 KV 分配登记依赖。一个设备操作在计算和自身 DDR 传输均退休后才释放资源；新传输到达或旧传输结束时，重新分配共享 DDR 带宽。有限 KV 帧在对应完成事件释放，同一物理 NPU 可选保留一组受 SRAM 容量与 tile 粒度约束的矩阵块。已就绪且位于相同 Attention 区间的 decode 可以合批。

校准使用 W1/W2 四 Worker 的原生层/算子/tile 数据、完整 W1 的命令计数和真实 Q/K/V 的队列/延迟扫描。最快训练样本在该内存配置下交付 110.894 B/core-cycle，两路 64 B 通道是物理上限。每个核以实际 MAC 行数计算 MXU 推进下界，以 ISA 载荷和标定的辅助读写估算 DDR 服务，两者取较长者，再计入不能重叠的控制与其他计算。loader 单独区分程序命中和装载。模型、参考 trace 与冻结预测保留独立摘要。

| RTL 留出窗口 | 预测周期 | 实测周期 | 相对误差 |
| --- | ---: | ---: | ---: |
| 两条独立 GSM8K 图的四个热 Worker，各执行末提示 token 与一步反馈，逐槽 | 45,171,436 | 45,171,452 | −0.0000354% |
| 同一留出窗口，四行合批 | 13,053,066.86 | 13,053,750 | −0.00523% |
| 历史独立 N0 的五条 prefill/decode 命令 | 27,923,874.50 | 27,521,115 | +1.46346% |

GSM8K 使用冻结的 `gsm128/W3-gsm8k-0001` 和 `0002`，两条 trace 与训练集互斥。先用 ISA 工作量冻结预测，再运行真实 RTL 验证八组全 logits、KV 和反馈 token。两臂都处于训练覆盖的单个 256-position Attention 区间，矩阵形状及 MAC 数相同。直接沿用训练阶段的总周期对这次逐槽留出恰好得到零误差，对合批得到 −0.00584%。N0 的程序、位置与 prefill/decode 组合不同，可用于观察迁移误差。[冻结预测和实测误差](../../evidence/v2/resource-model/summary.json) · [GSM 原始数值及 RTL 事件](../../evidence/v2/resource-model/heldout/raw.zip)

完整冷工作流的投影使用 W2 和一个 GSM8K 图的真实 DAG、工具释放时间、提示长度和输出长度。扫描 prefill 行数、合批行数、NPU 数和列数、DDR 限额、队列深度、读延迟、SRAM 驻留、存储 tile 粒度、KV 页长、容量和调度策略。32 个点中有 31 个可驻留。默认单 NPU、四行 prefill、16-token 页、96 MiB KV 的结果为 1,813,792,836 个**模型周期**。这些冷图配置使用历史 trace 长度规划 KV 容量，尚无相应全图 RTL 误差；面积、能耗也需独立实测。[32 个资源配置](../../evidence/v2/resource-model/configurations.csv) · [容量与 Pareto 结果](../../evidence/v2/resource-model/system.json)

```bash
python3 -B tools/v2/resource_model.py calibrate --native evidence/v2/qkv-native/cases.csv --output build/resource-cal
python3 -B tools/v2/system_dse.py --calibration build/resource-cal --output build/system-dse
python3 -S -B tools/v2/resource_evidence.py verify --evidence evidence/v2/resource-model
```
