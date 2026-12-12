# RISK-Agent V2 报告材料入口

**RISK-Agent：面向端侧多智能体协同推理的 RISC-V 软硬件协同架构设计**

先按研究问题找到原始配对，再由结论编号定位配置、窗口、原始字段及来源摘要。

|用途|入口|
|---|---|
|最新归档|[五组中断状态与完成窗口](status.md) · [分页对照](experiments/2026-11-29-native-paged.md) · [冷图实测边界](experiments/2026-11-29-cold-native.md)|
|章节与设计选择|[八章取材大纲](report/outline.md) · [三项贡献和机制取舍](report/contributions.md)|
|核对结论|[结论账本](report/claims.csv) · [实验口径](report/methodology.md) · [五组研究问题](report/results.md)|
|取表与制图|[性能](report/tables/performance.csv) · [资源](report/tables/resources.csv) · [正确性](report/tables/correctness.csv) · [五张源码图](report/figures/README.md)|
|复验与引文|[复核命令](report/reproduction.md) · [软件与模型版本](report/references.bib) · [相关研究条目](references.bib)|
|板级证据|[M1 实物](board-validation.md) · [V2 站点交付](v2/vu440-handoff.md) · [四槽数字服务综合](../evidence/v2/dag-board/service-synthesis.json)|

原始证据沿用仓库原路径。历史 M1 图和板级材料保留在下方，引用时标明代际。

## M1 历史材料

M1 阶段题目：**RISK-KV：面向共享前缀推理的RISC-V协同KV生命周期管理与FPGA验证**。

### M1 章节与材料对应

| 章节 | 论述重点 | 材料 |
| --- | --- | --- |
| 引言 | 重复构建、失败残留与持续服务需求 | [研究定位](research.md)、[应用路线](roadmap.md) |
| 背景与相关工作 | 分页、前缀缓存、共享attention与设备侧控制 | [相关工作](research.md)、[BibTeX](references.bib) |
| 系统设计 | 状态所有者、职责划分、地址布局与时钟域 | [架构](architecture.md)、图1/图3/图4 |
| 协议与恢复 | 接收/可见/消费、身份、清理及隔离 | [合同](m1/contract.md)、图2、[关键时序](m1/timing.md) |
| 实现 | RTL、固件、平台桥接、工具与参数 | 源码清单、[复现](reproduce.md)、[设计决策](decisions.md) |
| 实验 | 完整模型仿真、DDR实物、最终整机和收益对照 | [里程碑](milestones.md)、[证据](../evidence/README.md)、[验收](demo.md) |
| 讨论 | 固定负载、实验时钟、共同参考依赖、传输成本 | [状态](status.md)、[路线](roadmap.md) |

新增实物实验章节可直接引用[2026-11-08板上验证](board-validation.md)，各批次及异常事件原件见`evidence/board-20261108/`。

### M1 图表使用

`docs/figures/`提供SVG、PDF及Graphviz源文件。系统图是源码级职责抽象，生命周期图是业务状态抽象；图件来源清单绑定源文件摘要。验证分层图明确当前成果与下一关口。

结果表应逐项标注：配置、样本数、输入身份、比较范围、统计方法和证据编号。仿真周期与请求字节不换算为实测DDR带宽或端到端加速。独立DDR结论标明位流身份，最终整机单独评价。

### M1 结论口径

用具体机制和可复核结果描述设计贡献，例如“成功完成消费后推进逻辑进度”“取消后整区清理并恢复服务”。性能采用实测值；未来方向采用研究问题与验收条件。实验性时钟和固定工作负载作为实验条件集中说明。

完整软件问答质量、多对象、跨断电会话恢复与温压可靠性分别作为后续工作。公开仓库提供精选数值和报告原件；全量大数据归档通过摘要登记。
