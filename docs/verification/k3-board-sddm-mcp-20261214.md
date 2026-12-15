# K3DEB1-1 实际 SDDM 会话中的私有 MCP（U-K3-01）

接续[实机登录与回退验证](k3-board-sddm-trial-20261214.md)。在同一次板卡引导中，以第二个 `/run` 专用试用入口启动专用非 root 账号的 `seat0` 会话。显示仍为 headless/pixman 虚拟输出。

## 已验证

- [启动器](../../scripts/linux-labwc-session.py) 新增显式 `--lxqt-session`：候选 labwc 通过 `-S /usr/bin/lxqt-session` 管理板载 LXQt。未传该开关的调用方式不变。原有套接字对端 PID/UID 核验仍用于定位候选合成器，MCP 仍使用私有文件描述符和标准输入输出。
- [SDDM 探针](../../scripts/linux-labwc-sddm-probe.py) 只执行 `initialize`、初始化通知和 `tools/list`，不打开网络监听。核实了 `observe_window`、`reobserve_window`、`click` 和 `drag` 存在，但没有委托键盘，未调用截图或输入工具。
- 板端核实了 `k3ocutest` 的活跃 SDDM Wayland 会话，以及探针、启动器、候选 labwc、候选 OCU、板载 LXQt 的进程关系和实际可执行文件。仅在会话活跃且指向固定程序时采信探针结果。
- 本地启动器 4 项检查通过；一次性启动保护测试 11 项通过、1 项需显式提供原生程序而跳过。板端脚本按摘要传输，临时主机传输端口已关闭。首次试用预检将无进程时 `ps` 的返回值误判为错误，未改动 SDDM；修正后完成试用。

## 恢复与待办

48 秒独立计时器移除了 SDDM 临时覆盖，原 `initer` Wayland 会话恢复。首次清理检查未通过：候选 OCU、labwc 和 LXQt 已退出，但试用账号还有处于关闭中的登录会话和用户服务（systemd、D-Bus 及音频）。随后只清理了专用 UID 994 的会话和剩余服务；最终无存活进程，原活跃会话不变，原归档逐项比对通过，SSH、网络和 SDDM 均可用。

下一轮需在回退流程中加入专用账号清理及其退出校验，再验证获准应用窗口。尚未验证真实会话中的窗口截图、输入、候选重启及重新部署。正式试次 0/30。
