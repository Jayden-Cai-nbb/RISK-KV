# 四上下文 W1/W2 冷图的原生计时

两条图用同一份 5,784 B PicoRV32 固件、35 个参数化程序、一台 NPU 和四个空槽启动。四个有长度的工具事件释放真实输入。固件执行 Worker、Reducer，并根据 Worker 结果是否相同决定是否调用源码复核。单槽派发和最多四槽合批均允许同一槽一次 FEED 四个连续位置。两组比较的是就绪上下文合批，固定每槽 prefill 能力、初始镜像和 native 存储种子。

原生测试台在接受时记录实际代码地址、步数、token、槽及所有者代际。每个 CQ 都核对两个 native 通道的物理读写计数，消费后才推进参考位置。生成时核对全部 151,936 项 logits、有效 KV 和整个 28 层物理槽。清理时核对整槽为零。两个工作流的 JCT 各自从首个工具到达到最终应用消息发布计时，W2 的终点含条件复核。另有首次设备接受至最终 CQ、固件 START 至 FINISH 两个窗口。[独立冷算](../../evidence/v2/cold-dag/summary.json)

### 12 月 13 日核验的并发 W1 发布窗口

五组原生仿真在 11 月 29 日 18:02–18:05 留下最后记录。进程核查显示仿真已退出。每组日志均以已接受的下一条命令结束，缺少该命令的 CQ 和全图结束标记。逐条回放核对了实际输入、代际、所有者、完成顺序、数值摘要和发布消息。[原始日志与数值记录](../../evidence/v2/cold-native/interrupted-raw.zip) · [五组核验结果](../../evidence/v2/cold-native/interrupted.json)

|最大就绪行数|W1 首工具事件|W1 结果发布|W1 耗时，拍|全程已消费命令|
|---:|---:|---:|---:|---:|
|1|187,648|884,455,944|884,268,296|190|
|4|187,648|852,622,277|852,434,629|193|

同一固件、构建、DDR 镜像和内存时序下，两个 W1 都向 sink 10 发布 token 24（答案 9）。四行组提前 31,833,667 拍发布，缩短 3.60%。此处计入同机 W2 竞争，起止点与双槽 W1 设备 PMU 不同。W2 最终发布、两图总完成时间及调度公平性均缺完整实测。组合调度另有 W1 发布记录，配对基线尚未发布，故不计算策略加速比。

### 实测前冻结的资源模型预测

将已归档的四行冷 FEED、热 Worker 的 1/3/4 行服务、正常整槽清理、矩阵形状和 DDR 校准带入同一份 RV32 固件。两行贪心成本在一行和三行间插值，其他 FEED 宽度用四行样本校准访存与计算重叠项。预测台在 CPU 停在阻塞的 EVENT_WAIT 时推进虚拟设备时钟至下一个真实工具或模型完成事件。固定 8,192 拍服务的逐周期 CPU 与快进模式产生相同的 225 条派发、逐次时间戳、指令数与三个应用消息。数值预测使用独立冷算的已知输出。时间验证使用独立运行的原生 RTL。

| 最大就绪槽数 | 预测派发 | 预测首工具至最终发布，周期 | W1 预测 JCT | W2 预测 JCT |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 231 | 1,195,282,791 | 884,212,029 | 1,195,280,016 |
| 2 | 227 | 1,174,016,822 | 862,946,060 | 1,174,014,047 |
| 3 | 227 | 1,174,126,816 | 863,056,054 | 1,174,124,041 |
| 4 | 225 | 1,163,447,112 | 852,376,350 | 1,163,444,337 |

预测和校准输入在完整原生作业结束前归档。[冻结预测](../../evidence/v2/cold-native/forecast.json) · [真实固件预测记录](../../evidence/v2/cold-native/forecast-raw.zip)

```bash
python3 -B tools/v2/dag_isa.py build --output build/predicted-cpu
python3 -B tools/v2/dag_forecast.py --input build/cold-graph --build build/predicted-cpu --output build/prediction
python3 -S -B tools/v2/dag_native_report.py verify-forecast --output evidence/v2/cold-native
python3 -B tools/v2/dag_rtl.py build --output build/cold-native-rtl
for w in 1 4; do
  python3 -B tools/v2/dag_rtl.py run --input build/cold-graph --build build/cold-native-rtl --rows "$w" --output "build/cold-native-$w"
done
```
