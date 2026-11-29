# VU440 四驻留上下文冷图候选

这份候选在同一位流上运行 W1 和 W2，使用一个 PicoRV32、四个私有 KV 槽和一台 openTPU。CPU 接收四个变长工具消息，执行两个 Worker/Reducer 工作流。W1 两个 Worker 一致时结束，W2 的 Worker 结果不同时启动源码复核。独立冷算的三个已发布结果分别为 `9`、`4` 和 `4`，七个模型任务共生成 14 个 token。板上可选择逐槽派发或最多四个就绪槽合批。[完整参考图](../experiments/2026-11-29-cold-dag.md)

### 离线重建

站点补充包固定于 `1fd137d`，两次构建均为 2,097,817 B。全新离线克隆完成了整幅镜像重建、61 项快速回归和五组站点计划核验。[压缩包、源提交与 SHA-256](../../evidence/v2/dag-board/delivery.json)

稳定基础包固定于 `e325ee9`。将基础包解压到 `base/`，将四槽补充包解压到同级 `dag4/`，按后者的 `START.md` 创建单独的候选源码树。重建器按 28 层把稳定包的模型权重移到四槽布局，保留完整词表与查找表。1,996 个补丁区间包含 8,159,516 B 数据。重建后核对 1,362,410,240 B DDR 镜像的两种字序、35 个程序的实际地址和内容、四个零槽、64 KiB ROM 及四份工具输入。[上板前验收记录](../../evidence/v2/dag-board/summary.json)

```bash
python3 -S -B tools/v2/dag_board_kit.py apply --base ../base/payload --delta ../dag4/overlay --output build/joint
python3 -S -B tools/v2/board_station.py preflight --kit build/joint --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/preflight
python3 -S -B tools/v2/board_matrix.py plan --study dag --platform configs/v2/vu440-station.json --kit build/joint --output build/plan
```

在配置了 Verilator 的工作站可恢复仿真负载，再运行完整板级服务。用于开发的独立参考数据和物理 IO 核验也可以从 Git bundle 离线复核。

```bash
python3 -S -B tools/v2/dag_board_kit.py restore --kit build/joint --output build/cold-input
python3 -B tools/v2/dag_board_sim.py events --output build/event-check
python3 -B tools/v2/dag_board_sim.py build --output build/dag-board-rtl
python3 -B tools/v2/dag_board_sim.py run --case graph --rows 4 --save-readback --input build/cold-input --build build/dag-board-rtl --output build/graph
python3 -S -B tools/v2/dag_board_evidence.py verify --output evidence/v2/dag-board
```

### 站点操作

当前研发分支用已交付的 64 KiB ROM 在本机 Vivado 2019.1 展开了完整四槽数字服务。层次中实际存在 PicoRV32、DAG 事件、退休监督、四槽派发端口、openTPU slice、MXU、native DDR 适配器和 PMU。2019.1 最初拒绝转置存储体的类型化字符串参数；在独立构建目录中保留相同的 RAM 样式常量后，展开报告为 382 条普通警告、0 条严重警告、0 个错误。此项检查覆盖到 native DDR 边界。实验站继续用 2022.2 执行包含时钟 IP、AXI CDC、MIG 和板卡引脚的整机流程。[完整层次及首次失败记录](../../evidence/v2/dag-board/elaboration.json)

使用与稳定包相同的 Prodigy VU440/J11、64 位 DDR4 模组和 Vivado 2022.2。以下命令生成 `build/vu440-dag/release/rkv-v2-dag4.bit`、配套 `.ltx`、站点绑定草稿和物理审核模板。按通用手册完成器件、DIMM、实际序列号、锁路径、时钟、STA、CDC 与配对探针核验。[器件绑定与物理审核](vu440-handoff.md)

```bash
python3 -B tools/v2/board_station.py build --check-cdc --kit build/joint --vivado /opt/Xilinx/Vivado/2022.2/bin/vivado --output build/vu440-dag
python3 -B tools/m1/board_qualify.py --entry unconfigured --platform "$STATION" --output "$DDR_QUAL"
python3 -B tools/v2/board_matrix.py run --study dag --platform "$STATION" --kit build/joint --qualification "$DDR_QUAL/summary.json" --output results/dag
```

`unconfigured` 用于现场确认的空白器件。替换已有受管理镜像时，通用手册给出 `replace-managed` 的前序日志、哈希和配对探针参数。五组验收依次为逐槽数值、四槽数值、在途取消并重试、逐槽性能和四槽性能。各组使用独立冷启动，完整写入并读回同一初始镜像。两次性能测量按真实工具释放和最终应用消息发布计算整体及各图 JCT，记录实际时钟和上下界。数值组在稳定 CQ 核对完整 logits、有效 KV 和 28 层全槽。成功消费后才更新工作量计数，正常图有 852 个纯 prefill 输入、14 个生成结果及三次整槽清理。

### 控制和退休

邮箱沿用 M1 控制窗口。四槽个性标识为 `0x52444732`，相邻寄存器相隔 8 B。主机在 ARM 前设置七个几何字，选择四个事件的延迟并逐 token 填入 RAM，再以实际长度封存。工具支持定时释放与带当前运行代的外部释放，阻塞的 RV32 在工具到达、取消或 CQ 就绪时唤醒。输出消息只在 SINK_END 发布后可读。

| 邮箱字 | 用途 |
| --- | --- |
| 0–3 | 个性、数值检查开关、运行代与 ARM、状态与 PMU 可读标志 |
| 4–10 | 程序基址/上界、logits、输入表、输出表、首 KV 地址、层跨度 |
| 11–15 | 检查点匹配放行、物理 tag、命令状态、预装的取消 tag 与任务位图 |
| 16–23 | 工具选择、延迟、token 追加、长度封存、派发行数与事件模式、手动释放、运行代与取消/重试 |
| 24–37 | 发布槽/索引、消息位图、长度、token、发布时刻、固件起止、完成码和实际工具释放时刻 |
| 38–43 | 四槽物理代、槽状态、间接读取首错及成功 prefill/生成/清理/取消次数 |
| 44–59 | 64 位 native 读、写、退休写、四个连续 PMU 窗口、已消费命令数 |
| 60–63 | 预装取消目标的槽代、槽号、匹配当前运行代的武装及触发时未退休写数 |

普通 CPU 复位由独立监督器接管现有命令。监督器取消在途计算，消费匹配 CQ，再逐个清理占用槽。只有所有旧物理写退休且主机通路空闲时才切换运行代和 tag/gen 基址。用完整图 ROM 测试时，末次清理写的退休通知扣留 127 拍。恢复后的第三条物理命令在运行代 2、槽代 2 重新计算前四个 token，完整 KV 与干净执行一致。独立的五-token 重试固件在一笔真实 NPU 写未退休时收到主机事件，清理后恢复全部 KV 和 logits，最终返回 token `1372`。[监督器](../../rtl/v2/rkv_dag_guard.sv) · [事件接口](../../rtl/v2/rkv_dag_events.sv) · [站点驱动](../../tools/v2/dag_board_accept.py)
