# 四个真实上下文的分页 Attention 软件参考

同一份 W1/W2 Worker 热检查点分别装入私有页和共享页。按 token 身份选择最长前缀，后三个槽分别命中 49、3、76 个 token。每个描述符映射 28 层、每层 8 个 KV 头的一组物理平面。K、KS、VS 可按位置索引，V 在页内转置。共享末页发生写入时只复制已发布的前缀。实际运行前将四个旧连续 KV 槽全部置零。两步原生程序的 QST、Attention 矩阵和尺度访问从页表寻址，所有八组 logits、有效 KV、完整重建槽及四个 EOS 都与静态单行参考完全一致。

| 模式 | 最终活跃帧 | 活跃帧字节 | 装入时 COW 复制 B | 两步内从共享帧读 B | 每次访问覆盖的不同物理页数之和 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 私有，16 token/页 | 36 | 34,062,336 | 0 | 0 | 64,512 |
| 共享，4 | 109 | 25,783,296 | 236,544 | 29,331,456 | 249,088 |
| 共享，16 | 29 | 27,439,104 | 946,176 | 26,492,928 | 64,512 |
| 共享，64 | 9 | 34,062,336 | 3,784,704 | 15,138,816 | 17,920 |
| 共享，256 | 4 | 60,555,264 | 7,569,408 | 0 | 7,168 |

固定 16-token 页，物理占用少 7 帧、6,623,232 B（19.44%）。所有方案均读取 64,813,056 B 有效 KV、写入 473,088 B。物理共页使存储容量下降，同时多个 Agent 仍会分别读取相同数据。最后一列按每次 ISA 访问统计页跨度，用于比较翻译粒度。主机地址空间预留、RTL 的 TLB miss、真实 DDR 流量和设备 JCT 各有不同口径。少于一个整页的有效数据按可见长度屏蔽，尚未分配的填充位返回零。

再固定 16-token 粒度，执行逐槽/四行合批与私有/物理共享的 2×2 数值对照。两种页策略下，行合批都使矩阵载荷从 4,767,875,072 降至 1,191,968,768 B。两种调度下，共享都使活跃容量从 34,062,336 降至 27,439,104 B。四组实际 INT8 MAC、有效 KV 读写及八组数值完全相同。对这些计量的交互差值为零。物理读端的缓存和服务次序则另有实测交互。[四组原始回执](../../evidence/v2/paged-attention/factorial.json) · [读端流量](2026-11-29-paged-reader.md)

每条追加命令固定运行代、槽、序号及所引用的物理页。取消后禁止新访问，已经接收的存储以原物理帧和字节偏移退休。定向用例把一笔写推迟到取消之后，检验六个提前或过代操作均被拒绝；该写实际落地后才允许清退、清零并重开为第 2 代。另一个仍持有共享帧的 Worker 保持原 KV 摘要。[可复核数据](../../evidence/v2/paged-attention/summary.json) · [原始回执](../../evidence/v2/paged-attention/raw.zip)

```bash
OPENBLAS_NUM_THREADS=1 python3 -B tools/v2/paged_trial.py --page-tokens 16 --share --isa build/four-isa --output build/pages16-shared
OPENBLAS_NUM_THREADS=1 python3 -B tools/v2/paged_trial.py --page-tokens 16 --no-share --isa build/four-isa --output build/pages16-private
python3 -S -B tools/v2/paged_report.py verify --evidence evidence/v2/paged-attention
```
