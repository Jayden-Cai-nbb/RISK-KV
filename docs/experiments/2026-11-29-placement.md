# W6 FPGA 资源选型

两个 Worker 读取同一份 VU440 布线及首八个真实 token 的 prefill 数据。Reducer 只能看到两个 Worker 实际生成的消息。任务要求在给定 LUT 预算且寄存器间 setup/hold 满足约束的候选中，返回服务周期最短的列数。四列候选用 73,854 LUT、8,550,217 拍，八列用 135,300 LUT、5,511,156 拍。两组计算工作和实际 DDR 流量相同。[布线证据](../../evidence/v2/mxu-columns/area.json) · [真实核服务周期](../../evidence/v2/mxu-columns/forecast.json)

| LUT 预算 | 按测量应选 | BF16 两个 Worker → Reducer | 原生 INT8 两个 Worker → Reducer | 三次调用的输入 token 总数 |
| ---: | ---: | --- | --- | ---: |
| 80,000 | 四列 | 4、4 → 4 | 4、4 → 4 | 614 |
| 140,000 | 八列 | 4、4 → 4 | 4、4 → 4 | 617 |

两种后端使用相同 Qwen3-0.6B、分词器和贪心采样。每个请求都生成一位数字并遇到真实 EOS。BF16 独立生成核对了 12 个输出 token。原生 INT8 每个预算运行 158 次模型核调用。四个 Worker 的输入都含有完整的两行证据，高预算时两个 Worker 得出相同的错误选择，Reducer 沿用它。离线验收依照实测约束将该选择标为需要复核。这两个预算用于检查具体决策路径。[两种后端的原始 trace、实际工具结果和应用核验](../../evidence/v2/placement-admission/summary.json)

PRD 用 W4 表示多会话混合负载，W5 表示低共享压力负载。首批选型采集使用临时 ID `W4-vu440-*`，归档保留了原始 ID、时间和文件摘要，目录中的正式负载是 W6。首次 CUDA 运行加载到缺少 Qwen3 支持的 Transformers 4.48.3，原始失败清单已保留。成功实验使用离线的 Transformers 4.51.3。

两个预算已在同一 PicoRV32 固件中作为两条并发冷图运行。四个工具事件分别携带两种 MXU 的实测值，每个消息含 126 个 token。任务描述符提供每个 Worker 的其余提示词，以及 Reducer 应插入实际消息的位置。部署器复用四槽交付包的 35 个程序、整幅 1,362,410,240 B DDR 镜像及低 32 KiB 的指令和数据初始化区。描述符从 CPU 地址 `0x8000` 开始，原 W1/W2 的 16 项任务用同一编译入口可逐字节再生产原 ROM。

实际 RV32 指令与 openTPU ISA 功能联仿完成 324 次派发，含 310 次 prefill、12 次生成和 2 次整槽清理，六次模型调用共执行 582,962,642,944 次 INT8 MAC。独立的静态原生程序逐次核对完整 151,936 项 logits、有效 KV、28 层完整槽和下游输入。两条图都发布 `4`，准确保留了高预算案例的模型误判。本项归档衡量任务、数值和数据绑定。[固件、派发流、独立数值与工作量](../../evidence/v2/placement-admission/runtime.json)

```bash
python3 -B tools/v2/workload.py --maservebench build/MAServeBench --model "$MODEL" --device isa \
  --cases W6 --prompt-policy grounded --max-new 8 --output build/w6-isa
python3 -S -B tools/v2/placement_report.py verify --output evidence/v2/placement-admission
python3 -B tools/v2/placement_dag.py --base build/cold-input --evidence evidence/v2/placement-admission \
  --model "$MODEL" --output build/w6-image
python3 -B tools/v2/dag_isa.py run --input build/w6-image --isa build/four-isa --build build/dag-cpu --output build/w6-run
python3 -B tools/v2/dag_isa.py reference --input build/w6-image --isa build/four-isa --model "$MODEL" --output build/w6-gold
python3 -B tools/v2/dag_isa.py compare --run build/w6-run --reference build/w6-gold --output build/w6-comparison
python3 -S -B tools/v2/placement_runtime_report.py verify --output evidence/v2/placement-admission
```
