# 八行 W1 的物理 MXU 列数

完整八行 W1 在四列 MXU 上仍需 245,103,648 次阵列推进。候选使用同一 openTPU 模块，将物理列数从 4 改为 8，固定 D=128、16 行 ACT、64K 字 TMEM、4 条 epilogue lane、QD16、权重和程序。构建器从冻结的 `rkv_m1_compute.sv` 生成私有副本，只替换 MCOLS 绑定。Verilator 生成层次中逐列核对了 0 至 7 的八个 column end。

| 首八个 W1 输入，28 层 | 四列 × 八行 | 八列 × 八行 |
| --- | ---: | ---: |
| 服务周期 | 8,550,217 | 5,511,156 |
| 发出的 INT8 MAC | 3,584,000,000 | 3,584,000,000 |
| native 读 B | 497,404,160 | 497,404,160 |
| native 写 beat 字节 | 15,138,816 | 15,138,816 |

两组首八个输入后的两槽完整 KV 一致。第九个真实输入使用相同的单行程序，全部 151,936 项 logits、完整 KV 与 greedy token `902` 一致。宏观预测采用已归档四列八行的完整 W1。按每个八行块节约 3,039,061 拍外推，设备 JCT 为 214,688,798 拍。只替换阵列推进数并固定其余时间的预测为 202,641,428 拍。完整流程等量算术为 115,101,671,424 次 INT8 MAC，两组预测均在八列整机结果之前冻结。[短实验与冻结预测](../../evidence/v2/mxu-columns/forecast.json)

```bash
python3 -B tools/v2/n0_rtl.py build --mxu-columns 8 --output build/mxu8-n0
python3 -B tools/v2/n0_rtl.py run --build build/mxu8-n0 --fixture build/tile-input/tile8 --seed 7440 --stall 10 --output build/mxu8-pilot
python3 -S -B tools/v2/mxu_columns_report.py verify-forecast --output evidence/v2/mxu-columns
python3 -B tools/v2/w1_rtl.py build --mxu-columns 8 --max-prefill-rows 8 --native-queue-depth 16 --output build/mxu8-w1
python3 -B tools/v2/w1_rtl.py run --build build/mxu8-w1 --fixture build/w1-wide-input/tile8 --firmware build/w1-fw \
  --mode restore --restore-path auto --weight-map build/prefill-regions/weights.txt --seed 7440 --stall 10 --output build/mxu8-full
```
