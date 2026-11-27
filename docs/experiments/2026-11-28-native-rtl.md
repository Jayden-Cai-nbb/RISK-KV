# N0 双上下文 RTL 与有效 KV 搬移

五份冻结的 Qwen3-0.6B 程序已在真实 openTPU 计算 RTL 中接续执行。两个上下文分别生成 `4,` 与 ` Paris.`。W1 的两种已观测前缀长度另用于复制实验。真实 PicoRV32 供给描述符时，相对软件逐段提交，二维展开分别节约了 19.43% 和 22.51% 的复制窗口周期。[汇总](../../evidence/v2/native-rtl/summary.json) · [原始事件与布线报告](../../evidence/v2/native-rtl/raw.zip)

## N0 数值与退休

初始 2 GiB DDR 镜像的 SHA-256 为 `d163e1a0a1736247bfdf6eb62c2d6c3e1d541ede320b9e3f7170189f37690216`。准备器按实际 image 分配器确定代码起点，验证该区域的初始字节，再将机器码写入独立仿真副本的只读区间 `[0x4b440880, 0x4b459a00)`。RTL 启动时 IMEM 为零。每次真实装载后的所有指令字及 R8–R15 都在第一拍执行时核对。

| tag | 槽 / 操作 | 起始位置 | 指令数 | 10% 背压下接收至启动 | 启动至 CQ | 输出 token |
| ---: | --- | ---: | ---: | ---: | ---: | --- |
| 1 | 0 / prefill | 0 | 956 | 299 | 6,103,625 | 19 |
| 2 | 1 / prefill | 0 | 912 | 288 | 4,718,335 | 此块继续 prefill |
| 3 | 0 / decode | 4 | 464 | 160 | 5,605,707 | 11 |
| 4 | 1 / prefill | 4 | 437 | 154 | 5,546,889 | 12095 |
| 5 | 1 / decode | 5 | 437 | 155 | 5,545,503 | 13 |

每条 CQ 发布前，两通道读命令与返回、写命令、写数据与退休计数都与独立存储模型守恒。每条命令随后读回两个完整的 15,138,816 B KV 槽；有输出的四步各读回 151,936 个 FP32 logits 并计算 argmax。下一条命令由主机校验通过后释放。两个 decode 输入分别匹配各自槽先前实际输出的 19、12095。夹具还检查每个 native 写命令的目的地址，覆盖不可变模型区、程序区与旁路槽保护。

同一仿真可执行文件与同一初态，在 seed 7440、最小读延迟 8、写退休通知延迟参数 12 下，只改变存储模型的注入背压概率。0% 和 10% 的五次启动至 CQ 分别合计 **24,868,400 / 27,520,059** 个 core 周期，增加 10.66%；接收至启动分别合计 948 / 1,056 周期。两次均读 2,949,429,120 个 native 字节、写 23,246,848 个有效 strobe 字节。计时边界排除主机读回和仿真墙钟。这是本固定程序序列的 L2 测量。[逐条周期与数值摘要](../../evidence/v2/native-rtl/n0-cycles.csv) · [ISA 黄金程序](../../evidence/v2/first-round/n0-golden.zip)

## KV 复制的成对消融

长度来自上轮 W1 的两个命中，源尾均有 109 个已计算 token。数值载荷取冻结的 M1 全 28 层原生 KV 前缀。每个案例从同一 32 MiB 初态启动，目标填充 `0xa5`，周边有保护字节。整尾方案按原始快照覆盖目的私有槽中的整块转置 V 和 109 行 K/KS/VS；两种有效区间方案仅更新已匹配部分。独立数组参考校验每种策略的完整内存 SHA-256，两条有效区间路径的终态完全相同。

复制器复用 M1 的 128 B 清理端口与双 64 B native 通道。三种方案均限一笔逻辑存储事务在途，写响应在存储退休后返回。软件逐段和二维展开具有相同的字节保护要求。固件、有效区间、内存条件及输出校验相同，只有描述符组织方式不同。

| 描述符来源 | 命中 | 整尾恢复 | 软件逐段 | 二维展开 | 逐段到二维的节约 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 理想就绪 | 49 | 3,856,456 | 2,494,545 | 2,438,081 | 2.26% |
| 理想就绪 | 14 | 3,856,456 | 2,111,984 | 2,055,295 | 2.69% |
| PicoRV32 | 49 | 3,881,758 | 3,059,405 | 2,464,454 | **19.43%** |
| PicoRV32 | 14 | 3,881,758 | 2,686,250 | 2,081,851 | **22.51%** |

表中周期取三个种子 7440、7441、7442 的中位数，百分比取每个种子成对降幅的中位数。窗口从首个描述符接受到末个 CQ 消费。一次命中的有效区间从 29,344 个平面描述符降为 896 个二维及连续描述符。实际退休的 RV32I 指令从 327,255 条降到 12,087 条。固件先准备下一偏移，再读取并核对上一 CQ；每个被接受的描述符均与独立期望序列相符。这解释了理想输入低估的控制成本。[全部样本、读改写与停顿计数](../../evidence/v2/native-rtl/copy-cycles.csv)

![理想供给和 PicoRV32 供给下的配对复制周期](../../evidence/v2/native-rtl/copy-cycles.png)

逐段与二维在 49-token 案例中均读取 8,859,648 个 native 字节，写入 2,983,680 个 strobe 字节；14-token 案例分别为 7,798,784 和 885,248。末尾不足 32 位时，保留相邻字节需要先读目的块，两种长度均产生 **28,672 笔额外的 128 B 目的读**。忽略这些读会高估收益。1、2、3、4、63、64、65、127、128、129、255、256 的边界夹具覆盖了字节尾与跨块行。其他命中长度的性能分布、多个在途与 NPU 并发需要另测。

## 资源与时序

Vivado 2019.1 针对 `xcvu440-flga2892-1-c`，同一 20 ns 时钟、零外部 I/O 延迟、独立模块布局布线。平面版在 elaboration 时关闭二维支持，另经四个真实案例核对。下表只计各自控制器。

| 模块 | LUT | 寄存器 | 寄存器间 setup / hold 裕量（ns） | 整体最小 hold（ns） |
| --- | ---: | ---: | ---: | ---: |
| N0 dispatch | 227 | 398 | +16.593 / +0.059 | −0.165 |
| 平面复制 | 486 | 1,184 | +15.009 / +0.076 | −0.165 |
| 二维复制 | 576 | 1,224 | +13.975 / +0.056 | −0.165 |

二维展开增量为 90 LUT、40 个寄存器，三个模块均使用 0 BRAM、0 DSP。三份报告均为所有内部可布线网络完成、路由错误 0。整体 hold 负裕量位于输入 `cmd_tag` 到结果 tag 寄存器；工具提示 OOC 端口缺少 `HD.PARTPIN_LOCS`，这些路径的外部数据延迟显示为零。保留原约束和负结果，完整顶层需以真实驱动寄存器和布线重新做 STA。M1 板用 Vivado 2022.2，V2 板上验证仍开放。

## 异常与下一关

短回归覆盖描述符越界、同尺寸换程序、命中时更换参数、CQ 背压、完成前的两拍排空、计算错误及传输隔离。复制夹具覆盖读错、写响应未到、迟到响应和相邻字节保护。将缓存键故意改为仅比较条数、将字节保护错移一位，两个独立负例分别触发预期断言。

N0 本轮执行固定 token 工作量；五次 dispatch 经独立计算后分别消费。复制实验使用真实长度和数据，NPU 在复制时停止。当前数据支持在下一版保留可旁路二维展开。下一关是把已提交长度、复制退休与上下文发布接到同一个运行时，再在相同 W1 输入上测设备端 JCT、取消后复用资格和完整数值。

## 复现

所有输出目录按次新建。标准库与 Python 3.11+ 可运行库内快速检查；准备器另用 NumPy、仓库内 openTPU 及模型配置文件。若需重建初始 DDR 文件，使用[首轮数值环境](2026-11-28.md)。Verilator 5.032、G++、Make 的 Linux 环境运行仿真，xPack 14.2.0-3 编译 RV32I；本文所用版本和哈希随原始归档保存。

```bash
make v2-check
make v2-rtl-quick V2_RTL_OUT=build/rtl-check
python3 tools/v2/rtl_mutations.py --output build/mutations
python3 tools/v2/n0.py --model "$MODEL" --golden evidence/v2/first-round/n0-golden.zip --export-image --output build/isa-input
python3 tools/v2/n0_rtl.py prepare --image build/isa-input/initial-ddr.bin --output build/n0-input
python3 tools/v2/n0_rtl.py build --jobs 6 --threads 1 --output build/n0-sim
for stall in 0 10; do
  python3 tools/v2/n0_rtl.py run --build build/n0-sim --fixture build/n0-input --stall "$stall" --output "build/n0-s$stall"
done
```

```bash
python3 tools/v2/kv_copy_rtl.py prepare --output build/copy-input
python3 tools/v2/kv_copy_rtl.py firmware --toolchain "$RV32_TOOLCHAIN" --output build/copy-fw
python3 tools/v2/kv_copy_rtl.py build --rv32 --output build/copy-sim
python3 tools/v2/kv_copy_rtl.py build --flat-only --output build/flat-sim
python3 tools/v2/kv_copy_rtl.py run --build build/flat-sim --fixture build/copy-input --output build/flat-check
for seed in 7440 7441 7442; do
  python3 tools/v2/kv_copy_rtl.py run --build build/copy-sim --fixture build/copy-input --seed "$seed" --output "build/ideal-$seed"
  python3 tools/v2/kv_copy_rtl.py run --build build/copy-sim --fixture build/copy-input --firmware build/copy-fw --seed "$seed" --output "build/cpu-$seed"
done
for variant in dispatch flat strided; do
  python3 tools/v2/controller_ooc.py "$variant" --vivado "$VIVADO" --output "build/ooc-$variant"
done
```

以下入口核对原始 KV、logits、完整内存 dump、逐例 PMU、程序身份及 OOC 报告，再重建归档、CSV 和统计。绘图选项使用 Matplotlib。

```bash
python3 tools/v2/rtl_report.py --n0-build build/n0-sim --n0-fixture build/n0-input --n0 build/n0-s0 build/n0-s10 \
  --copy-build build/copy-sim --copy-fixture build/copy-input --firmware build/copy-fw \
  --copy build/ideal-{7440,7441,7442} build/cpu-{7440,7441,7442} --flat-build build/flat-sim --flat-check build/flat-check \
  --ooc build/ooc-{dispatch,flat,strided} --protocol build/rtl-check/dispatch --faults build/rtl-check/copy \
  --mutations build/mutations --plot --output build/native-evidence
```
