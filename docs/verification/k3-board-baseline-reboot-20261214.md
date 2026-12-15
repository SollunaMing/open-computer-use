# K3DEB1-1 原系统重启验证（U-K3-01）

## 预检与重启

- 复核[原会话备份](k3-board-headless-20261214.md)、系统 labwc 摘要和独立候选目录。原 SDDM 配置未改，系统暂存区的 `managed/current` 不存在；仅专用测试账号的独立 `state/current` 指向候选版。
- 重启前，有线连接 `end0` 处于已连接状态并启用自动连接；SSH 套接字、NetworkManager、SDDM 均已启用并运行。logind 未报告阻止关机的抑制器。只有已知账号的会话；初始化程序没有子进程，且未发现正在运行的安装或分区命令。
- 首次请求使用严格的 `--check-inhibitors=yes`，系统因 `initer` 仍登录而拒绝重启。再次核实会话、抑制器和安装进程后，使用 root 的普通重启流程（`--check-inhibitors=auto`），未强制断电或终止桌面进程。

## 结果

- 启动 ID 的 SHA-256 前缀从 原始启动 变为 基线启动，板卡身份摘要不变，确认是指定板重新启动。主机观测到 SSH 暂不可用，约 25 秒后重新收到 SSH 握手；随后认证登录成功。该间隔是观测时间，不是精确引导耗时。
- SDDM 自动登录回到 `initer` 的活跃 Wayland 初始化会话，原系统 labwc 已运行，未见 `lxqt-session`。系统程序 SHA-256 仍为 `a6af82c414978ebcb7468ec0e933497bc587dd496f94e6b12e2f6898bf932c0c`。重启后，原配置继续通过归档逐项比对。
- 将已核验归档解包到 root 专属的 `/var/lib/k3-ocu-trial/restore-rehearsal-baseline`。恢复副本通过 `tar --compare`，其中的 labwc 摘要与原系统相同。未向系统路径写入恢复文件。SSH、网络和 SDDM 仍处于运行状态。

## 后续门槛

验证了原系统的重启与 SSH 恢复，但没有实际使用串口，不能保证网络故障时可从串口恢复。SSH 套接字不依赖 SDDM。板载 `startlxqtwayland` 在 labwc 路径使用 `-S lxqt-session`；下一步应在专用非 root 会话中保留这类生命周期联动，并通过独立于候选进程的恢复机制确保可撤销试用，保留原初始化入口。

本轮未启用候选桌面，未截图或发送输入，未验证候选版本在实际 SDDM/LXQt 会话中的重启和回滚。正式试次仍为 0/30。
