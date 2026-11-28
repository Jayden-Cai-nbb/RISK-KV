# 同一 NPU 上的四 Worker 解码配对

从已归档的 W1 和 W2 各取两个真实 Worker，分别冷算到提示的倒数第二个 token。四个槽的起始位置为 107、107、164、164。共同检查点包含同一原生 INT8 Qwen3-0.6B 的全部权重、28 层 KV 和批处理表。随后各臂运行末个提示 token 和一次使用自身贪心结果的 decode，得到 `24/24/15/19`，下一步都生成 EOS `151645`。两组硬件运行使用同一 Verilator 可执行文件、同一内存种子与延迟、同一程序区和相同数值检查。另以静态单行 ISA 作为独立参考，W1 还与既有冷算向量交叉核验。

| 两轮合计 | 逐上下文 | 四行合批 |
| --- | ---: | ---: |
| 实际 NPU 派发 | 8 | 2 |
| 描述符接受到可用 CQ 的周期之和 | 45,171,452 | 13,052,988 |
| NPU 运行周期 | 45,170,092 | 13,052,467 |
| MXU 实际推进周期 | 38,166,528 | 10,229,760 |
| 执行的 INT8 MAC | 5,002,756,096 | 5,002,756,096 |
| ISA 矩阵权重载荷，B | 4,767,875,072 | 1,191,968,768 |
| 双通道实际退休读，B | 4,987,978,752 | 1,354,738,432 |
| 双通道实际写 beat 字节，B | 20,001,280 | 20,001,280 |

四行共享一遍矩阵权重，将这个阶段加速 **3.46062 倍**。相同的 1,735 指令合批内核在两步间复用，输入 token 和步号取自设备地址表。读取上一轮原生输出发生在匹配 CQ 和双通道退休以后，四个物理槽都有独立的 512-token KV 空间。实验台在安静边界提交参数，数据只涵盖从共同热检查点到四个 EOS 的服务时间。工具、前置 prefill、通用固件排队和两个 Reducer 的时间另行计量。[计数与数值摘要](../../evidence/v2/four-worker-batch/summary.json) · [逐算子及原始 RTL 事件](../../evidence/v2/four-worker-batch/raw.zip)

```bash
OPENBLAS_NUM_THREADS=1 python3 -B tools/v2/agent_batch_trial.py --fixture build/w1-input --output build/four-isa
python3 -B tools/v2/agent_batch_rtl.py pack --isa build/four-isa --output build/four-image
python3 -B tools/v2/agent_batch_rtl.py build --output build/four-rtl
for arm in serial batch; do
  python3 -B tools/v2/agent_batch_rtl.py run --arm "$arm" --input build/four-image --build build/four-rtl --output "build/four-$arm"
done
python3 -B tools/v2/agent_batch_evidence.py collect --isa build/four-isa --input build/four-image --build build/four-rtl \
  --serial build/four-serial --batch build/four-batch --output build/four-evidence
python3 -S -B tools/v2/agent_batch_evidence.py verify --evidence evidence/v2/four-worker-batch
```
