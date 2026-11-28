# 八行 prefill 在 64K 字 TMEM 上的实测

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

完整实测收尾前，按首个八-token 窗口冻结了两种外推：每次合并节省相同服务周期，以及每次合并达到相同相对收益。两种计算均扣除被合并命令间实际存在的 15,207 拍间隔，预测设备 JCT 分别为 305,863,131 和 305,496,064.77 拍。[冻结预测](../../evidence/v2/prefill-tile/full-w1-forecast.json)
