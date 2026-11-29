# 四槽 NPU 的物理 KV 读写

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
