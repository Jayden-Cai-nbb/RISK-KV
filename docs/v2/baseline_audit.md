# M1 源码与迁移审计

审计起点为 `v0.2.0-board-evidence`，提交 `48bc778423cf7e66eb7ee96fbcfcff228338f036`。在独立的 Git 标签导出目录上，发布检查通过 1,253 个文件和 425 项证据。Windows 初次检出的 CRLF 改写了摘要覆盖的 JSON 和报告；独立导出通过，恢复 Git 原字节后工作树的布局、主机寄存器和证据检查均通过。新增的根检出规则保留了三个原本就是 CRLF 的文件。校验器仍逐字节计算 SHA-256。

## 实际调用链

| 边界 | 可从源码核对的行为 | V2 处理 |
| --- | --- | --- |
| 模型、编译与算术 | `vendor/openTPU/opentpu/llm/qwen3.py` 的 `Spec.from_hf → Image.build → compile_rows/compile_decode → IsaBackend.run`。权重及 KV 原生 INT8，尺度另存，FP32 logits 有 151,936 项。Qwen3 有 28 层、16 个 Q 头、8 个 KV 头，每头 128 维。 | 直接复用 ISA、算术和连续布局。另用同一检查点的 HF BF16 运行真实业务。 |
| M1 程序与输入 | `tools/rebuild_input.py` 将 256 个 token ID 以小端 FP32 放入冷镜像。BUILD 程序读取这张表，位置参与 RoPE、mask 及 KV 偏移计算。`ColdContextImage.compile_operation` 的 build 固定四行；decode 固定共享 256-token 前缀、两条私尾，两个 token ID 通过参数传入。 | 保留两份冻结二进制作黄金输入。N0 使用 `Engine.prefill_chunks(seq=…)`、真实 token 和位置编译程序，末块可以短于四行。 |
| 设备控制 | `firmware/m1/service.c` 在 64 KiB RAM 的邮箱轮询 DOORBELL，冻结身份后向 `0x40000000` MMIO 送命令，等待 CQ，最后写 RESPONSE。主机另发带身份的 ACK。`rtl/m1/rkv_m1_control.sv` 单独拥有会话、代际、对象、进度及完成状态。 | 保留 PicoRV32、邮箱和 ACK 合同。V2 软件编排在主机运行，设备侧 B3 调度尚待实现。 |
| 程序装载与结果 | `rkv_m1_executor.sv` 按一个 build/decode 位缓存程序身份，在两个固定地址间选取；接收时冻结八参数。BUILD 期望两个固定结果字，DECODE 验证两个设备贪心结果。`rkv_m1_compute.sv` 将参数、地址和装载长度交给 openTPU。 | N0 先在安全命令边界切换。RTL 需要按真实程序身份装载、验证输出范围，并接入可变行数的完成合同；只改 KV 基址不足以支持这些操作。 |
| 存储与回收 | `rkv_m1_native_retirement.sv` 分别统计读接收/返回、写命令/数据/退休。`platform/m1` 的桥接、CDC 和监督器保留存储事务责任；`rkv_m1_cleaner.sv` 单笔在途，写零后恢复来自只读模板的工作区。 | 继续使用已验证的桥和监督路径。普通 CPU 复位保留责任；页级回收需要补充逐页 pin、退休与失联隔离合同。 |
| 数值参考与旧资产 | `tools/m1/reference.py` 冷建独立连续布局；`reference_kv.py` 从明确的前缀夹具核对两个整对象。`tb/m1` 和 `evidence/` 有不同验证层级。 | 两种软件参考本轮都重跑。M1 老的固定到达/成对作业模型留作历史对照，V2 工作流使用真实操作 DAG。 |

M1 程序位于 `0x60000000`、`0x60010000`，分别为 1,026 和 1,004 条 32 字节指令。固定 KV 基址为 `0x49818000`。BUILD 把前缀进度映射为七个有效运行参数；DECODE 用双 token、位置和同一基址组成八参数。位置相关地址可计算，程序中的层布局、序列槽、V 转置 tile、mask 范围和结果口径仍属编译或控制合同。V2 连续槽通过 `Engine` 生成另一套层内位置，不能直接装入 M1 冷镜像。来源见[程序构造](../../tools/npu_context_programs.py)、[控制器](../../rtl/m1/rkv_m1_control.sv)和[执行器](../../rtl/m1/rkv_m1_executor.sv)。

N0 保留单 slice、D=128、MCOLS=4 和 32,768 个 32 位 IMEM 字。实际运行的五次 dispatch 分别用了 956、912、464、437 和 437 条指令，五个程序 SHA-256 均不同。第三次 dispatch 还用 R8–R15 传递运行参数。测试把已编译程序导出为小端二进制、从文件解码，再交给 ISA 执行；每个 dispatch 均记录输入 token、位置、槽号、寄存器和结果摘要。相同指令条数不足以标识相同程序；RTL 装载缓存需按不可变程序身份或受控代际命中。[黄金程序与运行参数](../../evidence/v2/first-round/n0-golden.zip)

## DDR 预算

脚本将半开区间按起始地址排序，检查所有权、控制窗口、程序二进制、嵌套工作区和重叠，并标出镜像填充及未分配区域。2 GiB 逻辑空间的整段均有记录。历史最终位流的全范围数据检查另有独立证据。[内存区间原件](../../evidence/v2/first-round/memory_map.json)

| 字节预算 | 数量 |
| --- | ---: |
| 现有预留 pool | 268,435,456 |
| 共享前缀与两条私尾 | 45,416,448 |
| 预留 pool 内的剩余空间 | 223,019,008 |
| 每 token 的 28 层 K、V 及尺度 | 59,136 |
| 四个独立 512-token 槽的 KV payload | 121,110,528 |
| RELEASE 写入 / 另读冷模板 | 35,568,000 / 5,290,368 |

若重规划整个 pool，数据容量上限为八个 512-token 连续槽；实物 M1 当前只管理一个固定对象。页表、队列、共享缓冲、对齐和隔离余量需要单独预算。主机控制窗口始于 `0x80000000`，位于 DDR 之上。冷镜像内两个不可变区域合并保护权重、归一化参数及查表常数，细分时应由 image 分配器提供符号表。

## 身份与实物边界

Qwen 修订为 `c1899de289a04d12100db370d81485cdf75e47ca`。本地复用的七个模型文件已逐项核对大小和摘要；1,610,710,400 B 冷镜像的 SHA-256 为 `76c576605977d50f70e9e4661b8378946d659cc8f83fa5b24da77e43e05ef14d`。openTPU 与 PicoRV32 的上游提交及许可由第三方表记录。[模型清单](../../models/Qwen3-0.6B-hf/risc-kv-model-manifest.json) · [第三方来源](../../THIRD_PARTY.md)

板上历史位流 `a3cb4006…`、探针 `8e6b3528…`、DCP `dff72fac…` 和固件 `cb65c9e9…` 各有独立身份。M1 的 50/100 MHz 计算域和 192 MHz DDR 用户域属于实验配置。第十次受控复位、两组各 30 批对照、永久失联及最终验收仍开放。实物连接和 Vivado 2022.2 绑定由原实验站管理。本轮新增证据来自主机、ISA 及本地 Verilator，所有板上计数取自冻结档案。[最终实物报告](../board-validation.md) · [物理审查](../../evidence/board-20261108/physical-review.json)
