# 已有证据复核

在仓库根目录运行。2026-11-29 使用基线提交 `42ab42c` 复核了下列 13 个入口，均正常退出。整套 `make v2-check` 通过 69 项回归及布局、主机映射、源码完整性检查。C01 的原始事件及六份输出由 `tb/v2/test_workflow_runtime.py` 复核。运行完整测试使用带 NumPy 的项目 Python 环境。

```sh
make v2-check
python3 -S -B -X utf8 tools/v2/w1_ablation.py verify --evidence evidence/v2/w1-restore-ablation
python3 -S -B -X utf8 tools/v2/w1_prefill.py verify --evidence evidence/v2/w1-prefill
python3 -S -B -X utf8 tools/v2/w1_tile_report.py verify --evidence evidence/v2/w1-prefill-wide
python3 -S -B -X utf8 tools/v2/mxu_columns_report.py verify --output evidence/v2/mxu-columns
python3 -S -B -X utf8 tools/v2/mxu_columns_report.py verify-area --output evidence/v2/mxu-columns
python3 -S -B -X utf8 tools/v2/agent_batch_evidence.py verify --evidence evidence/v2/four-worker-batch
python3 -S -B -X utf8 tools/v2/dag_report.py verify --evidence evidence/v2/dag-workers
python3 -S -B -X utf8 tools/v2/cold_dag_report.py verify --evidence evidence/v2/cold-dag
python3 -S -B -X utf8 tools/v2/paged_report.py verify --evidence evidence/v2/paged-attention
python3 -S -B -X utf8 tools/v2/paged_npu_report.py verify --output evidence/v2/paged-native
python3 -S -B -X utf8 tools/v2/page_lease_report.py verify-formal --output evidence/v2/paged-native
python3 -S -B -X utf8 tools/v2/placement_runtime_report.py verify --output evidence/v2/placement-admission
python3 -S -B -X utf8 tools/v2/board_wide_report.py verify-bridge --evidence evidence/v2/vu440-wide
```

C08 的板上回执见 [持续服务复核](../../evidence/board-20261108/continuous-audit/result.json)。本轮整理读取历史记录。四槽单线程综合的 DCP、全部报告和日志在本机核对 SHA-256 后归档，压缩包收录报告及日志，DCP 身份见 [综合清单](../../evidence/v2/dag-board/service-synthesis.json)。[软件栈与许可](../../THIRD_PARTY.md)

12 月 13 日新增 C18–C21。以下命令在仓库根目录离线复核三种 16-token 配置、粗页对照、五组中断日志、四槽综合报告和结论索引的来源摘要。综合导出件对本机路径与主机名作了替换，清单保留原始和导出后的摘要。

```sh
python3 -S -B -X utf8 tools/v2/paged_mask_report.py verify --output evidence/v2/paged-native
python3 -S -B -X utf8 tools/v2/closeout_report.py
```

每次更新先核对 [claims.csv](claims.csv) 的来源摘要，再更新表和图。C21 仅记录已发布的 W1 子窗口。双图联合 JCT 须在两臂都结束且通过 `dag_native_report.py collect` 和 `verify` 后录入，命令见[冷图实验](../experiments/2026-11-29-cold-native.md)。

W1 配对图从性能表的 C01、C03、C04 三行 JCT 记录读取，使用 Matplotlib 运行 `python docs/report/figures/w1_pairs.py` 可重新导出 SVG。历史 M1 实物图件以[板级记录](../board-validation.md)和其中的原始文件身份为准。
