# 四槽 NPU 的物理 KV 读写

### 12 月 13 日归档的配对结果

相同四槽热检查点、两轮解码、种子 7440 与 10% 背压。各组均执行 5,002,756,096 次 INT8 MAC、10,229,760 次 MXU 推进和 312,520 笔物理写。表中服务周期为两条合批命令之和。读直通的基线采用修复反压仲裁后的注册化实现。[三组原始事件](../../evidence/v2/paged-native/masked-raw.zip) · [配对汇总](../../evidence/v2/paged-native/masked.json)

|配置|服务周期|物理读取 B|写前核对读 beat|活跃帧 B|
|---|---:|---:|---:|---:|
|16 token，注册化地址|91,514,401|1,418,185,856|688,020|27,439,104|
|16 token，增加读直通|86,772,623|1,425,250,304|689,863|27,439,104|
|16 token，增加字节掩码写|68,766,230|1,365,913,536|0|27,439,104|
|256 token，保留读直通和掩码写|40,107,849|1,285,696,256|0|60,555,264|

读直通节省 5.18% 周期，物理读量增加 7,064,448 B。固定直通并改用字节掩码后，写前核对读从 689,863 笔降为 0，服务周期减少 20.75%。236,544 笔 KV 写共开启 473,088 B，全部属于实际追加。

页长增至 256 token 后，服务周期减少 41.68%，活跃容量增至 2.21 倍。四槽的初始长度为 107、107、164、164，各占一个独立物理帧。两个通道的写回顺序可以不同，复核以步号和虚拟地址匹配，逐笔比对掩码和有效字节。不同布局的物理池分别对照各自的软件参考，八份逻辑槽摘要一致。早期连续旁路为 13,053,460 拍，粗页耗时约为其 3.07 倍。该比值仅用于跨版本定位开销。[页长对照](../../evidence/v2/paged-native/coarse.json) · [映射、实际写回差值及参考](../../evidence/v2/paged-native/coarse-raw.zip)

### 原生写回的字节归属

在 W1/W2 四个 Worker 的两步真实解码中，按通道把独立接受的 native 写命令与写数据依次配对，记录全部 KV 写地址、数据及字节使能。探针开启前后八组 logits、完整槽、10,229,760 次 MXU 推进、21,167,788 笔读、312,520 笔写和 13,052,988 个服务周期逐项一致。以下统计只包含位于 KV 槽内的写。

| 字段 | 64 B 写回次数 | 实际开启字节 | 本次追加字节 | 原有前缀字节 | 零填充字节 |
| --- | ---: | ---: | ---: | ---: | ---: |
| K | 3,584 | 229,376 | 229,376 | 0 | 0 |
| KS | 1,792 | 114,688 | 7,168 | 57,344 | 50,176 |
| 转置 V | 229,376 | 14,680,064 | 229,376 | 9,175,040 | 5,275,648 |
| VS | 1,792 | 114,688 | 7,168 | 57,344 | 50,176 |
| 总计 | 236,544 | 15,138,816 | 473,088 | 9,289,728 | 5,376,000 |

所有写回都开启了全部 64 个字节，本次追加占 3.125%。逐拍与原始槽比较，已发布前缀中的值均相同，未发布空间的值均为零。软件参考按私有追加区间应用这些写，在两次生成后重建四槽，八份完整 KV 摘要都与独立原生参考相同。仓库用初始检查点和逐笔数据差值保存真实写回，可恢复原始 37,027,584 B 文本及其 SHA-256。[字节分类与校验](../../evidence/v2/paged-native/stores.json) · [写回差值、初始映射及硬件事件](../../evidence/v2/paged-native/stores-raw.zip)

### 写入和回收合同

每个命令持有槽、代际、标签和页映射。软件分配器在派发前完成引用计数与部分页 COW，写端得到已提交长度、可见长度和固定的私有页权限。写端先检查整笔虚拟写回。被开启的已发布字节必须与物理数据相同，填充字节必须为零，要写的后缀必须映射到独占页。检查通过后，按物理 64 B 扇区旋转数据与字节使能，只提交属于此次追加的部分。物理写返回后失效本地行缓存，匹配消费后才能换代或修改映射。

在 16-token 映射上，私有与共享两组均执行 236,544 笔物理写，物理写使能之和为 473,088 B。独立扇区试验中，写前核对需要 469,397 次物理读，随后逐笔用原虚拟掩码读回另需 695,296 次物理读。共享池占 27,439,104 B，私有池占 34,062,336 B。两次生成后都核对含填充、非活动帧在内的整个物理池。另修改真实尺度写回的前缀、填充或私有权限，三个拒绝用例均在首笔物理写前返回。物理写已经落地但退休响应被扣留 127 拍时，取消保留旧映射，收到匹配响应并消费后才释放。[读写 RTL](../../rtl/v2/rkv_paged_reader.sv) · [在途写验收](../../tb/v2/tb_paged_writeback.sv)

```bash
python3 -B tools/v2/agent_batch_rtl.py build --output build/write-monitor
python3 -B tools/v2/agent_batch_rtl.py run --arm batch --trace-kv-writes --build build/write-monitor --input build/four-pack --output build/native-writes
python3 -B tools/v2/paged_native_input.py prepare --isa build/four-isa --share --output build/page-input
python3 -B tools/v2/paged_native_input.py writes --isa build/four-isa --share --trace build/native-writes --output build/page-gold
python3 -B tools/v2/paged_writeback.py build --output build/page-writer
python3 -B tools/v2/paged_writeback.py run --build build/page-writer --input build/page-input --trace build/native-writes --gold build/page-gold --output build/page-replay
python3 -S -B tools/v2/paged_native_report.py verify-stores --output evidence/v2/paged-native
```

### 单 NPU 连续执行两轮

同一台 openTPU 从四个真实 Worker 的热检查点执行两轮，每轮的输出直接进入下一轮。各组均执行 5,002,756,096 次 INT8 MAC，核对八份完整 logits 及 28 层 KV，并返回相同的四个 EOS。所有映射组在两轮末尾分别与独立的完整物理帧池逐字节摘要对照。DDR 采用种子 7440、10% 背压、最小读延迟 8 拍。下表记录物理存储侧接受的 64 B 事务。

| 寻址和映射方式 | 两次服务周期 | 物理读 beat | KV 收集读 | 写前核对读 | 物理写 beat |
| --- | ---: | ---: | ---: | ---: | ---: |
| 连续地址旁路 | 13,053,460 | 21,167,788 | 0 | 0 | 312,520 |
| 连续地址，用有效长度筛选 | 54,644,501 | 20,552,974 | 1,365,504 | 231,010 | 312,520 |
| 16-token 私有页 | 85,161,646 | 22,201,389 | 2,557,673 | 687,256 | 312,520 |
| 16-token 共享页 | 85,020,174 | 22,192,175 | 2,548,686 | 687,029 | 312,520 |
| 共享页，地址计算插入寄存器 | 92,345,129 | 22,208,778 | 2,564,460 | 687,858 | 312,520 |
| 共享页，修正反压仲裁并直通整扇区读 | 86,772,623 | 22,269,536 | 2,363,335 | 689,863 | 312,520 |

前四行共用同一可执行文件。物理共享节约 6,623,232 B 活跃帧（19.44%），相对同页格式的私有组只节约 141,472 拍（0.166%）。共享组的服务周期仍为连续旁路的 6.51 倍。该原型在处理分段 KV 时要排空普通访存，维护页权限及写前核对；转置 V 的一个虚拟扇区又可能跨多个物理扇区。连续有效长度筛选虽然减少了读取，串行处理仍拉长了服务窗口。目前竞赛交付继续使用连续布局。[逐命令原生事件、源码快照及数字结果](../../evidence/v2/paged-native/npu.json) · [原始事件归档](../../evidence/v2/paged-native/npu-raw.zip)

后两行来自不同 RTL 版本。早期版本在另一个通道获得页访问权时，可能提前撤回已提出且受反压的普通请求。定向测试保留了首个失败和修复后的握手记录。修正版直通 259,878 笔对齐且留在原通道的读，并在同通道旧读排空后本地完成 845,824 笔纯填充读。不同版本间 5,572,506 拍的差额包含仲裁改动。[仲裁首错与修复](../../evidence/v2/paged-native/admission.json)

在相同源码的 VU440 独立布线对照下，给早期地址转换插入寄存器，20 ns 约束的寄存器间 setup 余量从 −3.728 ns 提至 +1.286 ns。修正仲裁后，登记地址的基础版使用 11,476 LUT、7 DSP；开启双口读直通后为 13,204 LUT、17 DSP，寄存器间 setup 为 +1.108 / +1.037 ns，hold 为 +0.053 / +0.055 ns。四个模块在零外部延迟约束下的全局最差 hold 均为 −0.196 ns。[布局布线报告与综合参数](../../evidence/v2/paged-native/npu-area.json)

上游 QST 写队列实际保留了字节使能，却为每个部分写先填读原数据，再对 native 端口发出全使能写。候选适配器将聚合后的使能直接送至支持字节写的 native 目标。48 笔别名、拆分握手和后续读取的定向实测中，填读从 48 降为 0，使能字节从 3,072 降为 54，内存及相邻字节一致。[两种真实适配器的定向测试](../../tb/v2/tb_native_sw_mask.sv)

### 物理帧写权限

启用 `LEASE_CHECK` 后，配置口从活动页表计算目标物理帧的引用数。共享读允许多个映射，独占写要求替换当前表项后没有其他引用。相同上下文的不同虚拟页分别计数。extent 映射还检查整个物理区间，目标首帧空闲时也能发现中间重叠。软件仍负责在发布私有映射前复制部分页。

双通道 RTL 实际观测到同一帧的三个引用，拒绝四次不合法安装。物理写已被内存接受，配置换代仍连续阻塞 127 拍，旧引用保持为 1，随后旧代退出，计数归零。另一组 extent 事务接受 7 笔、拒绝 3 笔。开启检查后，完整共享池的 236,544 笔真实写回仍为 19,556,467 拍，两次物理池摘要和所有读写计数与基础组相同。[引用、取消与真实写回](../../evidence/v2/paged-native/leases.json)

同一 VU440 分页桥的配置对照为 13,204 → 14,450 LUT、6,481 → 6,614 FF，均使用 17 DSP。20 ns 约束下，寄存器间 setup 分别为 +1.037、+2.400 ns，hold 均为正。完整布局布线及首次工具读取临时文件失败的现场随结果归档。[原始握手与两份布线报告](../../evidence/v2/paged-native/leases-raw.zip)

对实际四槽、每槽 32 页的配置状态机，Yosys 时间归纳证明了任意两个不同虚拟表项共享同一物理帧时均为只读。监视器在冷复位时任意选择两个表项，证明输入允许任意配置、地址、代际与权限。另取得三个只读引用共存的可达波形，以及关闭硬件检查后外部配置可以产生写别名的对照波形。证明覆盖配置状态，流水中真实物理写的退休由上述 127 拍试验独立检验。[归纳、可达波形及求解器输入](../../evidence/v2/paged-native/leases-formal.json)

```bash
python3 -S -B tools/v2/paged_npu_report.py verify --output evidence/v2/paged-native
python3 -S -B tools/v2/paged_npu_report.py verify-area --output evidence/v2/paged-native
python3 -S -B tools/v2/page_lease_report.py verify-formal --output evidence/v2/paged-native
python3 -B tools/v2/agent_batch_rtl.py build --kv-pager --register-map --fast-reads --output build/page-batch
python3 -B tools/v2/agent_batch_rtl.py run --build build/page-batch --arm batch --input build/four-pack \
  --map-input build/page-input --frame-gold build/page-gold --page-mode mapped --output build/page-batch-run
```
