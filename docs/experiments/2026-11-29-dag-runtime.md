# 通用 RV32 固件的两工作流实验

4,852 B 的 RV32I 解释器读取 ROM 中的任务描述符、依赖位图、消息片段和内核覆盖范围。TOOL 任务接收有长度的外部事件，INFER 任务按就绪上下文、当前位置与实际 EOS 选择内核；下游输入由常量段和父任务实际生成的 token 段拼成。四个上下文由一个物理 NPU 串行派发或合批。固件在原生服务端口写入下一步的 token 和步号，匹配读取已退休的原生输出，并用 tag、行掩码及每槽 generation 消费 CQ。

两条轨迹分别保留 W1 的两个 37-token 工具消息和 W2 的两个 67-token 工具消息。各 Worker 从独立预填充的真实前缀起步。外部事件分别在固件 START 后 273,995、124,765、127,540、151,775 拍释放。首轮最早就绪的是一个 Worker；它运行期间，另外三个 Worker 就绪。合批固件因此按 1、3、4 行发出三次命令。四个 Worker 使用自己的原生贪心输出进入下一步，两个实际 Reducer 输入分别有 97、124 个 token，逐项等于把原生生成文字重新交给独立 tokenizer 的结果。这个窗口结束于两个输入发布，后续 Reducer 的 NPU 计算另行计时。

| 同一图、固件及 RTL | 逐槽 | 就绪行合批 |
| --- | ---: | ---: |
| 从固件 START 到 FINISH，拍 | 45,419,376 | 18,633,189 |
| 首次派发接受到最后 CQ，拍 | 45,255,437 | 18,434,730 |
| 退休 RV32I 指令 | 29,138 | 24,843 |
| 实际 native 读，B | 4,987,979,776 | 1,960,322,688 |
| 实际 native 写 beat 字节，B | 20,001,792 | 20,010,880 |

计入工具释放、准备和发布，阶段提速为 **2.43755 倍**。原先同时准备好四行的内核实验为 3.46062 倍。此处存在真实的到达时差，还计入了 CPU 准备和读取结果的设备周期。[三组运行与 PMU](../../evidence/v2/dag-workers/summary.json) · [原始描述符、部署固件及事件](../../evidence/v2/dag-workers/raw.zip)

取消组在 W1 的槽 0 已经接受 native 写且尚未退休时投递事件。第四条计算返回取消，未发布 W1 的下游输入。另一工作流继续，产生完整 124-token 输入，随后固件使用原代际向同一存储服务提交整槽 SCRUB。执行器逐层清零，等待匹配响应及失效屏障。该候选使用四槽连续布局。已交付给 VU440 站点的双槽 W1 服务还单独验证了普通 CPU 复位和跨代重开。

```bash
python3 -B tools/v2/dag_rtl.py deploy --isa build/four-isa --model "$MODEL" --toolchain "$RV32" --output build/dag-input
python3 -B tools/v2/dag_rtl.py build --output build/dag-rtl
python3 -B tools/v2/dag_rtl.py run --input build/dag-input --build build/dag-rtl --rows 1 --output build/dag-serial
python3 -B tools/v2/dag_rtl.py run --input build/dag-input --build build/dag-rtl --rows 4 --output build/dag-batch
python3 -B tools/v2/dag_rtl.py run --input build/dag-input --build build/dag-rtl --rows 1 --cancel --output build/dag-cancel
python3 -S -B tools/v2/dag_report.py verify --evidence evidence/v2/dag-workers
```
