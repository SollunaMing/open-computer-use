# K3DEB1-1 候选 LXQt 会话生命周期验证（U-K3-01）

本轮接续[原系统重启验证](k3-board-baseline-reboot-20261214.md)，在同一次引导中运行。机器身份、系统 labwc、原配置归档和测试账号的候选版本摘要均已复核。物理 seat0 保持 `initer` 自动登录会话，现有 eDP、DP 接口状态均为 `disconnected`。

## 原生试验

- `k3ocutest` 使用全新私有 HOME、XDG 目录及 D-Bus 会话，不继承原桌面的显示、总线或辅助功能地址。候选 labwc 以 pixman/headless 后端运行，并通过 `-S /usr/bin/lxqt-session` 启动板载 LXQt 2.2.0。
- 通过进程父子关系、实际可执行路径和私有 Wayland/D-Bus 环境，核实了 `lxqt-session` 是候选 labwc 的子进程。LXQt、labwc、OCU 并行存活至少 3 秒，私有 MCP `initialize` 和 `tools/list` 通过。未提供键盘通道，未请求图像或输入。
- 结束已核实的 LXQt 子进程后，labwc 退出码为 0，并移除了私有 Wayland 套接字和窗口快照。关闭 OCU 标准输入后也正常退出。之后再次检查，测试账号没有存活进程，原 SDDM 会话仍活跃，备份比对无差异，SSH 和网络仍在运行。

## 未覆盖与后续

无头试验出现文档 Portal 的 FUSE 挂载拒绝、部分 GTK Portal 无显示及 PipeWire 屏幕共享初始化失败。测试没有调用这些功能，也没有回退到整屏采集；不能据此判定真实登录会话中的 Portal 能力。试验只验证会话进程、MCP 连接和退出联动，未验证面板和应用窗口在物理座席上的呈现。实际登录切换前仍需验证独立于候选进程的回退机制。正式试次为 0/30。
