# 八行 prefill 在 64K 字 TMEM 上的实测

## 完整 W1 的设备计时

在同一份可接受八行的 RTL 上，把 30 对连续且不发出 logits 的四行 prefill 合并。两组使用同一个 PicoRV32 代码段、同一个权重与程序镜像、四列 MXU、QD16 和种子 7440。两次命中各恢复 49 和 14 个 token。两组均计算 250 个 prefill token、3 个 decode token，合计 115,101,671,424 次 INT8 MAC。六份 151,936 项 logits、九次两槽完整 KV、两个 Worker 消息和最终答案 `9` 全部相同。[逐命令事件与数据](../../evidence/v2/w1-prefill-wide/raw.zip) · [114 项命令](../../evidence/v2/w1-prefill-wide/commands.csv)

| 同一连续工作流 | 四行 | 八行 |
| --- | ---: | ---: |
| 设备 JCT，从首次命令接受至最终 CQ，周期 | 332,416,038 | 305,860,628 |
| 从工具计时开始至最终 CQ，周期 | 332,541,103 | 305,985,693 |
| prefill 命令数 | 63 | 33 |
| prefill 服务周期 | 305,225,039 | 278,682,383 |
| prefill 的 NPU 运行周期 | 305,206,512 | 278,666,783 |
| prefill 的 MXU 有效推进 | 230,978,464 | 230,978,464 |
| prefill 的 MXU 数据块等待周期 | 38,249,984 | 8,442,011 |
| prefill 的 MXU 排空等待周期 | 7,712,465 | 10,938,037 |
| prefill 实际矩阵权重读 B | 28,224,712,704 | 15,006,633,984 |
| prefill 实际尺度读 B | 462,472,704 | 244,852,224 |
| 全 W1 的 native 读 B | 32,625,827,328 | 19,182,175,488 |
| 全 W1 的 native 写 beat 字节 | 518,309,376 | 518,309,376 |
| PicoRV32 指令 / MMIO 传输 | 28,185 / 942 | 25,205 / 552 |

四行内核重复读取投影权重。扩大输入块后，prefill 矩阵权重读量减少 46.83%，MXU 等待数据块减少 29,807,973 拍。两组尺度单独等待均为零。排空等待增加 3,225,572 拍，其余 NPU 活动增加 42,672 拍，合计 NPU 运行周期净减 26,539,729。有效推进占 NPU 运行周期的比例由 75.68% 升至 82.89%。实际 prefill 算术强度由每个 native 读写 beat 字节 3.626 MAC 升至 6.365 MAC。两路中任一 native 通道受阻的周期由 51,556,847 降至 29,440,896，此计数可与 MXU 等待重叠。[完整 PMU 与计数器](../../evidence/v2/w1-prefill-wide/summary.json)

整机节省 26,555,410 拍，降幅 7.9886%。其中 prefill 服务缩短 26,542,656 拍，命令交接缩短 15,207 拍，其他命令合计多用 2,453 拍。预先冻结的固定每次节省量预测高估 JCT 2,503 拍（+0.000818%），固定服务比例预测误差为 −0.11919%。native 读量预测高估 3,840 B，矩阵操作数载荷预测误差为 0 B。这是同一 W1 的单种子配对，远端实物另用一份双计划 ROM 和同一候选位流测量。[预测输入](../../evidence/v2/prefill-tile/full-w1-forecast.json) · [站点步骤](../v2/vu440-handoff.md)

逐层归因按实际程序中 MM 源地址区分 Q/K/V/O 投影、门控/上投影/下投影、注意力 QK/PV 和输出头。每条命令的算术、矩阵块、KV 块和 MXU 推进均与 RTL 计数核对。三项 MLP 投影合占 prefill 已发出 MAC 的 58.32%。仓库保留 40 个分组，下面的命令可从归档生成全部 25,716 行逐命令、逐层明细。[算子数据](../../evidence/v2/w1-prefill-wide/operators.json)

```bash
python3 -S -B tools/v2/w1_tile_report.py verify --evidence evidence/v2/w1-prefill-wide
python3 -S -B tools/v2/w1_operators.py --evidence evidence/v2/w1-prefill-wide \
  --verify evidence/v2/w1-prefill-wide/operators.json --detail build/w1-command-layers.csv
```

## 首八个输入的编译与数值实验

使用 W1 首个 Worker 的前八个真实 token。原始八行编译在 Qwen3 Attention 申请 16,640 字查询 tile 时失败，当时已有 50,480 字在用。提前释放归一化激活后，剩余 TMEM 被分散的空闲区仍不能容纳整块查询。候选按 token 行分配旋转后的查询，把残差加法写入刚生成的输出缓冲。MXU 仍为四列，外存模型和存储退休接口使用同一配置。

| 28 层、8 个输入 token | 两次四行 | 一次八行 |
| --- | ---: | ---: |
| prefill 设备服务周期之和 | 9,434,807 | 8,550,217 |
| INT8 MAC | 3,584,000,000 | 3,584,000,000 |
| 矩阵权重载荷 B | 880,803,840 | 440,401,920 |
| 实际 native 读 B | 945,525,760 | 497,404,160 |
| 实际 native 写 B | 15,138,816 | 15,138,816 |

设备服务周期减少 9.3758%，实际读取减少 47.3939%。四列 MXU 还需完成相同算术，故周期收益小于权重读取降幅。两种计划共用同一模型、镜像和后续的单行核；第九个真实输入的 151,936 项 logits 和两槽完整 KV 均与逐 token 冷算相同，贪心 token 为 902。该表从首个设备命令接受计到八个 token 退休。[原始事件和共同 logits](../../evidence/v2/prefill-tile/raw.zip) · [计量结果](../../evidence/v2/prefill-tile/summary.json)

```bash
OPENBLAS_NUM_THREADS=1 python3 -B tools/v2/prefill_tile.py --fixture build/w1-input --output build/tile-input
python3 -B tools/v2/n0_rtl.py build --output build/tile-rtl
for arm in tile4 tile8; do
  python3 -B tools/v2/n0_rtl.py run --build build/tile-rtl --fixture "build/tile-input/$arm" \
    --seed 7440 --stall 10 --latency 8 --write-lag 12 --output "build/$arm"
done
python3 -S -B tools/v2/tile_report.py verify --evidence evidence/v2/prefill-tile
```

### 完整 W1 配对的复现

保留同一 49/14-token 命中、两槽、四列 MXU 和 QD16。将 30 对相邻且均不输出 logits 的四行命令合并，保留原解码、消息写入和末段 logits 命令。30 个宽程序与既有程序共同安装到一份不可变镜像，四行、八行两种调度都在同一份可接受八行的 RTL 上测量。两者共享代码段，部署表分别含 72 和 42 项。所有模型任务合计执行 115,101,671,424 次 INT8 MAC。

```bash
OPENBLAS_NUM_THREADS=1 python3 -B tools/v2/w1_tile.py --fixture build/w1-input --output build/w1-wide-input
python3 -B tools/v2/w1_tile.py --fixture build/w1-input --check-existing build/w1-wide-input --output build/w1-wide-compiler
python3 -B tools/v2/w1_rtl.py build --max-prefill-rows 8 --native-queue-depth 16 --output build/w1-wide-rtl
for arm in tile4 tile8; do
  python3 -B tools/v2/w1_rtl.py run --build build/w1-wide-rtl --fixture "build/w1-wide-input/$arm" \
    --firmware build/w1-fw --mode restore --restore-path auto --weight-map build/prefill-regions/weights.txt \
    --seed 7440 --stall 10 --output "build/w1-full-$arm"
done
python3 -S -B tools/v2/w1_tile_report.py collect --build build/w1-wide-rtl --fixture build/w1-wide-input \
  --firmware build/w1-fw --regions build/prefill-regions --compiler build/w1-wide-compiler \
  --tokenizer "$MODEL/tokenizer.json" --tile4 build/w1-full-tile4 --tile8 build/w1-full-tile8 --output build/w1-wide-evidence
```

扩大硬件上限后，旧形式监视器仍将合法的 `count=8` 当成错误。用同一实验上限分别参数化 DUT 和监视器后，通过 native、仲裁和退休安全的时间归纳、20 步生命周期检查及生命周期归纳。另存合法八行进入计算的可达见证、旧写退休后的跨代恢复见证和原始失败现场。[形式证据](../../evidence/v2/prefill-tile/wide-formal.zip)

完整实测收尾前，按首个八-token 窗口冻结了固定每次节省量和固定服务比例两种外推。两种计算均扣除被合并命令间实际存在的 15,207 拍间隔，预测设备 JCT 分别为 305,863,131 和 305,496,064.77 拍。[冻结预测](../../evidence/v2/prefill-tile/full-w1-forecast.json)
