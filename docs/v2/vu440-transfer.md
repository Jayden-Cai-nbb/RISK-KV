# VU440 异机交付

将整个目录复制到配有 Vivado 2022.2 的 VU440 Linux 实验站。目录内三份 ZIP 共 1,108,865,330 字节。基础包包含源码、部署固件、模型、运行程序、DDR 镜像和许可证。两个补充包分别复用基础包中的权重，各有自己的源码版本和离线重建程序。

先在接收目录核验三个文件，再解压到新的工作目录。

```bash
sha256sum -c SHA256SUMS
mkdir base wide dag4
unzip -q risk-agent-v2-vu440.zip -d base
unzip -q risk-agent-v2-vu440-wide.zip -d wide
unzip -q risk-agent-v2-vu440-dag4.zip -d dag4
```

| 要运行的验收 | 起点 |
| --- | --- |
| 稳定版，两槽完整 W1、前缀恢复、取消与重试 | [基础包说明](base/START.md) |
| 一份 W1 固件与同一位流选择四行或八行 prefill，比较设备 JCT | [宽 prefill 说明](wide/START.md) |
| 四槽、两条冷 DAG、真实工具和 EOS，逐槽与跨 Agent 合批及取消重试 | [四槽 DAG 说明](dag4/START.md) |

各包的 `START.md` 给出固定 Git 提交与离线重建命令。站点按对应手册生成配对的 bit 和 ltx，绑定实际板卡、探针及 DDR 模组，完成 DDR 资格检查与 STA，再执行同位流验收。`transfer.json` 列出逐包字节数、SHA-256 和源码提交。
