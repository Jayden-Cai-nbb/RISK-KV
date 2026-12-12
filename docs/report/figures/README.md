# V2 源码图件

## 图 1　四槽数字服务与板壳边界

```mermaid
flowchart LR
  H[主机邮箱] --> S[rkv_v2_dag_board_service]
  S --> E[rkv_dag_events]
  E <-->|工具令牌、事件及输出消息| CPU[rkv_v2_rv32 / PicoRV32]
  CPU -->|设备 MMIO| G[rkv_dag_guard]
  G -->|命令与代际| B[rkv_batch_port]
  B --> N[rkv_n0_backend]
  N --> C[rkv_m1_compute / openTPU]
  C --> A[native 访存与仲裁]
  N -->|服务访存| A
  A <--> D[板壳 AXI / CDC / MIG / DDR]
  S -->|接受、完成、消费| P[rkv_workflow_pmu]
```

[顶层实例与信号](../../../platform/v2/rkv_v2_dag_board_service.sv) · [监督器](../../../rtl/v2/rkv_dag_guard.sv) · [派发端口](../../../rtl/v2/rkv_batch_port.sv) · [计算与访存](../../../rtl/v2/rkv_n0_backend.sv) · [实际板壳绑定](../../../platform/v2/rkv_v2_board_port.vh)

## 图 2　四槽固件的一次依赖释放

```mermaid
sequenceDiagram
  participant E as 工具事件邮箱
  participant F as RV32 DAG 固件
  participant N as 单 NPU
  E->>F: 工具完成，提供实际长度与 token
  F->>F: 检查父任务，选择就绪槽
  F->>N: 提交 tag、槽掩码、位置、输入
  N-->>F: 匹配 CQ 与输出 token
  F->>F: 消费后判断 EOS 并发布消息
  F->>F: 各父任务完成后释放 Reducer 或条件复核
```

[固件解释器](../../../firmware/v2/dag_runtime.c) · [事件邮箱](../../../rtl/v2/rkv_dag_events.sv)

## 图 3　两种行复用的共同计算单元

```mermaid
flowchart LR
  W[双槽 W1：同一上下文多个 prefill token] --> ACT[ACT RAM 驻留多行]
  B[四槽热解码：多个就绪 Worker 各一行] --> ACT
  DDR[权重块与尺度] --> MXU[MXU 并行计算]
  ACT --> MXU
  MXU --> T[TMEM 及后续算子]
  T --> O[各槽输出与 KV]
```

左侧为分别验证的两种输入组织。[ACT RAM](../../../vendor/openTPU/rtl/mem/otpu_actram.sv) · [MXU](../../../vendor/openTPU/rtl/mxu/otpu_mxu.sv) · [W1](../../../evidence/v2/w1-prefill-wide/summary.json) · [热解码](../../../evidence/v2/four-worker-batch/summary.json)

## 图 4　双槽 W1 取消与安全回收

```mermaid
flowchart LR
  A[接受命令并持有槽与代际] --> B[收到取消，阻止逻辑提交]
  B --> C[等待已接受的读写及验证返回]
  C --> D[消费匹配的取消 CQ]
  D --> E[DIRTY 旧代整槽清理]
  E --> F[最后写退休并消费清理 CQ]
  F --> G[FREE，再次 OPEN 发布新代]
```

[上下文状态机](../../../rtl/v2/rkv_context_control.sv) · [真实桥接回归](../../../evidence/v2/vu440-wide/bridge.json)

## 图 5　独立分页实验路径

```mermaid
flowchart LR
  SW[软件分配与部分页 COW] --> M[安装虚拟页或 extent 映射]
  M --> L[检查共享引用与独占写权限]
  N[NPU 虚拟 KV 扇区] --> P[rkv_native_kv_pager]
  P --> R[rkv_paged_reader]
  L --> R
  R --> D[物理帧读写]
  D -->|物理子事务退休| R
  R -->|匹配完成| P
```

[页桥](../../../rtl/v2/rkv_native_kv_pager.sv) · [页表和写前检查](../../../rtl/v2/rkv_paged_reader.sv) · [权限证明](../../../evidence/v2/paged-native/leases-formal.json)
