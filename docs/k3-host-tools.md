# K3DEB1-1 主机验证工具包

此包与原 RISC-V 候选包分开发放。工具包提供版本导入、静态符号核对、启动保护、版本切换、隔离测试和 10 项公开样例的预置与判分。它不含候选二进制、模型权重、个人配置或受限题库。没有安装程序，也不会自动更改 SDDM、重启板卡或接管桌面。

## 先核验，再自检

从独立可信渠道取得工具包摘要，核对压缩包后再解压到全新私有目录。以下命令从解压后的 `k3-host-tools` 目录运行。使用 Linux、Python 3.12 或更高版本、GNU coreutils、pytest、openpyxl，以及支持 SQLite `deserialize` 的 Python。依赖需要事先就绪，本包不会安装它们。将 `TMPDIR`、`TMP`、`TEMP` 指向同一短路径的私有磁盘目录（权限 0700）。

```sh
sha256sum --check --quiet SHA256SUMS
python3 -B scripts/tests/k3-host-selftest.py
```

自检验证清单、运行离线回归，并创建 30 个独立初始状态。每个初始状态都应判为未完成。自检不会启动桌面、模型、浏览器或 LibreOffice，也不会连接板卡。原始样例来源在打包时按固定 Git 提交核验；包内仅保留来源编号和摘要，未打包上游初始化命令、答案或下载位置。

## 候选程序

目标版本 `k3-rv64-e007ab0d-4520a4f8`。以下摘要便于复核，不能代替对发布来源的信任检查。

| 对象 | SHA-256 |
| --- | --- |
| 原候选压缩包 | `dbd012876d0d39e688c0085ca1a9069c02f48f1cf96327f9a56ebf53543d2ab9` |
| labwc | `e007ab0d7f2b70aa980c7afa416275cdac5228ef57745f6e39bee2060aefc522` |
| Open Computer Use | `4520a4f816a4168061423421cec0efc1d818aeb954072c4f7b53cfc85a961131` |

按[导入和回滚说明](docs/linux-labwc-release.md)操作。导入器只向独立的版本目录写入已核验的两个程序，不选择版本。切换选择器仅影响下一次受管启动。一次性试用保护要求独立可信的原入口；它不是系统备份，也没有接入板卡登录管理器。真实会话切换、重启和回滚前，必须确认板卡独占、操作范围以及独立恢复通道。

## 评测范围

`OSWorld-V2` 子目录是独立的合成数据适配集，不是官方 V2 发布版。进入该子目录后可按[样例使用说明](OSWorld-V2/docs/plans/2026-12-14-k3-mcp-acceptance.md)预置和判分。工具包不提供可自动跑完 30 项正式试次的自主 Agent。模型规划三目录复制、浏览器选单和 Calc 传递属于专项测试，模型与执行器的分工见[验证记录](docs/histories/2026-12/20261214-1500-labwc-reobserve.md)。统计脚本要求独立采集的输入和截图审计，不能从测试退出码推断零误操作。

本包中的源码及授权说明分别见顶层 `LICENSE`、`THIRD_PARTY_NOTICES.md` 和 `OSWorld-V2/LICENSE`。核对包内文件清单及来源版本请查看 `manifest.json` 和 `SHA256SUMS`。
