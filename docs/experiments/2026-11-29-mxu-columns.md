# 八行 W1 的物理 MXU 列数

固定八行 prefill、两次前缀命中 49/14 token、QD16、随机种子 7440 及存储退休条件，八列使完整 W1 的设备 JCT 减少 **91,222,604 拍（29.8249%）**。两组各完成 42 个命令、250 个 prefill token 和 115,101,671,424 次 INT8 MAC，六份完整 logits、九次双槽 KV 检查及最终答案 `9` 一致。[完整配对与冻结预测误差](../../evidence/v2/mxu-columns/summary.json) · [逐命令周期与访存](../../evidence/v2/mxu-columns/commands.csv)

| 原生 RTL 实测 | 四列 | 八列 |
| --- | ---: | ---: |
| 首次接受到最后 CQ 的设备 JCT，拍 | 305,860,628 | 214,638,024 |
| Prefill 服务，拍 | 278,682,383 | 187,459,369 |
| Prefill NPU 运行，拍 | 278,666,783 | 187,443,806 |
| Prefill MXU 推进，拍 | 230,978,464 | 127,759,264 |
| Prefill 等待数据块，拍 | 8,442,011 | 24,595,090 |
| Prefill 等待尺度，拍 | 0 | 0 |
| Prefill 矩阵权重实际读取，B | 15,006,633,984 | 15,006,633,984 |
| 全流程 native 读 / 写 beat 字节，B | 19,182,175,488 / 518,309,376 | 19,182,175,488 / 518,309,376 |
| 固件退休指令 / MMIO 传输 | 25,205 / 552 | 25,205 / 552 |

Prefill 减少 91,223,014 拍，其余命令合计增加 410 拍。阵列推进减少 103,219,200 拍，同时数据块等待增加 16,153,079 拍。整机平均吞吐由 376.32 提升到 536.26 MAC/core-cycle，native 读取由 62.72 增至 89.37 B/core-cycle。两组算术强度均为 5.84 MAC/native 读写字节。首块收益外推高估 JCT 0.024%，只替换阵列周期的预测低估 5.59%。

四列历史构建使用测试封装中的 PicoRV32，八列构建复用了移出的生产 CPU/RAM 模块。初次归档时逐源比较发现该差异。已保存前后两版封装并检查顶层观察信号仍取自同一 CPU 指令计数器。其余计算和存储 RTL 的唯一差异为 MCOLS。首次派发时刻、42 次 CQ 到消费间隔、41 次后续派发间隔逐项相同。两个固件 PMU 中只有阻塞等待周期不同，差值与全部命令原生服务周期之差、整机 JCT 差均为 91,222,604 拍。[实际封装、原始事件与控制时间复核](../../evidence/v2/mxu-columns/full-raw.zip)

### 短核与预先冻结的预测

完整八行 W1 在四列 MXU 上仍需 245,103,648 次阵列推进。候选使用同一 openTPU 模块，将物理列数从 4 改为 8，固定 D=128、16 行 ACT、64K 字 TMEM、4 条 epilogue lane、QD16、权重和程序。构建器从冻结的 `rkv_m1_compute.sv` 生成私有副本，只替换 MCOLS 绑定。Verilator 生成层次中逐列核对了 0 至 7 的八个 column end。

| 首八个 W1 输入，28 层 | 四列 × 八行 | 八列 × 八行 |
| --- | ---: | ---: |
| 服务周期 | 8,550,217 | 5,511,156 |
| 发出的 INT8 MAC | 3,584,000,000 | 3,584,000,000 |
| native 读 B | 497,404,160 | 497,404,160 |
| native 写 beat 字节 | 15,138,816 | 15,138,816 |

两组首八个输入后的两槽完整 KV 一致。第九个真实输入使用相同的单行程序，全部 151,936 项 logits、完整 KV 与 greedy token `902` 一致。宏观预测采用已归档四列八行的完整 W1。按每个八行块节约 3,039,061 拍外推，设备 JCT 为 214,688,798 拍。只替换阵列推进数并固定其余时间的预测为 202,641,428 拍。完整流程等量算术为 115,101,671,424 次 INT8 MAC，两组预测均在八列整机结果之前冻结。[短实验与冻结预测](../../evidence/v2/mxu-columns/forecast.json)

### VU440 独立布线

| MXU，生产 RAM 与 DSP 实现 | 四列 | 八列 |
| --- | ---: | ---: |
| LUT | 73,854 | 135,300 |
| FF | 49,816 | 90,415 |
| BRAM tile | 32 | 45.5 |
| DSP | 58 | 90 |
| 寄存器间 setup 余量，ns | +7.914 | +4.981 |
| 寄存器间 hold 余量，ns | +0.040 | +0.041 |

Vivado 2019.1 在 `xcvu440-flga2892-1-c`、20 ns 的相同 OOC 约束下只更改 elaboration 的 MCOLS。零 I/O 延迟下全局最差 hold 均为 −0.165 ns。八列的短核吞吐约为四列的 1.55 倍，LUT 数约为 1.83 倍。整机时序和实物功耗另由站点测量。[真实综合参数、资源和时序](../../evidence/v2/mxu-columns/area.json)

物理列数选择已接入站点构建。四列与八列的编译输入均通过同一板级顶层的九个厂商 IP、484 个端口展开检查。八列绑定与上述实际 RTL 试验使用的计算模块逐字节相同。两种实现可复用已交付的八行联合 W1 镜像；各自独立生成位流，并在站点完成 DDR、时序、取消和数值验收。[站点接口及参数证据](../../evidence/v2/mxu-columns/board.json)

实验站源码补充包固定于 `dcfd6e1`，两次构建得到相同的 2,762,222 B ZIP。以实际基础包和宽 prefill 包为前置，在全新目录离线检出后，完整 W1 复验、69 项回归、源码完整性检查和八列站点预检均通过。位流与配对探针在 VU440 站点生成。[补充包 SHA-256、依赖及离线回执](../../evidence/v2/mxu-columns/delivery.json)

### 权重驻留的容量上界

按实际执行的 28 层 MM 指令顺序重建矩阵访问。每条命令的有效权重字节都与 RTL 的权重块数核对。四行和八行 W1 分别流过 30,000,021,504 B、16,787,963,904 B 矩阵操作数。以 128 KiB 或 512 KiB 为 tile，扫描 128 KiB 至 8 MiB SRAM。各核会完整扫过投影权重，所有测试容量的全相联 LRU 均没有跨命令命中。

另一策略固定保留第一批不可变矩阵 tile，并计入从冷 SRAM 装入一次的成本。8 MiB 驻留在完整四行、八行 W1 上分别可少取 545,259,520 B 和 293,601,280 B，分别相当于实测 native 总读取的 1.67% 和 1.53%。这里按地址流估算可避免的权重字节，延迟收益还取决于计算与 DDR 的重叠。现有数据优先支持宽 tile 内复用和增加有效并行列数。[全部容量点](../../evidence/v2/mxu-columns/sram.json)

```bash
python3 -B tools/v2/n0_rtl.py build --mxu-columns 8 --output build/mxu8-n0
python3 -B tools/v2/n0_rtl.py run --build build/mxu8-n0 --fixture build/tile-input/tile8 --seed 7440 --stall 10 --output build/mxu8-pilot
python3 -S -B tools/v2/mxu_columns_report.py verify-forecast --output evidence/v2/mxu-columns
python3 -B tools/v2/w1_rtl.py build --mxu-columns 8 --max-prefill-rows 8 --native-queue-depth 16 --output build/mxu8-w1
python3 -B tools/v2/w1_rtl.py run --build build/mxu8-w1 --fixture build/w1-wide-input/tile8 --firmware build/w1-fw \
  --mode restore --restore-path auto --weight-map build/prefill-regions/weights.txt --seed 7440 --stall 10 --output build/mxu8-full
```
