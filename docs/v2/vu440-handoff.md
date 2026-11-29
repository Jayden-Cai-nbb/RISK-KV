# VU440 实验站交付

本交付运行双槽 W1。一个 PicoRV32 使用 64 KiB 本地 ROM/RAM，同一台 openTPU 运行两个 Worker 和 Reducer。NPU、KV 恢复与清理共用 native adapter，再经 AXI、异步时钟转换器和 MIG 到 DDR。大端字的仿真镜像在打包时转换为 AXI 主机所用的小端字节。部署 ROM 在 `0x8000` 包含 72 项命令表。实板可在同一位流上选择固件逐段、固件二维或硬件自动恢复。

## 本地包和离线核验

交付包包含 Git 源码 bundle、`payload/firmware.hex`、`ddr-le.bin`、`expected.json`、原始 W1 trace、模型许可证和 SHA-256 清单。大镜像留在交付包。源码仓库保存生成器与黄金证据。若从工作区重建，输入为 `tools/v2/w1_fixture.py` 生成的 `dram_0.bin`。任何一份合格的同哈希镜像均可复用。

已验证的跨站点包固定在 `e325ee9`。从包内 Git bundle 全新克隆后，通过 46 个快速用例，并从还原的 ROM 和原生镜像重新编译 Verilator，在最后一笔写尚未退休时完成受控复位检验。以归档回执核对 1,105,953,977 字节的压缩包和源提交。[交付摘要](../../evidence/v2/vu440-preflight/delivery.json)

```bash
git clone -b codex/v2-agent repository.bundle RISK-Agent
cd RISK-Agent
python3 -B tools/v2/board_kit.py verify --kit ../payload
python3 -B tools/v2/board_station.py preflight --kit ../payload --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/preflight
```

在已配置 Verilator 的工作站，原生仿真所需的数据也都在包内。还原会生成独立固件、118 个程序、冷算/恢复调度和部署用 ROM，约需再准备 1.3 GB 空间。

```bash
python3 -S -B tools/v2/board_kit.py restore --kit ../payload --output build/from-kit
python3 -B tools/v2/board_sim.py build --output build/board-sim
python3 -B tools/v2/board_sim.py run --case reset --build build/board-sim --runtime build/from-kit/runtime --output build/reset-check
```

核验会重算整个 1,297,093,760 字节镜像的两种字序、118 个程序的内容与地址、64 KiB ROM、两个待填消息字及 72/76 项调度。三个主机单元用例覆盖 ROM 表、64 位 PMU 和错误退休。板级 Verilator 入口为 `tools/v2/board_sim.py`，支持 `workflow`、`reset` 和 `cancel`。其 `--runtime` 指向 W1 RTL 运行的 `runtime/` 子目录。固件/恢复端口回归沿用 `tools/v2/w1_ablation.py probe`。

数字顶层的上游、下游端口另由 `tools/v2/board_port_lint.py` 检查。输入是 Vivado 生成的 router、fabric、CDC 综合 Verilog，`--board-ip` 指向已导出参考时钟的 MIG 示例 `sources_1/ip`。该入口将厂商 IP 的真实端口声明与板顶层、板级服务、双通道 native、主机准入和 CDC 连接一起展开。本机 Vivado 2019.1 的诊断覆盖 9 个 IP、484 个端口；对应 IP 内部行为和最终布线由 2022.2 站点流程检查。构建时从冻结 M1 平台按源文件摘要生成私有副本，只在原 native 服务和 VIO 观测边界绑定 V2。[平台绑定](../../tools/v2/board_sources.py)

### 四行与八行 prefill 的同位流候选

最终增量包固定于 `ae5502c`，大小 813,536 B。两次独立打包得到相同的 SHA-256。从稳定包离线克隆、应用增量并重新生成 1,298,645,120 B 联合镜像后，完整 W1 原始数据检查、真实板桥恢复检查和 54 项快速回归全部通过。[增量校验与五组站点计划](../../evidence/v2/vu440-wide/delivery.json)

将稳定包解压为 `base/`，增量包解压为同级的 `wide/`。按增量包的 `START.md` 从稳定源码离线克隆并快进到候选提交。联合镜像沿用原有模型及 118 个程序，在末端增加 30 个八行程序。64 KiB ROM 在 `0x8000` 和 `0x9000` 分别包含 72 项与 42 项部署表。ARM 前写邮箱字 1 的 bit 4 选择八行，固件启动时读取该选项。每次配对都使用同一份 ROM、DDR 镜像和候选位流。

```bash
python3 -S -B tools/v2/board_wide_kit.py apply --base ../base/payload --delta ../wide/overlay --output build/joint
python3 -S -B tools/v2/board_matrix.py plan --study prefill --kit build/joint --platform configs/v2/vu440-station.json --output build/prefill-plan
python3 -S -B tools/v2/board_station.py build --check-cdc --kit build/joint --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/vu440-wide
```

站点完成下文的物理审核及候选位流 DDR 资格后，使用其绑定文件执行 `board_matrix.py run --study prefill`。五组依次为四行数值、八行数值、八行取消、四行性能、八行性能。每组独立装载初始镜像。两组性能均使用硬件自动恢复，分别执行 72 和 42 项。配对程序核对相同的逻辑 token 位置、输出、生命周期事件、49/14-token 命中和冷启动身份。普通、取消组各有 9 和 11 个数值检查点。位流和运行均使用联合包，并在对应的输出目录保留报告。

```bash
python3 -B tools/v2/board_matrix.py run --study prefill --platform "$STATION" --kit build/joint \
  --qualification "$DDR_QUAL/summary.json" --output results/prefill-4-8
```

实验板桥在每个成功的 AXI B 响应后读回同一 64 B，匹配后才退休。驱动在 ARM 前和完成后采样独立桥计数，核对全部 native 写均获验证。`bridge.verification_read_bytes` 记录读回开销，设备主口读 beat 字节可由 native 读量加上这部分开销推得。该数覆盖设备主口，JTAG 主机装载、检查点读取和 DDR 芯片内部活动分别核算。[桥的写退休逻辑](../../platform/m1/rkv_m1_native_axi.sv) · [跨时钟实测](../../evidence/v2/vu440-preflight/cdc.json)

另将联合 ROM、真实 NPU、原生退休逻辑和板级 AXI 桥接到功能存储器。在首个真实计算写落入存储器后请求受控复位，先扣留 B 响应 127 拍，再扣留该写的验证读 R 响应 127 拍。完整清理共写 473,088 个 beat；最后一笔已落地时，再扣留其验证 R 响应 127 拍。三个窗口内均禁止 CQ、主机访问和代际重用。最终核对全部 30,277,632 B 清零，运行代与槽代均在释放应答后升至 2。实测 AXI 共读 7,974,696、写 591,360 个 beat，读量等于 7,383,336 笔原生读加 591,360 笔写验证。[真实桥事务、固件及回归原件](../../evidence/v2/vu440-wide/bridge.json)

离线复核同一份板级服务可运行下列命令。两条计划都从空槽处理前八个真实 token，比较两槽完整的 28 层 KV、设备事件和每笔写退休。恢复工具生成 `runtime/` 中的联合原生镜像、几何和 ROM。[联合镜像检查](../../tools/v2/board_wide_kit.py) · [板级配对验收](../../tools/v2/board_wide_report.py)

上述八个 token 从首次 OPEN 到最后一个计算 CQ 实测为四行 9,438,690 拍、八行 8,551,094 拍。native 读量分别为 945,525,760 B 和 497,404,160 B，两组均写出 15,138,816 B，全部 236,544 笔写均已退休，两槽逐字节摘要相同。准入控制器在同一 VU440、20 ns 独立约束下分别使用 460/470 LUT、434/434 FF，各用 0 BRAM、0 DSP。寄存器间 setup 余量为 +14.516/+13.995 ns，hold 均为 +0.059 ns。零 I/O 延迟下的全局 hold 均为 −0.165 ns；板级时序按站点的完整约束审查。[配对事件与布线报告](../../evidence/v2/vu440-wide/summary.json)

```bash
python3 -S -B tools/v2/board_kit.py restore --kit build/joint --output build/wide-native
python3 -B tools/v2/board_sim.py build --max-prefill-rows 8 --output build/wide-rtl
for w in 4 8; do
  python3 -B tools/v2/board_sim.py run --case prefix --tile-rows "$w" --kit build/joint \
    --runtime build/wide-native/runtime --build build/wide-rtl --output "build/board-eight-$w"
done
python3 -B tools/v2/board_sim.py build --max-prefill-rows 8 --axi-bridge --output build/bridge-rtl
python3 -B tools/v2/board_sim.py run --case axi-reset --kit build/joint --runtime build/wide-native/runtime \
  --build build/bridge-rtl --output build/bridge-recovery
```

## 站点构建

在 Linux 实验站使用 Python 3.11 及以上和 Vivado 2022.2。固定基础设施为 Prodigy VU440、J11、64 位 DDR4 SODIMM、512 位 MIG AXI、2 GiB 逻辑窗口、48 MHz 输入和 50/100 MHz 核心/倍频时钟。原工程以 `xcvu440-flga2892-1-c` 实现，48 MHz MIG PFD、物理速度等级及模组次级时序沿用该实验平台的限定条件。站点绑定记录应填写实际器件、DIMM、参考时钟、JTAG 序列号及频率。[冻结平台实测记录](../../evidence/board-20261108/physical-review.md)

```bash
python3 -B tools/v2/board_station.py build --check-cdc --kit ../payload \
  --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/vu440-w1
```

该命令从版本化输入生成 MIG 示例、两套 SmartConnect 和 AXI CDC，复制工程、加入 V2 文件表、实例化 VIO/JTAG，综合并布线，再导出物理审查报告及同一 DCP 的 `release/rkv-v2-w1.bit` 和 `release/rkv-v2-w1.ltx`。各阶段保留命令、日志、返回值与源文件哈希。站点产出的 `release/station.json` 已绑定构建 ID、ROM、bit/ltx 哈希。补齐真实路径、器件序列号、可用物理 DDR 容量和锁文件。参照 `release/physical-review-template.json` 核实 setup/hold、外部路径、时钟相位、CDC、复位、DRC、异常约束和资源报告，并将签认记录放在 `physical_review` 指向的位置。站点通过核验后的位流及配对探针才具备实物验收条件。

`--check-cdc` 在合成前使用该站点生成的真实 Xilinx AXI Clock Converter 做三个异步相位的 native 读写、失锁、延迟响应与停钟复位测试。本机 Vivado 2019.1 的三个 Xsim 种子分别通过 6,329、6,334、6,288 次检查，每次有 172 笔 AXI 写和 337 笔读。厂商行为 FIFO 对跨域同步延迟作了简化，真实器件约束和时序使用站点报告。[CDC 功能回执](../../evidence/v2/vu440-preflight/cdc.json)

## 同位流验收

填写绑定文件的 `target_serial`、`jtag_hz` 和 `program_jtag_hz`。资格、后续冷启动与运行阶段使用完全匹配的设备序列号。首次 DDR 资格检查包含十次冷配置、完整 2 GiB 和 30 分钟压力。在已确认属于本次实验的空白器件上使用以下入口。

```bash
python3 -B tools/m1/board_qualify.py --entry unconfigured --platform "$STATION" --output "$DDR_QUAL"
```

脚本在初次选择目标和切换到编程频率之后两次读取 DONE，并检查现有 VIO。只有明确的低电平和空调试链才接受该入口。替换受管理的 M1/V2 实验镜像时，`--entry replace-managed` 核对原日志、设备、配对探针和实时板身份，记录配置级复位对原内容的失效。接续原已完成的 DDR 诊断链则使用 `--entry diagnostic`。后一种入口检验前序诊断已空闲。各情况均使用本次实际站点文件。[AMD UG908 的 DONE 检查](https://docs.amd.com/r/2022.2-English/ug908-vivado-programming-debugging/Programming-the-Hardware-Device) · [AMD UG912 的硬件设备属性](https://docs.amd.com/r/2022.2-English/ug912-vivado-properties/HW_DEVICE)

```bash
python3 -B tools/m1/board_qualify.py --entry replace-managed --platform "$STATION" --previous-state "$OLD_STATE" \
  --previous-state-sha256 "$OLD_SHA" --previous-ltx "$OLD_LTX" --output "$DDR_QUAL"
```

获得本次 DDR 资格回执后，可用一个入口完成四项实物测量。先查看 `plan`，再在实验站上执行 `run`。数值检查、在途取消、固件逐段计时、自动恢复计时分别占用一个独立冷实例；同一物理设备锁、位流及载荷贯穿全部运行。

```bash
python3 -B tools/v2/board_matrix.py plan --platform "$STATION" --kit ../payload --output build/matrix-plan
python3 -B tools/v2/board_matrix.py run --platform "$STATION" --kit ../payload \
  --qualification "$DDR_QUAL/summary.json" --output results/w1-matrix
```

矩阵输出目录含 `paired.json`、各组独立 `result/summary.json`、日志与冷实例身份。需要单独复测时也可调用以下入口。

```bash
python3 -B tools/m1/board_cold_start.py --platform "$NEXT_STATION" --qualification "$DDR_QUAL/summary.json" \
  --previous-state "$OLD_STATE" --previous-state-sha256 "$OLD_SHA" --previous-ltx "$OLD_LTX" \
  --reason "independent W1 measurement" --output "$COLD_RUN"
python3 -B tools/v2/board_accept.py run --platform "$NEXT_STATION" --kit ../payload \
  --case numeric --policy auto --output results/numeric
```

对 `cancel/auto`、`perf/flat` 和 `perf/auto` 分别执行独立冷启动和 `board_accept.py run`，然后比较两个性能目录。

```bash
python3 -B tools/v2/board_accept.py compare --baseline results/perf-flat --candidate results/perf-auto
```

每次先整镜像写入并逐字节读回，再依次配置六个地址边界、工具释放周期、策略与运行代，最后放开 CPU。数值用例在已退休的 CQ 上停住固件，检查六组 151,936 项 FP32 logits、两个完整物理槽、K/KS/转置 V/VS 的有效区、两次前缀恢复和清理。Worker 都实际写入 `24`，三次 EOS 均为 `151645`，Reducer 给出 `9`。性能用例连续运行，以第一条设备命令接受到最后一条可用 CQ 计 JCT，另存含工具时间、消费结束与固件 FINISH 时间、64 B native 读写 beat 及退休写数。两种模式均记录位流和镜像身份。

站点的同一数值读回函数已经对两次真实 RTL 的 DDR 快照逐字节重放。正常组 9 个、取消组 11 个检查点全部通过，共读取 1,218,398,208 B 的 KV 与 logits。回放使用各自原始固件的设备记录，实物性能仍取自站点的独立连续运行。[读回回执](../../evidence/v2/vu440-preflight/readback.json)

驱动在 ARM 之前采集两次原子 VIO 快照，用持续运行的 64 位核心周期计数器和主机单调时钟估计实测 core Hz。每次快照都保留主机请求起止时刻，由此计算频率上下界和设备 JCT 秒数范围。默认两次快照间隔 2 秒，可用 `--clock-window` 延长观测窗。配置中的计划频率和实际测量分别记录。

取消用例预装第 31 项 RESTORE 的运行代、tag、槽与 generation。native 写命令接受数超过退休数后，监督器才申请取消。驱动核对取消时的写债务、取消目标、脏槽、清理结果、重开代际和最后六个 token。按相同数据核对 76 项命令。普通 CPU 复位时监督器接管已接受的命令，等待清退并清理所有占用槽，下一次启动使用新的运行代和物理 tag/generation 基址。FPGA 配置级冷复位由站点原有整链流程管理。

### 已完成的板级服务 RTL 回归

| 完整 W1 场景 | 命令 | 设备 JCT，core 周期 | native 读 B | native 写 beat 字节 | 退休写 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 正常连续执行 | 72 | 332,415,723 | 32,625,827,328 | 518,309,376 | 8,098,584 |
| 在途恢复取消、清理并重试 | 76 | 338,359,041 | 32,625,833,600 | 548,593,280 | 8,571,770 |

两次均执行部署的 PicoRV32 固件和完整 NPU，三个角色各观察到 `24, 151645`，最终答案为 `9`。取消组启用了匹配检查点放行，两个场景各有独立的构建回执。另从交付包干净克隆、还原原始镜像并重新编译，验证受控复位后运行代和槽代均为 2。物理 MIG 的周期、实测频率和实板 JCT 由站点矩阵记录。[完整原生边界测量](../../evidence/v2/vu440-preflight/service.json) · [原始设备事件](../../evidence/v2/vu440-preflight/service-raw.zip)

## 板端接口

物理主机沿用 64 位控制窗口，邮箱基址为 `0x80010000`，相邻字相隔 8 B，仅低 32 位有效。V2 身份为 `0x52563231`。镜像只可在最初 LOAD 阶段写入。检查点读权限在匹配放行时撤下，已经接受的主机请求完成 R/B 消费后 CPU 才可确认该 CQ。

| 邮箱字 | 读写内容 |
| --- | --- |
| 0–3 | V2 身份、恢复方式及检查/定时工具标志、运行代及 ARM、工具事件 |
| 4–9 | 取消 tag、generation、槽、运行代、武装、检查点 tag/匹配放行 |
| 10–17 | 两个工具的释放周期、程序基址/上界、logits、反馈、首 KV 地址、层跨度 |
| 18–23 | 状态、首错、物理 tag、generation、CQ 元数据、token 数量 |
| 24–29 | 六个固件观察到的整数 token |
| 30–43 | 四组 64 位 PMU、实际 native 读命令、写命令、退休写，均低字在前 |
| 44–52 | 两槽代际与已提交长度、上次取消写债、取消次数、固件 FINISH 值、CQ token 原字、末 tag |

本章的板级数据入口与独立模块 OOC、native 边界 RTL 仿真分别出具回执。站点记录的实测时钟与计数用于换算实物 JCT。[板级服务 RTL](../../platform/v2/rkv_v2_board_service.sv) · [数值与性能验收](../../tools/v2/board_accept.py)
物理四列与八列研究另有源码补充包，可复用宽 prefill 联合镜像。补充包内的 `START.md` 提供两种物理实现的构建、站点验收及结果对照命令。[固定版本、完整包摘要及验收回执](../../evidence/v2/mxu-columns/delivery.json)
