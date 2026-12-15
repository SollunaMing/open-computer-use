# K3DEB1-1 原会话备份与板端无头验证（U-K3-01）

沿用[已确认的验收范围](k3-board-preflight-20261214.md)：独占板卡，使用 10 项公开适配任务。截图和输入仍仅限三个获准应用的隔离窗口。

## 原会话保护

- 板端私有备份位于 `/var/lib/k3-ocu-trial/original-session/original.tar`，持久 ext4，目录权限 `0700`。备份包含系统 labwc、存在的 SDDM 配置及 Wayland 会话入口。`tar --compare` 验证时，备份与板卡上的原件一致。
- 归档 SHA-256 为 `207ff67bbd1328e0a819ef5bf4859a3d68a9e697020a6a20e16ff9fbdcac3a11`。归档内系统 labwc 的 SHA-256 为 `a6af82c414978ebcb7468ec0e933497bc587dd496f94e6b12e2f6898bf932c0c`，与前次只读采集一致。
- 备份和验证结束后，原 SDDM、NetworkManager 和 `ssh.socket` 仍运行；另开 SSH 登录检查通过。未验证重启后 SSH 重连或独立串口访问。此备份不等同于恢复演练或系统镜像。

## 原生无头会话

- 新建 `/usr/sbin/nologin` 的专用系统账号 `k3ocutest`，不接触原初始化账号。启动工具置于 root 所有的只读脚本目录。选择器首次因版本根目录由 root 持有而拒绝；修正为在账号专属 `state` 子目录选择候选，外层目录和脚本所有权不变。只改变测试目录中的 `current`，系统入口和原暂存目录的选择器不动。
- 在新建的私有 D-Bus、Wayland 和 pixman 无头会话，以该非 root 账号原生运行 RISC-V 候选 labwc 和 OCU。`initialize` 与 `tools/list` 成功。工具列表包含 `observe_window`、`reobserve_window`、`click`、`drag`；未委托键盘通道。会话的窗口快照为空，没有截取任何图像或调用输入工具。
- MCP 标准输入关闭后，启动器退出码为 0，Wayland 套接字及窗口快照均已清理。会话结束后再次比对原备份和系统 labwc，均未发现变化。

## 仍需验证

实际 LXQt 登录、应用窗口能力、重启、回滚及重新部署均未开始。改变 SDDM 前，先验证能在候选进程不可用时独立撤销试用配置的恢复路径，并验证专用账号对应的 LXQt 会话。当前正式试次仍为 0/30。
