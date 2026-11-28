# W1 驻留前缀恢复的固件与硬件对照

本轮比较相同 49、14-token 命中下的三种描述符来源。三组从同一冷镜像以相同的 72 条高层命令执行两个 Worker 和一个 Reducer，均完成 250 个 prefill token 和三个 decode 输入。每个源槽由本次 W1 写入。固件从只读配置寄存器读取恢复方式，三个配置使用同一 RV32I 可执行文件、命令表和 Verilator 可执行文件。

| 运行名 | 计算层、头及字段地址 | 展开部分转置 V 的行 |
| --- | --- | --- |
| `flat` | PicoRV32 | PicoRV32，每行一次提交写 |
| `strided` | PicoRV32 | 复制引擎，每头的部分 tile 一条二维描述符 |
| `auto` | RTL 维护器 | 同一复制引擎 |

固件在 64 KiB 本地 RAM 取指和访问栈，提交口只需一条当前形状和一个带背压的偏移寄存器。连续行复用形状，可以在上一段传输时算出下一偏移。xPack GCC 14.2.0 的 `-O2` 产物为 2,056 B。反汇编中平面 VT 内循环仅有 `sw`、`addi 256`、`bne` 三条指令。所有配置共享地址保护、单在途复制、末字读改写、缓存失效与退休屏障。每次 RESTORE 只发布一次匹配的高层 CQ。[端口合同](../contracts/w1-runtime.md)

## 测量与核对

- 设备 JCT 取首条命令接收到 Reducer EOS 完成首次可见，另保存含两条外部工具释放等待的窗口。工具延迟、两处实际 Worker 消息及数值参考沿用上轮冻结的 W1。[负载、模型与参考](2026-11-28-w1-runtime.md)
- START 到 FINISH 及每条命令从接收到 CQ 各有一组被动计数。记录 PicoRV32 原生 `count_instr`、设备 MMIO 握手次数、等高层状态的周期、等描述符提交的周期及其他设备端口等待。CPU 非等待周期为窗口长度减去全部设备 MMIO 背压，包括指令执行、本地 RAM 访问、取指和工具轮询。CQ 后的固件收尾和身份匹配消费计入整工作流指令数，并另存恢复命令接收到 ACK 的周期。固件工作与已发出的复制可以重叠，端到端差值直接读取设备 PMU。
- DDR 读量以实际退休的 64 B 读 beat 计。写量同时保留退休的 64 B beat 总长和写数据握手时字节使能的位数。独立布局程序依次构造每笔 128 B 源读、必要的目的读改写、目的写和字节掩码，再核对计数与 RTL 请求序列的 64 位滚动指纹。恢复和 scrub 后复核两个完整槽，六个输出位置逐一核对全部 logits 和有效 KV。
- 使用存储种子 7440、7441、7442，注入 10% 背压，最小读延迟 8 拍，写退休通知延迟参数 12。每个种子内对照相同的首个 Worker 时间线。首个恢复之后，程序到达存储模型的时刻可以分开，所有剩余计算、清理与交接的实际周期均进入同组 JCT 差值。

## 复现

冻结夹具的生成方法、工具链版本与模型清单见上轮实验。以下命令在仓库根目录运行。完整 RTL 每个进程使用约 2 GiB 模拟 DDR，可按可用内存设置 `--jobs`。部分失败重跑时，已通过且身份匹配的案例可以复用，失败现场保留在原目录。

```bash
python3 -B tools/v2/w1_fixture.py --model "$MODEL" --output build/w1-input
python3 -B tools/v2/w1_rtl.py firmware --toolchain "$RV32_TOOLCHAIN" --output build/w1-fw
python3 -B tools/v2/w1_rtl.py build --jobs 8 --threads 1 --output build/w1-sim
python3 -B tools/v2/w1_ablation.py probe --fixture build/w1-input --firmware build/w1-fw --output build/w1-port
python3 -B tools/v2/w1_formal.py --maintenance --sv2v "$SV2V" --yosys "$YOSYS" --output build/w1-fence
python3 -B tools/v2/w1_ablation.py run --build build/w1-sim --fixture build/w1-input --firmware build/w1-fw \
  --seeds 7440 7441 7442 --stall 10 --jobs 3 --output build/w1-matrix
python3 -B tools/v2/w1_ablation.py collect --build build/w1-sim --fixture build/w1-input --firmware build/w1-fw \
  --tokenizer "$MODEL/tokenizer.json" --probe build/w1-port --formal build/w1-fence \
  --matrix build/w1-matrix --plot --output build/w1-collected
python3 -B tools/v2/w1_ablation.py verify --evidence build/w1-collected
```

16 个端口用例运行同一 CPU 和固件，只在局部测试中替代 NPU 完成与存储响应。它们覆盖 1、14、49、256、257、512 个有效 token，错误偏移和长度在接触内存前返回失败。取消测试将已接受的写响应扣住 64 拍，验证等待、清理、重新申领和成功重试。完整 W1 的性能数据单独从执行 28 层原生模型的连续运行采集。

对实际维护器及复制器所做的时间归纳也已通过。独立观察器在接受服务请求时记录一笔在途责任，直到响应握手才清除。三种模式下，有在途责任时都不能开始下一操作、发出失效请求或发布完成。成功维护完成必须经过本次操作的失效应答。该证明允许任意背压与返回延迟，底层 native 写退休由复用的 M1 仲裁及退休模块保证。
