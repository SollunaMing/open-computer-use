# U-K3-01: re-observation after slow inference

## K3 候选重启和回退

- 新增独立回退单元渲染器与本地验证。实机部署同一摘要固定的候选，验证跨重启的新 MCP 回执和自动回退，再重新部署并核验原桌面恢复。持久试验单元已经清理，详见[验证结果](../../verification/k3-board-candidate-boot-20261215.md)。
- 离线包固定已验证的二进制配对、冻结判分器、30 条逐次记录和复跑入口。已从解包目录在板上启动独立的真实模型文件夹试次，验证落盘、回退及结果采集，详见[交付复跑](../../verification/k3-board-kit-replay-20261215.md)。

## Calc 导出窗口诊断

- 冻结 `export` 样例在隔离配置中只绑定 Shift+F12 到 `.uno:ExportTo`，通过唯一受控观察的原 Calc 文档开启系统导出对话框。
- 新增 `inspect_export_dialog`，只遍历有界的当前活动对话框 AX 子树，返回固定 HTML 筛选及保存/取消控件的计数，不返回控件名称、文本、图像或索引。窗口来源由独立板端探针核验为 Calc 进程、同一合成器及精确父视图。
- 板端随后在 Calc「另存为」的绑定弹出面上定向选择并读回 `HTML Document (Calc)`。MCP 唯一定位文件名字段并核验焦点，通过绑定键盘通道逐键输入新 HTML 文件的绝对路径，读回 `absolute_match`。下划线和大写字母需要显式 Shift；投递不明时停止。未提交保存或启动 Chromium；源摘要不变，未生成 HTML。弹出面绑定、目标核验、时延及独立回退证据见 [K3 导出诊断](../../verification/k3-board-export-preflight-20261215.md)。

## Chromium 书签添加菜单预检

- 从精确绑定的管理器文档读回固定控件。实机已定位 `Organize`，但尺寸校验拒绝坐标点击。后续实现有上限的键盘导航，核验唯一按钮焦点后才打开菜单。未创建书签或文件夹；详见[预检证据](../../verification/k3-board-bookmark-controls-preflight-20261215.md)。
- 后续实机已通过 MCP 创建并保存书签栏内的空 `Favorites` 文件夹，三个独立正式槽位均通过冻结判分，见[文件夹正式结果](../../verification/k3-board-folder-formal-series-20261215.md)。模型中继仅可选择已核验的添加动作，候选画面变化时停止。
- 普通书签复用绑定菜单与保存流程。先只读核验当前订单页，再确认书签栏为目标。提交前精确核对名称和隔离样例 URL，并确认唯一保存按钮获得焦点。工具只返回匹配标志，不返回实际字段内容。此适配尚未计入正式成绩。

## 照片复制模型适配

- 从绑定的 PCManFM-Qt 图像核验候选文件名。模型逐层选择复制项和子目录，执行前从新图像重新定位，最终交由冻结判分器核对目录与文件字节。保留 `.jpeg` 和 `.jpg.txt` 干扰项，避免执行器代替模型完成扩展名判断。
- 专用中继校验请求和结果，日志只保留样例名称、动作选项和时延。文件管理器只操作隔离工作区，所有点击、复制、导航与粘贴均走定向 MCP。固定步骤的板端结果见[照片复制诊断](../../verification/k3-board-photos-preflight-20261215.md)。

- Keep the two-second input lifetime. Add `reobserve_window` only to the
  controlled Linux MCP tool list; require the last unused observation, the
  same target and an identical fresh image. Do not return a second image or
  replay input. See [the session guide](../../linux-labwc-release.md).
- Added synthetic service regressions for replacement, changed pixels,
  expiry during recapture, discarded indexes and uncertain delivery. The
  optional `--reobserve` integration case checks the actual button count.
- In a clean Linux module copy, `go test -count=1 ./...`, `go vet ./...`,
  targeted labwc race tests and a static linux/riscv64 build passed. Short
  disk-backed temporary paths were required by the Unix socket fixtures.
  Headless integration and real desktop acceptance are separate checks.

## Client and isolated GTK verification

- The [serial MCP client](../../../scripts/labwc_mcp_client.py) keeps the PID
  and observation IDs outside the model decision. It measures model and tool
  calls separately. A changed frame requires another decision. An uncertain
  acknowledgement stops the trial without repeating the input.
- `python3 -B scripts/tests/linux-labwc-client-test.py` passed all 10 tests,
  including a simulated 4.2 s decision, malformed replies and lost input ACK.
- A local x86-64 headless build of labwc `8f80cff` with wlroots 0.19.2 and
  XWayland support enabled passed the launcher smoke with native GTK 3,
  `--reobserve --drag --keyboard --text` and `--wlr-randr` (1.25x/90 degrees).
  A 2.1 s synthetic decision produced exactly one extra click. A same-size
  repaint visibly changed the sampled center pixel without dispatching the
  stale click. Taking focus in a second fixture stopped the client before
  `press_key`. Event counts, Unicode read-back and shutdown checks passed.
- The test's private D-Bus launch now propagates the caller's temporary
  directory settings. Keep the module in `scripts/` beside `scripts/tests/`.
  A build with XWayland disabled failed on the existing `unmanaged_tree`
  reference in the compositor's workspace code. No compositor sources changed.
- This verifies a synthetic single-window decision callback, not a production
  model, multi-document targeting, target-board deployment or a benchmark run.

## Initial window selection

- `observe_window` now checks the trusted application PID, compositor PID and
  native view ID before asking for pixels. The serial visual client requires
  this tool, never falls back to an app-only capture, and keeps selectors out
  of the model callback. Disable action read-back for this opt-in path. The
  existing unpinned tools remain available to trusted callers, so do not give
  the model direct access to the session.
- The first isolated labwc window exposed a boundary error: its creation ID
  was zero. An explicit zero is valid, but a missing ID, a null ID or a null
  view cannot stand in for it. Tests also cover IDs beyond exact JSON float
  precision and both process identity checks.
- Full Linux Go tests, `go vet ./...`, labwc race checks, 12 Python client
  tests and the static linux/riscv64 build passed. The native x86-64 GTK
  launcher smoke with `--reobserve --drag --keyboard --text` and the scaled,
  rotated output rejected wrong selectors and a pair of simultaneously mapped
  same-title windows in one process without returning an image or ID. These
  are synthetic checks, not an independent audit of a real desktop session.

## Browser compatibility on the isolated x86-64 host

- Added a pinned, read-only image check to the visual client. All 13 client
  tests passed, including refusal of reads after an unconfirmed input.
- Native Chrome app mode with software rendering passed at default scale and
  1.25x/90 degrees. After a synthetic decision over two seconds, one click
  changed the local order counter to one and the button from blue to green.
  A separate cached Chromium binary exited before mapping a window because
  its sandbox was unavailable; sandboxing was not disabled.
- The normal and maximized browser windows did not yield verified pixels.
  A full-screen window on the same **private headless** display worked. No
  output screenshot or global input fallback was used. `Ctrl+D` saved the
  correct URL in Other Bookmarks with an empty or tied-timestamp profile.
  The dedicated shortcut smoke marks the bar as recently used and checks
  that the new URL and the original Start bookmark both persist on the bar.
  The separate public task's setup and scorer were not modified. No board,
  real model or official task result is implied by this smoke.

## Ordinary browser window and inset geometry

The original host compositor rejected all 19 pinned reads in a normal Chrome
window. The synthetic window used an 800x600 SHM buffer with XDG geometry
768x558 at (16,10). The updated compositor reads the verified interior only.
The smoke now checks the current logical size, window identity, actual click
position and confirmed state. It never adds a client-side border correction.

On the isolated x86-64 host, `--browser-windowed --browser-bookmark` passed
at 1x/0 degrees and 1.25x/90 degrees. Each final run had one refusal before
input, a second synthetic decision over two seconds, exactly one confirmed
order and one persisted Ctrl+D bookmark alongside Start. The separate
overlap, same-size repaint, targeted keyboard and source-crop refusal tests
passed. These runs did not exercise a real model, a maximized window, GPU
buffers or the board's LXQt session.

## Native Calc and confirmed non-delivery

Direct first-run conversion exited with status 81. The packaged launcher now
initializes only the private test profile before launching the native binary
for PID-bound interactive operations. A repaint during save also exposed a
lost distinction between a refused key and an uncertain acknowledgement.
Preserve typed stale/non-delivery information from observed actions and match
the tool, app and observation ID before accepting a new decision. The client
does not resubmit the original input. Uncertain delivery stays terminal.

The isolated x86-64 GTK 3 Calc smoke passed: the initial ODS row was `1,31,31`,
MCP changed the quantity and saved the workbook, and the original formula and
`2,31,62` were verified. A new Calc process reopened the saved file on a new
view. A separate CSV export after both processes exited confirmed the numbers.
Linux Go tests, vet, labwc race checks, 14 client tests and static amd64 and
riscv64 builds passed. This used scripted decisions and synthetic data. It
does not establish model success, board compatibility or a browser-to-Calc
transfer.

## Native browser-to-Calc clipboard transfer

The [cross-application smoke](../../linux-labwc-release.md#browser-to-calc-transfer)
uses a new synthetic quantity for each run. Unlike the earlier standalone
Calc check, it never passes the quantity to a keyboard action. The browser
confirms the selection copy, stays alive for the Wayland paste, and the Calc
fixture checks the original formula and persisted values, including after a
fresh process reopened the document. The harness controls launch order and
reopening; keyboard input is through the pinned MCP client.

Three independent x86-64 private headless runs passed with native Chrome and
GTK 3 Calc, using labwc with inset geometry and OCU with explicit stale
non-delivery reporting. No real desktop session or model endpoint was used.

| Output | Quantity | Unit price | Verified total |
| --- | ---: | ---: | ---: |
| Default, initial check | 934 | 31 | 28954 |
| Default, repeat | 870 | 31 | 26970 |
| 1.25x, rotated 90 degrees | 845 | 31 | 26195 |

All three runs stopped the selected pair on MCP EOF. The two repeats also
passed the GTK drag and Unicode checks. All 14 offline client tests passed.
These are integration results only, not K3DEB1-1 trials or agent scores.

## PCManFM-Qt native file copy

The [private file manager smoke](../../linux-labwc-release.md#optional-pcmanfm-qt-smoke)
passed with PCManFM-Qt 2.3.0 on x86-64 at default output settings and at
1.25x/90 degrees. A pinned MCP client used the same native window for inbox
selection, copy, parent navigation and paste. After exit, the source retained
its original identity and the independent destination matched the random
payload exactly. No system package or desktop setting was changed. These
scripted checks do not count toward the 30 target-board trials.

## Local model decision with OCR

The [local model smoke](../../linux-labwc-release.md#local-model-and-ocr-smoke)
used native Chrome on the private x86-64 Wayland display, local Tesseract
and `qwen2.5:0.5b`. Both decisions took longer than the two-second original
observation lifetime. Each run obtained a fresh observation and the page
confirmed exactly one click on the requested label. Times below are in ms.

| Output | Target | Chat request | Decision incl. OCR | Observe / reobserve / click |
| --- | --- | ---: | ---: | --- |
| Default | Violet | 9236 | 9461 | 35 / 22 / 107 |
| 1.25x, 90 degrees | Green | 5080 | 5403 | 83 / 30 / 112 |

The preliminary text-only `qwen3:4b` probe timed out at 55 s; it was not
used for the browser checks. Five choice-adapter tests and fourteen client
tests passed. Only the button choice used a real model; the GTK checks in
the same process still use synthetic decisions. These are not board trials.

## Three-step local model selection and native Calc transfer

Two independent private x86-64 Wayland runs of the [three-step order
scenario](../../linux-labwc-release.md#three-step-order-selection) passed.
The local model selected a button from a new OCR observation at each step.
Each of the six chat requests exceeded the original observation lifetime;
the client re-observed before sending each click. Times below are in ms.

| Output | Requested route | Chat requests | Decisions incl. OCR | Verified quantity x price |
| --- | --- | --- | --- | --- |
| Default | Violet / Green / Amber | 9481, 4431, 4948 | 9724, 4613, 5140 | 360 x 31 = 11160 |
| 1.25x, 90 degrees | Amber / Green / Violet | 8590, 4730, 4369 | 8745, 4865, 4542 | 715 x 31 = 22165 |

Each page confirmed one copy, and both workbooks preserved the formula and
matched the independent CSV check after reopening. The copy, paste and save
keys were scripted; the harness launched and reopened Calc. Nine choice
tests, fourteen client tests and seven file checks passed. No K3 desktop or
official benchmark run is included in these results.

## RISC-V archive import and selection rehearsal

The [archive importer](../../linux-labwc-release.md#import-a-pinned-risc-v-archive)
is a separate host tool added after the first candidate was archived. The
archive was left unchanged. Independently compare its digests with the build
record before use. The original release ID is `k3-rv64-e007ab0d-4520a4f8`.

| Item | SHA-256 |
| --- | --- |
| Original candidate archive | `dbd012876d0d39e688c0085ca1a9069c02f48f1cf96327f9a56ebf53543d2ab9` |
| Candidate labwc | `e007ab0d7f2b70aa980c7afa416275cdac5228ef57745f6e39bee2060aefc522` |
| Candidate OCU | `4520a4f816a4168061423421cec0efc1d818aeb954072c4f7b53cfc85a961131` |
| Comparison labwc, source 8f80cff | `219f1fc907424efbf09c0e309b172a517e9a754e883d3f4bfff8df904d2c5e8b` |
| Comparison OCU, source faa1f08 | `0e48bcb8a97a52e95a097b8eb7a2c346de9270f3ce8a3ec68d73c18c54872963` |

Five offline import test groups passed. In a private release tree the actual
candidate archive was imported without changing the selector; importing it
again failed without overwriting the selected pair. The comparison binaries
were built from committed sources and differ from both candidate binaries.
After each selection the resolved paths and hashes were verified before
launching both RISC-V binaries with QEMU user mode and a private sysroot.
Candidate, comparison and reselected candidate all passed native host GTK
fixture checks for clicks, same-window drag, focused keys and Unicode text.
Both candidate runs additionally passed re-observation, same-size repaint
and ambiguous-window refusal. The comparison is not the board's system
binary or its backup. No physical reboot, SDDM/LXQt switch, board install or
formal model trial took place during this rehearsal.

## Static target-board symbol comparison

On 2026-12-14 the installed system compositor on K3DEB1-1 still matched its
recorded baseline. Read-only ELF inspection supplied [export fingerprints](../../verification/k3-rv64-exports-20261214.txt)
for the 21 direct libraries. The [host preflight](../../linux-labwc-release.md#static-risc-v-symbol-preflight)
compared the pinned candidate above with the RISC-V build sysroot and found
no differing export sets or missing required symbols. Of 745 required globals,
178 were bound to specific providers: libc 107, libinput 44, libxkbcommon 22,
libm 3, libpng 1 and the loader 1. This is static evidence only. No candidate
was installed or launched on the board, and no desktop session was changed.

## Model-planned public file copies

The [PCManFM-Qt copies fixture](../../linux-labwc-release.md#model-planned-public-file-copies)
ran against the standalone public `copies` scorer in private x86-64 Wayland
sessions. Development results were 1/3. Highlighting hid the source from OCR
after copying, then an early Ctrl+C produced no copies. Separate scripted
diagnostics passed when waiting before copy and failed when waiting only
before paste. Navigation now checks the requested folder independently and
copy waits for a stable change at the source label. The third development
trial passed. No failed trial was overwritten or counted as a diagnostic.

Three **new** trials at fixed source and binary digests passed 3/3. All six
local model calls exceeded two seconds. Trials 1 and 3 each had 56 client
MCP calls and nearest-rank P95 values of 29 and 30 ms. Trial 2's summary
reported 56 samples but its recorded list contains 61. The raw list and
reported summary are retained; exclude that trial from operation latency
statistics. Its independent file score remains valid. The model selected
the file and destination list; the fixture supplied the action sequence.
See [timings and digests](../../verification/k3-copies-host-20261214.json).
Neither series contributes to the target-board campaign.

### Separate recorder check

The [automatic recorder check](../../verification/k3-copies-recorder-check-20261214.json)
used a fresh private x86-64 session, with the same eleven input hashes as
the fixed-build series. The independent file score passed and the worker
exited cleanly. The two inference requests took 16533 and 5380 ms. The 56
MCP samples gave P50 17 ms and P95 32 ms, independently recomputed from
the saved arrays. A second invocation with the same output name was refused
before launch and did not change the file digest. This separate check does
not replace the disputed timing list or change either three-trial score.

## One-use launch guard

The [one-use guard](../../linux-labwc-release.md#one-use-launch-guard) consumes
the trial before starting the pair. It leaves the persistent release selector
unchanged. Twelve tests passed on the x86-64 host, including corrupt and expired
requests, changed executable and selector, a simulated sync failure, a crash
after consumption, early compositor exit, concurrent calls and two-sided
keyboard opt-in. The native headless test confirmed the MCP tools, clean EOF,
removal of the private socket and view snapshot, and execution of an inert
original-entry substitute on the following invocation. The test did not
modify the board, install a login hook or verify real SDDM recovery.

## Explicit window identity when accessibility reports a dialog

The [Chromium bookmark diagnostic](../../verification/k3-board-bookmark-folder-20261214.md)
observed repeated `target_unverified` responses after opening the bookmark
bubble. A synthetic AT-SPI test reproduced a relevant failure mode: ordinary
front-window selection chose an active dialog instead of the original frame.
`observe_window` now resolves the requested compositor/view ID first and only
accepts a unique matching top-level accessibility object by owner PID and exact
title. Duplicate compositor IDs, duplicate titles and mismatched compositor
identity still fail closed. The capture path rechecks identity before reading,
and the input path's modal and focus checks are unchanged.

The full Linux Go test binary passed with a short disk-backed Unix socket
directory. The isolated GTK smoke recorded 17 captures and 7 inputs for its
permitted window, with zero unrelated captures and zero wrong inputs. It also
verified re-observation after two seconds and refusal after a focus change.
The RISC-V build reports OCU 1.1.6 under QEMU; its SHA-256 is
`2f2388eea5b780033e914008087ffd8d512863d396ffe1e981e5260c24c02faf`.
This build has not yet been activated on K3DEB1-1; the synthetic test does not
prove that the board's bookmark bubble is the same failure mode, nor does it
establish that a bookmark was saved to the correct folder.

## Calc 从属窗口结构化只读诊断

[板端英文只读诊断](../../verification/k3-board-calc-totals-dialog-locale-20261214.md)识别到 `Name`、`Help`、`Cancel` 和 `OK`，但未确认输入字段的值。因此增加受控 labwc 的 `inspect_sheet_dialog`：消耗当前观测凭证，在前后核对同一活跃视图的条件下，仅访问同一 AT-SPI 总线名称和进程内、有明确父子链的对话框子树。只返回固定标题匹配、可编辑字段数量、焦点字段是否等于 `Sheet2` 及按钮计数；不读取密码字段，不返回控件索引或原始文本，不提供输入能力。板端探针在只读子视图分支中再次检查 Wayland 父视图关系，先查询控件，再做 OCR；两者均不触发确认。

Linux 全量 Go 测试、`go vet`、35 项 Python 回归通过。合成 AT-SPI 对话框验证控件读取不触发写入或焦点切换，另有过期观测失效测试。RISC-V 构建在 QEMU 报告 OCU `1.1.6`，摘要 `9997e80c600a7340814833357375dc48f61aa4775577abb6f4fc4f36cb89b9e1`，该版本尚未上板；正式累计保持 6/30。
