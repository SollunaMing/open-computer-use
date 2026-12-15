# K3DEB1-1 验收包

此包固定板上重启演练用的 `k3-rv64-native-bookmark-page-4d2398a8`：labwc 与 Open Computer Use 已配对。验收批次由按次冻结的候选组成；不能把全部 30 条历史记录描述成由同一个最终 OCU 二进制生成。当前包包含原判分器、运行夹具、模型中继与汇总记录，未重新运行或覆盖正式试次。

解包后先运行 `sha256sum -c SHA256SUMS`。随后可离线复算正式成绩：

```sh
python3 -I -B OSWorld-V2/scripts/python/k3_mcp_report.py \
    docs/verification/k3-board-mcp-formal-tasks-20261215.json \
    docs/verification/k3-board-mcp-formal-runs-20261215.jsonl \
    | cmp - docs/verification/k3-board-mcp-formal-report-20261215.json
```

预期结果为 30/30、十项各 3/3，汇总与包内报告逐字节相同。这是公开任务适配集成绩，不是官方 OSWorld 成绩。[评测计划](OSWorld-V2/docs/plans/2026-12-14-k3-mcp-acceptance.md)列出任务和验收约束，[逐次记录](docs/verification/k3-board-mcp-formal-runs-20261215.jsonl)保留模型与 MCP 时延和审计字段。

部署前从 `manifest.json` 取得候选归档及三个摘要。以专用测试账号在私有目录中执行 `scripts/linux-labwc-stage.py` 导入两个二进制，再用 `scripts/linux-labwc-select-release.py` 比较并切换选择器。导入不会启动应用或切换会话。详细参数见[部署说明](docs/linux-labwc-release.md)。跨重启演练必须先验证原配置归档与独立系统回退，不能只使用选择器回滚代替恢复原桌面。板端实测及故障边界见[重启结果](docs/verification/k3-board-candidate-boot-20261215.md)和[执行计划](docs/verification/k3-board-candidate-boot-plan-20261215.md)。

冻结 `prepare`/`score` 入口在 `OSWorld-V2/scripts/python/k3_offline.py`；实际应用输入由 `scripts/linux-labwc-sddm-probe.py` 通过受控 MCP 完成。复跑须使用新的试次目录、模型中继和独立回退，模型决策与历史样本不得混用。包内的报告可在无桌面环境重算；在线复跑需要 K3 的 Wayland 会话、Chromium、LibreOffice、PCManFM-Qt 及配套 OCR、Python 评分依赖和本地模型服务。

用 `scripts/linux-labwc-trial-plan.py TASK SLOT` 生成单个槽位的参数，任务从冻结清单中选取，槽位为 `1`、`2` 或 `3`。传入绝对路径 `--payload`、`--result`、`--state`、`--config`、`--ocr`、`--calc-libs`，以及主机与板端的私网地址 `--host`、`--peer` 和 `--port`。增加 `--prepare` 会在新建的 `--payload` 目录中放齐探针及同级模块，逐一计算摘要并生成 `launch.sh` 和 `trial-plan.json`。省略它时，只打印计划。结果目录由独立的部署流程创建，仅供测试 UID 写入。主机中继使用计划中的 `relay_args`，并让 `PYTHONPATH` 包含包内的 `scripts/tests` 和 `scripts`。照片任务使用 `qwen3:4b`，其余用 `qwen2.5:0.5b`。挂接 SDDM 及比较选择器之前仍需先启动独立回退。

在已验收的 K3DEB1-1 上，标准入口是 `scripts/linux-labwc-board-trial.py`。它要求板上仍保存原 SDDM 配置归档、专用 UID 994、原与候选二进制，以及跨重启演练保留的 SDDM 试验模板；相关条件见[重启验证](docs/verification/k3-board-candidate-boot-20261215.md)。入口固定检查板卡身份、原配置与选择器，从包内准备冻结载荷，并启动限时回退后才切换桌面。结果按新运行 ID 保存在隔离目录。

例如，主机先为一个文件夹试次启动模型中继（参数可由试次计划生成）：

```sh
PYTHONPATH=scripts/tests:scripts python3 -B scripts/tests/k3-copies-relay.py \
    --task bookmark --model qwen2.5:0.5b --host "$RELAY_HOST" --peer "$BOARD_IP" \
    --port "$RELAY_PORT" --requests 1 --seconds 480
```

在 K3DEB1-1 的已校验解包目录中，以管理员身份运行。`BOARD_MACHINE_ID_SHA256` 应取自事先独立核验的板卡记录，不要临时用待操作主机的身份生成：

```sh
python3 -I -B scripts/linux-labwc-board-trial.py start \
    --machine-id-sha256 "$BOARD_MACHINE_ID_SHA256" \
    --run-id k3-replay-folder-example --task folder --slot 1 \
    --host "$RELAY_HOST" --peer "$BOARD_IP" --port "$RELAY_PORT" \
    --ocr "$OCR_ROOT" --calc-libs "$CALC_SCORE_LIBS" --seconds 120
```

试次和回退完成后执行：

```sh
python3 -I -B scripts/linux-labwc-board-trial.py collect \
    --machine-id-sha256 "$BOARD_MACHINE_ID_SHA256" \
    --run-id k3-replay-folder-example
```

`collect` 只读核验原桌面和 PID 1 的回退记录，校验独立审计与 MCP 耗时，并返回本次结果。原始判分与模型耗时同时保存在本次 `copy.json`。若失败，保留试次目录，用新运行 ID 执行独立试次。

上述板端入口已从干净解包目录完成一次[文件夹真实模型复跑](docs/verification/k3-board-kit-replay-20261215.md)。若暂未回退，`collect` 会拒绝读取；等待计时器恢复原桌面后再收集同一次结果。

labwc 源码随包提供：解开 `computer-usable-labwc/source-base.tar.gz` 后，在其中的 `labwc-source` 目录运行 `git apply` 应用包内 `computer-usable-labwc/controlled-mcp.patch`。源码还原可离线检查；复现二进制构建需同等 RISC-V / wlroots 工具链。实际试验以包内二进制摘要为准。
