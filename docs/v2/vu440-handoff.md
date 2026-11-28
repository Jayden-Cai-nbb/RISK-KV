# VU440 实验站交付

本交付运行双槽 W1。一个 PicoRV32 使用 64 KiB 本地 ROM/RAM，同一台 openTPU 运行两个 Worker 和 Reducer。NPU、KV 恢复与清理共用 native adapter，再经 AXI、异步时钟转换器和 MIG 到 DDR。大端字的仿真镜像在打包时转换为 AXI 主机所用的小端字节。部署 ROM 在 `0x8000` 包含 72 项命令表。实板可在同一位流上选择固件逐段、固件二维或硬件自动恢复。

## 本地包和离线核验

交付包包含 Git 源码 bundle、`payload/firmware.hex`、`ddr-le.bin`、`expected.json`、原始 W1 trace、模型许可证和 SHA-256 清单。大镜像留在交付包。源码仓库保存生成器与黄金证据。若从工作区重建，输入为 `tools/v2/w1_fixture.py` 生成的 `dram_0.bin`。任何一份合格的同哈希镜像均可复用。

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

## 站点构建

在 Linux 实验站使用 Python 3.11 及以上和 Vivado 2022.2。固定基础设施为 Prodigy VU440、J11、64 位 DDR4 SODIMM、512 位 MIG AXI、2 GiB 逻辑窗口、48 MHz 输入和 50/100 MHz 核心/倍频时钟。原工程以 `xcvu440-flga2892-1-c` 实现，48 MHz MIG PFD、物理速度等级及模组次级时序沿用该实验平台的限定条件。站点绑定记录应填写实际器件、DIMM、参考时钟、JTAG 序列号及频率。[冻结平台实测记录](../../evidence/board-20261108/physical-review.md)

```bash
python3 -B tools/v2/board_station.py build --kit ../payload \
  --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/vu440-w1
```

该命令从版本化输入生成 MIG 示例、两套 SmartConnect 和 AXI CDC，复制工程、加入 V2 文件表、实例化 VIO/JTAG，综合并布线，再导出物理审查报告及同一 DCP 的 `release/rkv-v2-w1.bit` 和 `release/rkv-v2-w1.ltx`。各阶段保留命令、日志、返回值与源文件哈希。站点产出的 `release/station.json` 已绑定构建 ID、ROM、bit/ltx 哈希。补齐真实路径、器件序列号、可用物理 DDR 容量和锁文件。参照 `release/physical-review-template.json` 核实 setup/hold、外部路径、时钟相位、CDC、复位、DRC、异常约束和资源报告，并将签认记录放在 `physical_review` 指向的位置。站点通过核验后的位流及配对探针才具备实物验收条件。

## 同位流验收

使用已有站点物理流程生成冷启动回执和受控主机日志。首次 DDR 资格检查使用上一连接的日志、SHA-256 和探针，检查十次冷配置、完整 2 GiB 和 30 分钟压力。每项独立 W1 的主机状态、回执和输出目录使用新路径，`owner_lock_path` 始终指向同一物理设备锁。后续冷启动使用同一位流的合格回执。以下变量均由站点上一次真实连接或本轮已核验构建提供。

```bash
python3 -B tools/m1/board_qualify.py --platform "$STATION" --previous-state "$OLD_STATE" \
  --previous-state-sha256 "$OLD_SHA" --previous-ltx "$OLD_LTX" --output "$DDR_QUAL"
python3 -B tools/v2/board_accept.py run --platform "$STATION" --kit ../payload \
  --case numeric --policy auto --output results/numeric
python3 -B tools/m1/board_cold_start.py --platform "$NEXT_STATION" --qualification "$DDR_QUAL" \
  --previous-state "$OLD_STATE" --previous-state-sha256 "$OLD_SHA" --previous-ltx "$OLD_LTX" \
  --reason "independent W1 measurement" --output "$COLD_RUN"
```

对 `cancel/auto`、`perf/flat` 和 `perf/auto` 分别执行独立冷启动和 `board_accept.py run`，然后比较两个性能目录。

```bash
python3 -B tools/v2/board_accept.py compare --baseline results/perf-flat --candidate results/perf-auto
```

每次先整镜像写入并逐字节读回，再依次配置六个地址边界、工具释放周期、策略与运行代，最后放开 CPU。数值用例在已退休的 CQ 上停住固件，检查六组 151,936 项 FP32 logits、两个完整物理槽、K/KS/转置 V/VS 的有效区、两次前缀恢复和清理。Worker 都实际写入 `24`，三次 EOS 均为 `151645`，Reducer 给出 `9`。性能用例连续运行，以第一条设备命令接受到最后一条可用 CQ 计 JCT，另存含工具时间、消费结束与固件 FINISH 时间、64 B native 读写 beat 及退休写数。两种模式均记录位流和镜像身份。

站点的同一数值读回函数已经对两次真实 RTL 的 DDR 快照逐字节重放。正常组 9 个、取消组 11 个检查点全部通过，共读取 1,218,398,208 B 的 KV 与 logits。回放使用各自原始固件的设备记录，实物性能仍取自站点的独立连续运行。[读回回执](../../evidence/v2/vu440-preflight/readback.json)

取消用例预装第 31 项 RESTORE 的运行代、tag、槽与 generation。native 写命令接受数超过退休数后，监督器才申请取消。驱动核对取消时的写债务、取消目标、脏槽、清理结果、重开代际和最后六个 token。按相同数据核对 76 项命令。普通 CPU 复位时监督器接管已接受的命令，等待清退并清理所有占用槽，下一次启动使用新的运行代和物理 tag/generation 基址。FPGA 配置级冷复位由站点原有整链流程管理。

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
