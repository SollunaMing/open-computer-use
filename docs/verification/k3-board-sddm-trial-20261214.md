# K3DEB1-1 真实 SDDM 试用与自动回退（U-K3-01）

接续[独立回退演练](k3-board-recovery-rehearsal-20261214.md)。本次在已获独占和操作授权的 K3DEB1-1 上，实际切换 SDDM 登录；显示输出为私有虚拟输出，未使用物理显示器。

## 试用范围

- 启动前核验板卡、原 SDDM 自动登录状态、原配置归档、候选 labwc 和回退工具的摘要。复制并修改的 SDDM 初始化配置和独立试用会话入口都留在 `/run`。用 systemd 临时覆盖将试用配置只读挂载给 SDDM；未覆盖磁盘上的原配置、原会话入口或系统 labwc。
- 发布临时覆盖前，先启动 PID 1 管理的 48 秒单次计时器。回退服务仅在专用覆盖文件与预先记录的 SHA-256 相符时移除该文件，然后执行 `systemctl daemon-reload` 和 `systemctl restart --no-block sddm.service`。计时器在试用账号和候选合成器之外运行。

## 结果

- SDDM 为非 root 账号 `k3ocutest` 创建了 `seat0` 上处于活跃状态的 Wayland 会话。核实进程实际运行已固定的候选 labwc 和板载 `lxqt-session`。候选 labwc 使用 headless/pixman 虚拟输出；不是 DRM 或显示器验收。
- 计时器日志确认 `Trial override removed`，随后请求重新启动 SDDM。原 `initer` Wayland 会话恢复为活跃状态；SDDM 已不再加载试用覆盖，测试账号没有存活进程。原配置继续通过归档逐项比对，SSH、NetworkManager 和 SDDM 均保持可用。试用输入文件仍位于 `/run`，不再被 SDDM 引用，随重启清除。

本轮未在试用会话中启动 OCU、截图或发送输入。已证明实际登录切换和定时回退，但尚未验证候选版重启、再次部署或正式应用任务。正式试次仍为 0/30。下一步是接通试用会话里的私有 MCP 通道，并只对获准的隔离测试窗口验证输入和截图。
