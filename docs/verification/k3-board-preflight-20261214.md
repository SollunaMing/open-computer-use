# K3DEB1-1 暂存与原生预检（U-K3-01）

## 已确认的验收范围

K3DEB1-1 在测试期间由本任务独占。用户授权候选版本部署、LXQt 会话切换、重启、回滚和重新部署，以及仅对 Chromium、LibreOffice Calc 和 PCManFM-Qt 的隔离测试窗口截图与输入。不采集整屏、登录界面或其他窗口。

正式验收改用现有 `public-json-offline-v1` 的 10 项公开适配任务，仍须达到总计 27/30、每题至少 2/3。结果不称为官方 OSWorld-V2.1 成绩。当前正式试次 0/30。

## 已验证

- 板卡为 RISC-V，当前 SDDM 自动登录的是首次初始化会话，未见 `lxqt-session` 运行；不能据此认定已进入真实 LXQt。系统启用了 `ssh.socket`、NetworkManager 和 SDDM。已验证现有 SSH 连接，尚未验证重启后的重连或独立串口恢复。
- 两个压缩包经端到端摘要校验后存入 `/var/lib/k3-ocu-trial`。接收结束后主机临时传输端口已关闭。候选版本 `k3-rv64-e007ab0d-4520a4f8` 已导入私有 `managed/releases` 目录，`managed/current` 未创建。候选包 SHA-256：`dbd012876d0d39e688c0085ca1a9069c02f48f1cf96327f9a56ebf53543d2ab9`；工具包 SHA-256：`f1fefd099a50cc28e6ae98e94ac5ea00c4578d0f1d88243e1d9edc52d3f705d5`。
- 用实际板端库重复静态检查：21 个库的导出符号集合一致，745 个必需符号均可解析，其中 178 个按版本索引绑定到对应的库。开启 `LD_BIND_NOW=1` 后，在无网络、无桌面、临时低权限的服务中分别运行两个候选程序的 `--version`，退出码均为 0；labwc 显示 XWayland、NLS、SVG 和 libsfdo 均启用，OCU 显示 `1.1.6`。首次尝试挂载整个版本目录受其 `0700` 权限阻挡，改为向服务只读挂载两个单独的二进制后通过；目录权限未放宽。
- 预检后系统 labwc 摘要仍为 `a6af82c414978ebcb7468ec0e933497bc587dd496f94e6b12e2f6898bf932c0c`。未切换登录会话，未修改 SDDM 配置，未重启，未抓图或投递输入。

## 下一步的门槛

先固定原 SDDM 配置的备份和不依赖候选合成器的恢复路径。用专用非 root 测试账号和隔离配置启动候选会话；不能把原初始化账号当成评测账号。先验证板端私有无头 MCP 会话，再验证实际 LXQt 启动、重启和恢复。`--version` 和即时符号绑定检查不覆盖 wlroots 结构布局、GPU、Wayland 或真实登录。板端未发现 `tesseract` 和 `python3-openpyxl`，评测依赖和 HID/截图接收方审计需在正式试次前就绪。
