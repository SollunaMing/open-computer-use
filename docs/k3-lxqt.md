# K3 LXQt：安装和维护

适用于已安装 SDDM、LXQt Wayland、系统 labwc 和 wlroots 0.19 的 K3 riscv64。二进制为原生 Wayland，不提供 XWayland。包只新增会话，不替换默认桌面或设置自动登录。若系统已启用自动登录，请先正常注销，再从 SDDM 选会话。

## 安装与恢复

先在包目录核验 `sha256sum -c SHA256SUMS`，再执行：

```sh
sudo apt install ./k3-ocu-lxqt_1.1.6+k3.6_riscv64.deb
dpkg -V k3-ocu-lxqt
```

选择 **LXQt (K3 OCU)**。默认没有 MCP 客户端，不建立控制通道。升级请先登出该会话，从其他会话或终端安装新版，再重新登录。回退时选择原会话，执行 `sudo apt purge k3-ocu-lxqt`。这不会清除用户目录；应同时停用自己配置的客户端，避免重装后再次运行。无须改系统 labwc、SDDM 或用户 shell。

## 在专用测试用户下验证 MCP

需要 `/usr/bin/chromium`、`python3-pil` 和原生 Wayland。仅在获准操作的隔离桌面、没有其他客户端时运行下列命令；示例会在下次登录自动启动一次合成订单窗口并经 MCP 点击。使用新目录，已有配置不覆盖。

```sh
set -eu
dir="${XDG_CONFIG_HOME:-$HOME/.config}/k3-ocu"
mkdir -p "$(dirname "$dir")"
mkdir -m700 "$dir"
install -m600 /usr/share/doc/k3-ocu-lxqt/linux-labwc-mcp-smoke.py "$dir/"
install -m700 /usr/share/doc/k3-ocu-lxqt/smoke-client.py "$dir/client"
```

重新登录上述会话。`result.log` 需同时有 `confirmed once` 和 `session client completed`。日志排他创建，重测前先归档。测试后将 `client` 改名为 `client.disabled`，不要默认启用测试客户端。用户目录由同一 UID 控制，不能防御不可信的同 UID 程序。

自定义客户端采用**宿主读写已连接的 stdio**，不监听网络，不是重复启动独立 OCU 的通用 MCP Server 配置。将可信的可执行宿主装为上述 `client`，目录及文件均为当前用户拥有的 0700，路径不含符号链接。用 stdout 发每行一个 JSON-RPC 请求、stdin 收响应、stderr 写诊断，握手后调用 `tools/list`。`OCU_COMPOSITOR_PID` 指明当前合成器；宿主用自己启动的应用 PID、精确视图 ID 和 `observe_window` 绑定，再用 `reobserve_window` 换取凭证。投递状态不明时停止。宿主退出会关闭通道，桌面继续运行；重新登录才重新授权。禁止将应用日志写进协议流。

## 源码基线与 CI

使用三个仓库的 `maint/k3-lxqt` 分支。构建包时 OCU 源码为 `d3939424e6053b5b66b9c707ca7228fd57621d6a`（后续 CI 和说明不改变包内容），合成器为 `b05849d917c09b252a216a5d53865d55106dcb4f`，评测基线为 `66c800650acddb89365037ee858e3b1bb292f62e`。不要以未提交工作区代替基线。合成器源码与构建脚本需从有权限的配套仓库或随包源码获取。

准备 Go ≥1.25、Python ≥3.11、dpkg-dev、binutils、Bash、Git 和配套合成器 `scripts/ci/k3-native-deps.txt` 中的开发依赖。原生构建需支持对应 ABI 的 riscv64 系统。交叉构建额外传绝对路径的 Meson cross file，工具链和 sysroot 须匹配板卡；不随包分发系统 SDK。输出目录请在三个仓库之外，放在磁盘。首次 Go 构建需下载 go.sum 所锁定模块或准备好缓存。

```sh
# 三个同级仓库，在 open-computer-use 根目录运行。指定磁盘上的私有临时目录。
export TMPDIR="$HOME/.cache/k3-build"
mkdir -p -m700 "$TMPDIR"
export TMP="$TMPDIR" TEMP="$TMPDIR"
sh packaging/k3/ci.sh ../OSWorld-V2
sh packaging/k3/build.sh ../computer-usable-labwc "$TMPDIR/out" # 交叉构建追加 cross file
(cd ../OSWorld-V2 && bash scripts/tools/run_k3_offline_ci.sh)
```

GitHub Actions 模板为 `packaging/k3/k3-ci.yml`，启用时复制到 `.github/workflows/`。跨仓报告复算需要向 CI 脚本传入评测仓库路径。

旧验收包单独固定历史二进制，不要替换为这里的新版。历史 30/30 不等于新版复跑 30 次。此版本验证的是实体屏登录和受控 MCP 冒烟，不包含独立显示器目视检查、实体键鼠、通用输入法或其他应用的全面回归。
