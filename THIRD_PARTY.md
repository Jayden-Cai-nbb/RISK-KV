# 来源、许可与贡献范围

| 依赖 | 固定版本 | 许可与来源 |
| --- | --- | --- |
| openTPU | `91df41092f612361c5bc22f83b31d23382ffabb0` | [上游](https://github.com/FeSens/openTPU)，[Apache-2.0](vendor/openTPU/LICENSE) |
| PicoRV32 | `ef203c2b0a3fb793280f5114941416c425c5b461` | [上游](https://github.com/YosysHQ/picorv32)，[ISC](vendor/picorv32/COPYING) |
| Qwen3-0.6B | `c1899de289a04d12100db370d81485cdf75e47ca` | [模型仓库](https://huggingface.co/Qwen/Qwen3-0.6B)，模型权重由原发布渠道获取 |
| Vivado及其IP | 2022.2 | 由用户授权安装生成；本仓库提供配置与集成脚本，不包含安装包或生成的受限IP源码 |
| MAServeBench | `22483ab5df5eff562061953d564aac47a9423c2f` | V2 通过 Python 接口使用工作流、依赖图及真实工具事件。该提交未列出项目许可证，源码由使用者从[作者仓库](https://github.com/ShengxuanQiu/MAServeBench/tree/22483ab5df5eff562061953d564aac47a9423c2f)单独检出。 |
| GSM8K | `3101c7d5072418e28b9008a6636bde82a006892c` | W3 使用官方测试集的有序样本，token 化记录随附原 [MIT 许可证](https://github.com/openai/grade-school-math/blob/3101c7d5072418e28b9008a6636bde82a006892c/LICENSE)。[数据集](https://github.com/openai/grade-school-math/tree/3101c7d5072418e28b9008a6636bde82a006892c/grade_school_math/data) |

V2 数值环境及主要 Python 依赖见[版本清单](configs/v2/requirements-host.txt)。MAServeBench 的模版示例和本项目的证据检索、RTL 审查、数学候选任务在 trace 中分别标识。

W1 形式验证使用 sv2v 0.0.13（BSD-3-Clause）和 Ubuntu 的 Yosys 0.52-2。程序从原渠道取得，归档记录实际二进制摘要、转换后的模型、证明脚本与日志。[sv2v 固定版本](https://github.com/zachjs/sv2v/releases/tag/v0.0.13) · [Yosys SAT 工具](https://yosyshq.readthedocs.io/projects/yosys/en/latest/cmd/index_formal.html)

`vendor/`保留本项目所需的源码与工具子集，完整上游可按固定提交获取。

W1 的 prefill 对照在 openTPU 原生适配器已有的 `QD` 参数处增加一项编译选择。定义 `RKV_W1_NATIVE_Q32` 时每通道 A/B 请求队列取 32 项，默认沿用上游 16 项。仲裁、返回、写退休和数值逻辑使用同一份源码。

V2 继续使用 openTPU 的量化、浮点语义、编译器、ISA 与 NPU RTL。工作树为批处理内核增加按槽保留完整 logits 的观测选项，为 Qwen3 宽 prefill 增加按行查询暂存和输出残差复用，并为 ISA 的矩阵行读取提供可选页映射入口。实际 native 源的实验性队列与调度变体在独立构建目录生成。核心 HDL 的 VU440 OOC 对照、板接口展开和 CDC 功能诊断使用本机 Vivado 2019.1，站点 MIG/实现流程使用 2022.2。[四槽数值实验](docs/experiments/2026-11-29-four-worker-batch.md) · [真实页映射](docs/experiments/2026-11-29-paged-attention.md)

openTPU 工作树的 MXU 有四处代码标识符 `mk` 改为 `rkv_max_sort_key`，用于工具兼容。导出过程的兼容转换保存前后摘要与差异。具体工作树文件以发布清单为准。DPI 适配许可见 `tb/npu_dpi/LICENSE.openTPU`。

原创实现主要包括KV生命周期控制、执行/清理/退休管理、RISC-V服务固件、平台适配及验证工具。模型算法、完整计算引擎、处理器及已有共享attention方法归属各原作者。

项目原创部分尚未指定开源许可证，著作权由各贡献者保留。公开仓库用于项目展示与协作；第三方文件继续适用其原有许可证。模型、工具和板卡手册通过各自发布渠道取得。
