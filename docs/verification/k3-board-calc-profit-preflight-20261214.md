# K3DEB1-1 公开利润样例与原生 Wayland 候选预检

接续 [Chromium 到 Calc 的模型诊断](k3-board-chromium-calc-model-20261214.md)。本轮使用冻结的 `profit` 公开适配样例，不计入模型正式试次。

- 从签名包索引取得 `openpyxl` 3.1.5 和 `et_xmlfile` 2.0.0，经摘要校验后仅解压到测试工具目录。未安装系统包；判分命令禁用 `openpyxl` 的可选 lxml 路径。低权限测试账号能生成三个原始工作簿，未完成的工作簿均被未修改的判分器正确拒绝。
- `profit-diagnostic-55` 在 MCP 握手前失败。日志显示 XWayland 找不到前 33 个显示号中的空位；板端核对这 33 个显示号均有锁和套接字。未清理其他会话的锁或套接字。
- 修复了 [labwc 工作区缩略图](../../../computer-usable-labwc/src/workspaces.c)对 XWayland 专用成员的无条件引用。启用 XWayland 的本机构建和禁用 XWayland 的 RISC-V 构建均通过；后者经 QEMU 和板端 `LD_BIND_NOW=1` 版本检查通过。labwc SHA-256 为 `2e1bd9d9234364f32aab74842a125afb7454f2990ea2af11f4378062fa42f3cb`。
- `profit-diagnostic-55b` 用原生 Wayland 候选成功接通 MCP 并准备了工作簿，但未在 25 秒内定位到唯一匹配且活跃的 Calc 原生窗口。未登记目标，截图读取和输入均未发生，审计不能标记完整。冻结判分器返回 `workspace_mismatch`，D1 至 D5 无值或公式。本地已补只记录视图计数、不输出标题的就绪诊断，未放宽窗口绑定，未上板复测。
- 两次计时器均恢复原 SDDM 会话和旧版选择器；独立复核原配置与备份一致，无残留测试进程，SSH、网络和 SDDM 正常，临时传输端口已关闭。

正式累计仍为 3/30。下一步在原生 Wayland 候选上收集 Calc 视图就绪计数，再验证利润列保存和独立判分。
