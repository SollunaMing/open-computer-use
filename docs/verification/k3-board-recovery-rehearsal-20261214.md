# K3DEB1-1 独立回退演练（U-K3-01）

本轮接续[板端 LXQt 无头试验](k3-board-lxqt-headless-20261214.md)，没有切换原 SDDM 会话。

## 回退工具

[linux-labwc-rollback-dropin.py](../../scripts/linux-labwc-rollback-dropin.py) 只移除指定可信目录内、名称为 `95-k3-ocu-trial.conf` 且 SHA-256 等于本次试用预先记录值的普通文件。文件不存在时可重复调用。符号链接、硬链接、无可信所有权的路径、内容不匹配或核验期间被替换的文件会被拒绝。操作只涉及这一项配置；工具不修改原会话文件，不重新加载 systemd，也不重启 SDDM。调用方不得同时在回退目录写配置。

离线验证：`python3 -I -B scripts/tests/linux-labwc-rollback-dropin-test.py -v`，5 项通过。工具 SHA-256：`8c87f11f7c3a301f0126e57feb9603fb7eecf398f36a1b9170c7a26ee463633f`。

## 板端验收证据

在 `/var/lib/k3-ocu-trial/recovery-rehearsal-23` 的 root 专用目录中核验并运行工具。在发布临时试用文件前，先启用 PID 1 管理的单次计时器。随后让独立的候选替身服务以状态码 1 退出：此时试用文件仍在。计时器稍后触发服务，日志确认 `Trial override removed`；再次执行返回 `Trial override already absent`。主机临时传输端口在发送完毕后关闭。

原配置按归档逐项比对无差异；模拟的原配置摘要也保持不变。SDDM 的主进程 PID 未改变，SSH、网络和 SDDM 均仍在运行。没有截图或发送输入。

## 后续门槛

本轮验证了候选失败后由独立计时器撤销单个试用文件的机制，不代表真实登录下的回退已经通过。正式试用前还需验证临时启动配置撤销后如何让 SDDM 重新采用原入口，并验证候选活跃时的退出与恢复。试用配置须避免在重启后残留；不能仅依赖会在重启时消失的临时计时器撤销持久配置。正式试次仍为 0/30。
