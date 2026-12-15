# K3DEB1-1 Chromium 收藏与私有辅助功能（U-K3-01）

接续[Chromium 收藏预检](k3-board-bookmark-preflight-20261214.md)。三次均为实际 SDDM 登录的专用 LXQt/Wayland 会话中的诊断，使用虚拟输出、未改动原公开样例及其判分器、保留 Chromium 沙箱。本轮不计入正式试次。

1. `bookmark-diagnostic-38` 用 OCU `47043cc0` 复现五次 `verification_failed`；未读取图像、未发送收藏按键。
2. `bookmark-diagnostic-38b` 用阶段诊断版 `c885d3de` 将同样五次失败定位为 `app_resolution_failed`，未进入像素读取。该 OCU 的 SHA-256 为 `c885d3de542c79eb282c01f16c2a933ce4e90e47e1ffa54c6e46ee080d80fb58`。在专用一次性总线中确认 `org.a11y.Status.IsEnabled` 和 `ScreenReaderEnabled` 启动时均为 `false`。在 `GSETTINGS_BACKEND=memory` 下仅启用 `IsEnabled`；销毁总线后新建，状态重新为 `false`，未持久化。
3. `bookmark-diagnostic-38c` 沿用 `c885d3de`，由[书签夹具](../../scripts/tests/labwc_bookmark_fixture.py) 在启动浏览器前仅在私有内存设置总线开启并核验 `IsEnabled`。窗口解析和像素读取成功，`Ctrl+D` 经定向 MCP 执行。独立审计有 4 次截图读取、1 次输入，错投 0、无关截图 0；保留 1 次只读重新观察拒绝。MCP 调用耗时为 `89,36,52,37,149` 毫秒。书签栏新增 0 项，“其他书签”新增 1 项，固定判分器返回 `bookmark_mismatch`。

每次定时回退均恢复 `initer` 原登录、清理测试进程、选择器切回原候选版，系统配置与归档逐项相同。三个临时传输端口已关闭。本地 Go 诊断/窗口绑定相关测试和 Python 书签夹具 5 项测试通过。

**下一步**：在原始书签配置下，通过同一绑定浏览器窗口选择书签栏目的地或在浏览器 UI 中移入书签栏，复用冻结判分器。不能通过预改最近使用目录、代写书签文件或放宽焦点和截图校验取得通过。正式累计仍为 3/30，均为三目录复制。
