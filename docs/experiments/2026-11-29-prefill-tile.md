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
