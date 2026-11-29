# W1 第一层 Q/K/V 的 native 队列与背压扫描

从 W1 首个四-token prefill 的实际 912 条指令程序提取第一次层循环内的 Q、K、V 投影。保留原输入、权重、尺度、归一化和量化。六个高地址输入搬至保持通道哈希的低地址，得到 16 MiB 小夹具。按原地址和紧凑地址分别在 ISA 执行，比较 16,384 个 FP32 输出。每种 native RTL 配置再逐字节比较三个投影的输出，共执行 16,777,216 次 INT8 MAC 和 32,768 次 MXU 推进。

每个时序条件测量 13 种配置，包括深度 4/8/16/32/64、A/B 不同队列配额、A 口按目标通道准入、B 口独立 credit、每次预取 8/16/32 个 64 B 尺度 beat，以及在 A 预取期间交错发一个已排队的 B 读。B 独立 credit 由一个四项有序分发队列实现，两个通道分别推进，同一 B 读仍由旧标签队列合并。另用 2,048 个有全、半和零掩码的事务检验两路顺序和无丢失。原始 QD16 RTL 与实验基线的周期、分类计数、两通道 65 档占用直方图及数值全部一致。[52 组逐项结果](../../evidence/v2/qkv-native/cases.csv) · [原始事件](../../evidence/v2/qkv-native/raw.zip)

| 两路条件，seed 7440 | QD16 周期 | 最短周期 | 取得最短周期的配置 |
| --- | ---: | ---: | --- |
| 读延迟 8，两路各 10% 背压 | 42,170 | 42,019 | QD32、QD64、A8/B32 |
| 读延迟 8，两路 0% 注入 | 38,313 | 38,184 | QD64、8 beat 预取 |
| 读延迟 32，两路各 10% 背压 | 42,312 | 42,128 | QD64 |
| 通道 0/1 分别 5%/55% 背压，通道 1 再加 24 拍读延迟 | 79,781 | 79,716 | B16 加四项独立分发 |

标准条件下，4,294 个 B 发行被拒且只有一路满的周期中，对侧有 364 拍未提出 native 命令。非对称条件下对应数为 36,067 和 19,196。增加的独立分发缓冲在标准条件节省 32 拍，在非对称条件节省 65 拍；把 B 私有配额降为 12 再加 4 项分发，标准条件比基线多用 48 拍。读重排在这四种条件中都未取得最短周期。完整 W1 的 QD32 比较另有端到端数据，其他配置的收益范围限于本投影片段。测试时共享了可调上界的诊断 RTL，逻辑队列配额与 OOC 物理面积分别报告。[完整 W1 与面积](2026-11-28-w1-prefill.md)

### 独立尺度请求队列

在 MXU 尺度读和 native A 口之间加入四项有序地址队列。用同一可执行文件将容量锁定为一项或四项，保留一拍输出寄存和系统复位语义。在标准条件和 5%/55% 非对称背压下分别做一次配对。独立监视器逐笔核对 32,768 个尺度地址的出队顺序，完成时队列为空，三个投影的 16,384 个 FP32 输出逐字节一致。

| 内存条件 | 一项周期 | 四项周期 | 四项组实际最高占用 | 尺度口单独阻止发射的拍数 |
| --- | ---: | ---: | ---: | ---: |
| 标准 | 42,170 | 42,170 | 1 | 0 |
| 通道不对称 | 79,781 | 79,781 | 1 | 0 |

两组一项配置的全部 16 个计数器均重现先前的 QD16 控制。两种内存条件都没有积压到第二个尺度请求，增加容量无周期收益。在这个算子上保留原有一项寄存，后续评估继续观察权重块的发射和返回。[逐口计数及输出校验](../../evidence/v2/qkv-native/scale.json)

```bash
python3 -B tools/v2/qkv_study.py prepare --fixture build/w1-input --output build/qkv-input
python3 -B tools/v2/qkv_study.py build --output build/qkv-rtl
python3 -B tools/v2/qkv_study.py sweep --build build/qkv-rtl --input build/qkv-input --output build/qkv-cases
python3 -B tools/v2/qkv_study.py build --frozen --output build/qkv-original-rtl
python3 -B tools/v2/qkv_study.py sweep --memory nominal --variant d16 --build build/qkv-original-rtl --input build/qkv-input --output build/qkv-original
python3 -S -B tools/v2/qkv_report.py verify --evidence evidence/v2/qkv-native
python3 -B tools/v2/qkv_study.py build --scale-queue --output build/qkv-scale
python3 -B tools/v2/qkv_study.py sweep --build build/qkv-scale --input build/qkv-input --scale-slots 4 \
  --memory nominal --memory asymmetric --variant d16 --output build/qkv-scale4
python3 -S -B tools/v2/qkv_report.py verify-scale --evidence evidence/v2/qkv-native
```
