# K3 LXQt：安装和维护

适用于已安装 SDDM、LXQt Wayland、系统 labwc 和 wlroots 0.19 的 K3 riscv64。二进制为原生 Wayland，不提供 XWayland。包只新增会话，不替换默认桌面或设置自动登录。若系统已启用自动登录，请先正常注销，再从 SDDM 选会话。

## 安装与恢复

先在包目录核验 `sha256sum -c SHA256SUMS`，再执行：

```sh
sudo apt install ./k3-ocu-lxqt_1.1.6+k3.7~m3.33_riscv64.deb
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

## M3 开发分支：受控操作

`feat/k3-m3` 使用配套合成器，版本由打包脚本固定。以下工具不属于 M2 的 `1.1.6+k3.6`。使用受信任宿主构造 `ControlledWindow`，传入启动的应用 PID、当前合成器 PID 和精确视图 ID。宿主调用 `step`；决策函数只返回动作，不能指定应用或凭证：

```python
window.step(lambda png: {'tool': 'scroll', 'x': 200, 'y': 180, 'direction': 'down', 'steps': 2})
# 另一次独立决策，已确认目标编辑框处于输入状态时才提交：
window.step(lambda png: {'tool': 'commit_text', 'text': '合成样例 K3'})
```

受控 `scroll` 使用窗口图片像素和 1–8 个滚轮刻度，不接受普通模式的元素索引和页数。`commit_text` 是独立的 Wayland text-input-v3 提交，要求当前输入法与唯一启用的编辑器可用，不使用剪贴板、不更改键盘布局。传入 1–1024 字节可打印 UTF-8 文本，不允许换行、控制符和替换字符。不能把窗口级绑定理解成控件级授权，密码或敏感输入不得使用。缺少协议支持、焦点不符或正在组词时必须停止。

`queued` 只表示请求已投递。必须独立观察结果；未确认投递时不要重试。对隔离测试用户可将上文的订单验证宿主换为随包的 `scroll-client.py`，单独启用即可。每次只配置一个宿主。

中文试验使用随包的 `text-client.py` 作为唯一宿主，保留包中的 `scroll-client.py` 供其加载。需要 `gdbus`、fcitx5、LibreOffice GTK3、Chromium 和 Pillow。默认依次启动两个临时应用配置，结果日志应同时出现 `Chromium Wayland IME text committed`、`Calc GTK3 Wayland IME text verified by EXACT formula` 和 `text client completed`。该验证不保存试验工作簿。

`place_window` 仅用于已聚焦的浮动窗口，`x,y` 为内容左上角在合成器布局中的逻辑坐标（不是截图内像素），`width,height` 为内容尺寸。边框须全部留在当前输出的可用区域内；不隐式激活其他窗口，不解除最大化或平铺。必须重新观察几何和图像才能确认客户端已接受新尺寸。`window-client.py` 是双 Chromium 合成验证宿主，需足够宽的显示区域（建议 1280×720 或以上），不要用于个人浏览器配置。

跨窗口复制使用 `drag_between(source, target, decide)`，不扩展单窗 `drag` 的权限。宿主绑定同一会话的两个不同进程和窗口，分别按各自图像坐标决策；先重新观察并以 `prepare_drop` 保留非激活目标，再重观察聚焦源。仅当两张新图分别与决策图逐字节匹配时才提交。只能在授权的隔离会话中使用，勿同时操作物理输入设备。需要源内沿目标水平方向至少 24 像素的起拖空间。进入目标前严格校验提交序号；m3.21 进入后若目标重绘，须同一窗口完整逻辑像素与进入前一致，且仍在原截止时间内。应用接收效果须另验，不重放未知投递。

用随包 `drop-client.py` 作为私有宿主，保留同目录其他三个宿主供加载。此例用双 Chromium 窗口验证 `text/plain` 随机值复制，成功标记 `PASS: drop client completed`。不代表支持文件移动、同进程多窗或所有数据格式。

## 语义复制与同名取消 m3.33

仅在授权独占的隔离会话使用，依赖下文 m3.21 的测试组件、Pillow 和支持按应用注册事件的 AT-SPI 总线。将随包 `file-client.py` 安装为私有 `client`，保留 `semantic.py` 等随包依赖。旧版本的测试场景请使用相应旧包。

先验证普通同名输入前拒绝，再用专用临时同名样例触发默认样式冲突框。按接收进程的 AT-SPI 事件找到唯一菜单，校验英文 Copy here、分隔线、Cancel 的结构、状态和局部边界，与指定窗口的单一弹窗尺寸交叉核验。冲突时只点活动模态框内的 Cancel，不点进度框。检查两个对话框消失、两份原件身份及字节不变、无额外文件。随后新进程使用 Windows 样式向空目录复制并复核。成功标记 `PASS: semantic copy and cancellation completed`。

无全局输入和自动重放。语义不明、窗口变化、观察过期或响应未知均停止。仅验证指定英文 Qt 环境，非任意应用、语言或主题支持；同名样例的只读权限不是抵抗同用户替换的安全边界。不要用于真实文件。见[实测记录](histories/2026-12/20261216-1620-k3-semantic-drop.md)。

## 目录树与拒绝路径 m3.24

OCU `feat/k3-tree-drop`，合成器沿用 m3.21。依照下文隔离条件和安装步骤，将 `smoke-client.py` 换为本版 `file-client.py` 安装为私有 `client`，仅使用空白合成测试环境。每次登录先在私有目录创建同名哨兵并验证输入前拒绝，随后经 GTK3 拖放一个目录到 PCManFM-Qt 2.3，等待 2.1 秒后双窗重观察，仅匹配已审核的英文菜单才确认。核验根目录、空目录、隐藏文件、说明文本和嵌套二进制文件，应用退出后再验一次。

最后另起 PCManFM-Qt 进程设置 `QT_STYLE_OVERRIDE=Windows`，拖入单文件，仅请求只读菜单图像，要求与基准不同、无确认、无副本。系统主题不变。若样式不可用、菜单没有差异、菜单不唯一或发生意外复制，不能判通过。最终标记 `PASS: tree and refusal checks completed`。不代表能自动处理冲突弹窗、跨主题点击、递归链接或任意目录；仅合成数据。旧的单文件与三文件矩阵须使用下述旧版宿主，不是本版默认流程。

## 单文件与三文件复制 m3.23

OCU `feat/k3-multi-drop`，配套合成器仍为下述 m3.21 版本。安装与隔离条件不变。将上文安装命令的 `smoke-client.py` 改为 `file-client.py`，保留包内其余脚本。需可容纳两个浮动窗口及其装饰的工作区；目标内容框依次为 (590,120,600,420)、(590,64,600,310)，第二次避开上一次指针落点。窗口无法按要求放置即停止。每次登录依次执行两批，均为独立应用进程、临时配置、空目录、随机数据和 2.1 秒决策等待。首批单个中文文本；次批用一次原生拖放传送三项，含两个等长随机文本和一个含 NUL 的二进制文件，名称覆盖空格、中文、#、% 和 +。源端按 URI 分别编码，libfm 列表以 CRLF 分隔。

须在 `result.log` 看到所有副本校验和 `PASS: both batches completed`。`incoming` 和 `outgoing` 是目录项数，不单独作为验收结论。样例退出后临时数据自动清理。仅覆盖该双批次、私有总线和已审核菜单，不代表任意数量、目录树、重名冲突、跨设备或其他桌面主题。任一异常终止，不重放。

## 文件复制基线 m3.21

双仓 `feat/k3-file-drop`，固定合成器 `6b51cfbad474435ec91f461d4ca41c31d798d1fa`。仅在授权独占的隔离会话使用。需 GTK3、Python GI、PCManFM-Qt 2.3、dbus-daemon 和 gdbus。按原宿主方式，将 `/usr/share/doc/k3-ocu-lxqt/file-client.py` 复制到隔离用户私有配置目录作为宿主，确保没有旧 result.log 和 events.log；不要在普通桌面运行。用 `python3 -IB packaging/k3/test_file_drop.py` 可无显示离线验证拒绝条件。

样例创建单个随机内容中文文件，GTK3 提供 `libfm/files` 和 `text/uri-list`，PCManFM-Qt 在私有总线打开空目录。决策等待 2.1 秒后双窗重观察。`drag_between` 新参数 `focus_destination=true` 显式请求接受后聚焦同工作区目标并同步落点，不抬窗；默认仍用 LBX1。原生 COPY 回执不证明复制。仅针对已核验的 180×83 英文菜单全 PNG 摘要，使用唯一直接弹窗的一次性凭证点 Copy here。主题、字体、语言、缩放或渲染差异均可能拒绝；不要盲换摘要。无通用菜单识别、移动、链接、多文件或跨设备保证。投递未知不重放。源身份不变、独立副本和目录项在应用退出前后均须通过校验。

## 源码基线与 CI

M3 候选版使用两个 `feat/k3-m3` 分支。固定 OCU `b564e3cb2d21e9560a5db41e9b28c8af7977351c`、合成器 `6f7d84c0cdcadda87fef067429f4cfe71023e0ef`，可选历史复算使用 OSWorld-V2 `maint/k3-lxqt` 的 `2e8f9a534561851bae4c3458fd1fef83d95c3b66`。不要以未提交工作区代替基线。合成器源码与构建脚本需从有权限的配套仓库或随包源码获取。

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

旧验收包单独固定历史二进制，不要替换为这里的新版。历史 30/30 不等于新版复跑 30 次。M3 为实体屏分项验证，见 [测试矩阵](histories/2026-12/20261216-1137-k3-m3.md)，不包含独立目视检查、实体键鼠或所有应用的全面回归。
