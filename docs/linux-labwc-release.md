# Staging and rolling back a labwc/OCU pair

This procedure changes one release selector for **future launches**. It does
not install packages, overwrite system labwc, alter the SDDM configuration,
restart a session, or grant screenshot or input access. Use only verified,
matching builds of the compositor and OCU for the board's architecture.

## Stage both binaries

Under a dedicated, operator-owned root on a local filesystem with trusted
parents, create `releases/RELEASE/` and stage `labwc` and `open-computer-use`
as regular executable files. Do not publish a partially staged release. Use a
new name for each pair, keep both the candidate and the prior known-good pair,
and record the two source revisions and expected SHA-256 digests separately.
Do not modify a staged pair in place. The selector rejects unsafe permissions,
symlink releases or binaries, and digest mismatches. It treats the operator
and anything else with write access as trusted; digests are not signatures.

### Import a pinned RISC-V archive

Use a trusted checkout of [the import tool](../scripts/linux-labwc-stage.py)
and its sibling selector, not a tool extracted from an unverified archive.
On Linux with Python 3.11+ and `renameat2`, supply a pre-existing, private
0700 directory owned by the test user, on a local disk with trusted parents.
Do not point this at a system directory or share it with untrusted writers.
Use independently verified values for the archive and **both** executables.
The archive metadata alone is not a trust anchor.

```sh
python3 -B scripts/linux-labwc-stage.py \
    --root "$RELEASE_ROOT" --release "$CANDIDATE" \
    --archive "$ARCHIVE" --archive-sha256 "$ARCHIVE_SHA" \
    --labwc-sha256 "$CANDIDATE_LABWC_SHA" --ocu-sha256 "$CANDIDATE_OCU_SHA"
```

This validates the compressed bytes before decoding and reads the fixed
`candidate.json` and binary paths from the archive. Only the two executable
files are published, together, under `releases/$CANDIDATE`. Scripts are not
installed or executed. The importer rejects links, conflicting entries,
unexpected release payloads, and existing release names. Limits are 32 MiB
compressed, 64 MiB expanded and 128 entries. If interrupted, inspect the
release directory and hashes before deciding whether to continue. Do not
overwrite a published release. Import leaves `current` unchanged.

Run `python3 -B scripts/tests/linux-labwc-stage-test.py -v` to exercise the
importer and selector in a temporary directory. Re-select an already staged
pair after rollback; there is no need to import the archive again. Selector
rollback is not an SDDM recovery procedure, a reboot, or a backup of the
system compositor. Verify an independent recovery path before any such change.

### Static RISC-V symbol preflight

Use a trusted, quiescent release tree and GNU `readelf`. A read-only inventory
of a board's installed labwc dependencies can be generated with the following
command on an authorized board. Capture its stdout as a reference on the host.
This does not start labwc, connect to a display or load the shared objects.

```sh
python3 -B scripts/linux-labwc-abi.py --program /usr/bin/labwc \
    --libdir /usr/lib/riscv64-linux-gnu
```

On the build host, compare the candidate and the matching sysroot libraries
with a trusted inventory. Supply the binary digest from the external build
record, not one calculated from the candidate under test. This script is
separate from the first candidate archive.

```sh
python3 -B scripts/linux-labwc-abi.py \
    --program "$RELEASE_ROOT/releases/$CANDIDATE/labwc" \
    --program-sha256 "$CANDIDATE_LABWC_SHA" \
    --libdir "$SYSROOT/usr/lib/riscv64-linux-gnu" \
    --reference docs/verification/k3-rv64-exports-20261214.txt
```

Exit 0 means the direct library names and exported symbol-name fingerprints
match and the candidate's required globals are covered. ELF version indices
bind versioned imports to the requested provider. Exit 1 indicates a difference
or missing symbol; exit 2 indicates invalid inputs or an incomplete check.
Recollect the inventory after board updates. This check cannot establish
structure layouts, library behavior, transitive dependencies, or actual GPU,
Wayland or SDDM compatibility. It never grants permission to deploy or reboot.

## Select and verify

From the repository root, run the selector under the account that owns the
release tree. Use `--expect none` only to initialize a new tree. Thereafter use
the exact currently selected release name as `--expect`, so a stale operator
cannot overwrite a newer choice. Supply hashes from the reviewed build record.

```sh
python3 scripts/linux-labwc-select-release.py --root "$RELEASE_ROOT" \
    --expect "$BASELINE" --release "$CANDIDATE" \
    --labwc-sha256 "$CANDIDATE_LABWC_SHA" --ocu-sha256 "$CANDIDATE_OCU_SHA"
python3 scripts/tests/linux-labwc-mcp-smoke.py \
    --launcher scripts/linux-labwc-session.py \
    --release-root "$RELEASE_ROOT" --expect-release "$CANDIDATE" \
    --drag --keyboard --text
```

The smoke checks the executable path of both launcher children via `/proc`.
With `--release-root`, it uses the selected pair directly and does not stage
copies or change the selector. If launching the binaries by hand, resolve
`current` **once**: two independent lookups could straddle a release switch.
The smoke creates a
headless Wayland server, private D-Bus session, and synthetic GTK windows. It
requires `dbus-run-session`, PyGObject/GTK 3, and Pillow. `--text` verifies an
exact Unicode write to a synthetic GTK entry with an AT-SPI read-back and no
additional keyboard events. Pass `--wlr-randr PATH`
to additionally exercise 1.25x scale and 90-degree rotation. Only pass flags
supported by the selected release. A real SDDM/LXQt launch is separate and
requires explicit agreement on the test window, allowed operations, exclusive
board use, and the session restart.

For a candidate advertising `observe_window` and `reobserve_window`, add `--reobserve` to the
smoke command. It uses a synthetic delay over two seconds and checks the
extra button pair at the client. Use a short, private, disk-backed `TMPDIR`
so that the test's Unix socket paths fit. This is not a model-latency test.

In a controlled session the MCP client can call `reobserve_window` with the
original `app` and latest unused `observation_id` immediately **before** a
planned coordinate click, drag or targeted key. The client should handle this
round trip directly rather than wait for another model turn. The server pins
the original AT-SPI window and compositor view, checks identity, activation
and geometry, and compares a new capture with the previous PNG. Success
returns only a fresh one-use ID in text. It does not send the action, extend
the old ID, or guarantee keyboard focus or absence of occlusion. The normal
compositor checks still apply at dispatch. If recapture fails, request a new
pinned `observe_window` and decide again. Never retry an action whose
delivery is uncertain. Read AX again before using element indexes.

The reference [visual client](../scripts/labwc_mcp_client.py) accepts a
single-attempt MCP call function and a launcher-selected target:
`ControlledWindow(call, pid, compositor_pid=instance, view_id=view)`.
Use a dedicated serial session with `OPEN_COMPUTER_USE_ACTION_READ_BACK=0`.
The launcher must identify the authorized native window in its own verified
compositor snapshot. Never accept selectors from the model. The first call,
`observe_window`, requires `app`, `compositor_pid` and `view_id` as canonical
decimal strings. PIDs are positive; the first window may have ID `"0"`.
If the app's selected window is not the pinned one the server refuses before
requesting pixels. It does not switch windows or redirect to a portal dialog.
The client never falls back to `get_app_state`. This is not an access policy
for arbitrary MCP callers: do not expose the raw session to the model.
The client passes PNG bytes to a decision callback,
not the observation ID. It accepts one `click`, `drag` or `press_key` decision,
recaptures immediately, and records separate `model_ms` and `operation_ms`
samples. `NewDecisionRequired` means no action was sent. `DeliveryUnknown`
stops the trial; `queued` still requires an independent effect check. Run
`python3 -B scripts/tests/linux-labwc-client-test.py` offline, and keep
`scripts/labwc_mcp_client.py` one directory above the smoke script when staging.
Use `--keyboard --reobserve` together to exercise a focus change during a
decision in addition to the slow, unchanged-window case. With GTK, `--reobserve`
also changes the center pixels without resizing the window and verifies that
the stale click never reaches the fixture.

An observed action can be refused after recapture if another repaint wins
the race. With read-back disabled, only a typed `STALE` / `not_delivered`
failure from the observed dispatch path carries a structured refusal with
the original tool, application and public observation ID. The client checks
the complete refusal, never a substring. This permits a fresh decision, not
automatic replay. A lost acknowledgement, focus refusal or mismatched result
stops the trial. Older pairs without this signal fail conservatively.

### Local model and OCR smoke

Use the private headless launcher with a trusted browser binary, Tesseract
with English data, and a previously installed local Ollama completion model.
Run from the repository root with a short, private disk-backed `TMPDIR`:

```sh
python3 -B scripts/tests/linux-labwc-mcp-smoke.py \
    --launcher scripts/linux-labwc-session.py --labwc "$LABWC" --ocu "$OCU" \
    --keyboard --reobserve --chromium "$BROWSER" --local-choice qwen2.5:0.5b
```

The optional `--wlr-randr "$WLR_RANDR"` enables a rotated 1.25x output.
This replaces the browser-only case. To use the three-step order scenario
instead, see below. Do not combine with `--browser-windowed` or
`--browser-bookmark`. The adapter talks to the local service on 127.0.0.1:11434 only.
It checks model metadata, rejects remote models and does not pull weights.
Use `python3 -B scripts/tests/linux-labwc-choice-test.py` for offline tests.

The page randomizes three labels and the requested target. Tesseract reads
the pinned PNG locally. The model gets only the instruction and candidate
labels in visual order. Its choice selects an OCR position, not a PID or an
arbitrary input. Malformed replies, ambiguous labels and a stop choice do
not dispatch input. The harness does not correct a wrong valid choice.
Only a new pre-input decision is allowed after a stale observation. The
page independently counts trusted click events and identifies the recipient.

`inference_ms` measures the local chat request. `decision_ms` includes OCR
and response validation. `operation_ms` measures MCP calls. No artificial
delay is added to the model callback. By itself this is a one-step test, not
a vision model, an autonomous multi-app task or a target-board score.

### Three-step order selection

Use the local model prerequisites above and the native Calc prerequisites
below. Run each trial in a new private session:

```sh
python3 -B scripts/tests/linux-labwc-mcp-smoke.py \
    --launcher scripts/linux-labwc-session.py --labwc "$LABWC" --ocu "$OCU" \
    --keyboard --reobserve --chromium "$BROWSER" --local-choice qwen2.5:0.5b \
    --browser-to-calc --calc "$OFFICE_PROGRAM_DIR/soffice.bin"
```

Add `--wlr-randr "$WLR_RANDR" --drag --text` for the rotated output and
the separate scripted GTK checks. The browser displays three different
permutations of the labels. Before each click the model receives the next
requested label and the latest OCR candidates, never the catalog or expected
quantity. The page records trusted clicks and looks up the actual path in a
random catalog of 27 distinct quantities. A wrong path cannot produce the
requested quantity. Each step requires confirmed page progress on the same
window. Only a confirmed pre-input refusal permits another decision, up to
three attempts per step. There is no retry on uncertain delivery.

The remaining browser copy, Calc paste, save and quit use scripted MCP keys.
The harness controls process startup and reopening. It verifies the saved
quantity, existing multiplication formula and total against the requested
route, then checks a separate CSV export. This is a real model choosing three
buttons, not a model planning all desktop actions. The browser copy timing
line is cumulative and includes selection calls; do not count them twice.

### Optional PCManFM-Qt smoke

Append `--keyboard --reobserve --pcmanfm "$PCMANFM_QT"` to the private
launcher smoke. Use a native executable with the Qt Wayland plugin and keep
`scripts/tests/labwc_files_fixture.py` beside the smoke script. Do not run
PCManFM-Qt in desktop or daemon mode. The fixture uses the private D-Bus,
Wayland display and home directory; it does not use an existing file manager.

The inbox contains one file with random bytes. A scripted, pinned MCP client
selects and copies the file, navigates to its parent with Alt+Up, confirms
the new directory in the same window, pastes once and closes the window.
After the application exits, the verifier requires an unchanged source inode,
an independent regular copy with matching bytes, and no extra entries. Run
`python3 -B scripts/tests/linux-labwc-files-test.py` for offline checks. This
single-copy smoke is not the three-destination benchmark or a model trial.

### Model-planned public file copies

Use a trusted local copy of the OSWorld public JSON adaptation and the same
unprivileged, private headless environment as the PCManFM-Qt check. The
external runner is executable code, not a model-supplied argument. Supply
its absolute path. It runs before launch and after the file manager exits.
Use a fresh invocation for each trial (1, 2 or 3), with Tesseract English
data and a preinstalled local Ollama model:

```sh
python3 -B scripts/tests/linux-labwc-mcp-smoke.py \
    --launcher scripts/linux-labwc-session.py --labwc "$LABWC" --ocu "$OCU" \
    --keyboard --reobserve --pcmanfm "$PCMANFM_QT" \
    --copies-runner "$OSWORLD_ROOT/scripts/python/k3_offline.py" \
    --copies-model qwen2.5:0.5b --copies-trial 1
```

The model receives the task instruction and four allowed names recognized by
OCR in a pinned screenshot. It proposes the source and ordered destinations.
The fixture maps the plan to pinned clicks and shortcuts and does not fill in
omitted destinations. It waits for the source label to change and stabilize
before copying. During navigation only the requested directory must remain
uniquely identifiable; the selected source can be obscured by highlighting.
An uncertain delivery terminates the trial. A `PUBLIC_COPIES` line reports
inference and MCP timings. Require successful process exit, completion and
the independent file score, not a key acknowledgement alone. For offline
checks run `python3 -B scripts/tests/linux-labwc-copies-test.py -v`.

This file-specific smoke is not a general desktop planner or a formal V2
run. It is not included in the first RISC-V candidate archive. See the
[local development and fixed-build results](verification/k3-copies-host-20261214.json).

#### Record a single host trial

For subsequent runs use the [recorder](../scripts/tests/labwc_copies_record.py)
instead of transcribing terminal timings. With the same prerequisites, a
trusted runner and an existing private output directory, run:

```sh
python3 -B scripts/tests/labwc_copies_record.py \
    --labwc "$LABWC" --ocu "$OCU" --pcmanfm "$PCMANFM_QT" \
    --runner "$OSWORLD_ROOT/scripts/python/k3_offline.py" \
    --model qwen2.5:0.5b --trial 1 --output "${RESULT_DIR:?}/copies-1.json"
```

Use a different output path for every attempt. The recorder reserves the
file before launch and refuses to overwrite it. An interrupted run may leave
an empty or incomplete file; preserve it as an incomplete attempt, not a
success. The recorder checks one matching result, successful exit, final file
score, completion, clean MCP shutdown and stable input hashes. Both counts
and nearest-rank P50/P95 are derived from the recorded integer millisecond
arrays. No screenshots or raw worker logs are included. Run
`python3 -B scripts/tests/linux-labwc-record-test.py -v` for offline checks.
The output is host-only evidence, not an independent audit of board input or
capture recipients. Never merge recorder validation into an earlier batch.

### Optional native Calc smoke

Use the private launcher smoke above with the following extra arguments:

```sh
--keyboard --reobserve --calc "$OFFICE_PROGRAM_DIR/soffice.bin"
```

Keep `scripts/tests/labwc_calc_fixture.py` next to the smoke script. The
test needs LibreOffice Calc with GTK 3, its `soffice` launcher, and the
direct `soffice.bin` binary in the same installation. The launcher initializes
a fresh profile and converts a synthetic flat spreadsheet to ODS before the
interactive test. Do not substitute an existing desktop or Office profile.

The fixture checks an initial row of `1,31,31`. It starts the direct binary
to pin the actual process and native Wayland window, uses MCP keys to change
the quantity to 2, and saves and quits. It checks the stored numeric values
and multiplication formula, relaunches the saved file and pins a new view on
the same compositor. After that process quits, a separate read-only conversion
to CSV must return exactly `2,31,62`. The relaunch is performed by the harness,
not by the model. This checks interoperability, not an OSWorld task result.

### Browser-to-Calc transfer

For a native clipboard round trip, run this from the repository root with a
fresh private session, a short disk-backed `TMPDIR`, and the same prerequisites
as the Calc and browser checks. Run as an unprivileged test user. The browser
must support native Wayland with its sandbox enabled.

```sh
python3 -B scripts/tests/linux-labwc-mcp-smoke.py \
    --launcher scripts/linux-labwc-session.py \
    --labwc "$LABWC" --ocu "$OCU" --keyboard --reobserve \
    --chromium "$BROWSER" --calc "$OFFICE_PROGRAM_DIR/soffice.bin" \
    --browser-to-calc
```

This replaces the browser-only test and the standalone Calc edit. Do not
combine it with `--browser-bookmark` or `--browser-windowed`. Add `--drag
--text --wlr-randr "$WLR_RANDR"` to include the GTK input checks and the
1.25x/90-degree private output. Use separate invocations for separate trials.

The synthetic page shows a random three-digit quantity. MCP sends Ctrl+A
and Ctrl+C to the pinned browser window. The page confirms a trusted copy
of its full selection. The harness keeps the browser alive, launches Calc
and verifies a distinct active window on the same compositor. MCP sends
Ctrl+Home, Ctrl+V and Ctrl+S. No helper reads or sets the clipboard, and no
numeric key supplies the answer. The saved ODS must preserve the unit price
31 and the multiplication formula. After a fresh Calc process reopens the
file and exits, an independent CSV export must match the quantity, unit price
and product. The harness supplies the key sequence and manages application
lifetimes and focus through launch order. This does not test model-driven
application selection, manual entry of a formula or an OSWorld score.

### Optional native browser smoke

Use an unprivileged account and a trusted, sandbox-capable Chromium-family
executable. Use a short, private, disk-backed `TMPDIR` for the browser's Unix
socket. Append `--chromium "$BROWSER" --reobserve` to the launcher smoke above.
It opens a synthetic order in a new browser profile on the private headless
Wayland display. The decision callback finds a blue button in the pinned PNG,
waits 2.1 seconds, then the client re-observes and sends one click. It checks
the window's title counter and green confirmation in another pinned image.
`ControlledWindow.observe()` is for this read-only effect check; it does not
call the model or repeat input. The browser runs with software rendering and
accessibility enabled. Do not disable the browser sandbox to make it start.

Add `--keyboard --browser-bookmark` for a separate full-screen browser-window
case instead of app mode. This changes the size of the **private test window**,
not the capture scope. The fixture seeds only a `Start` bookmark and makes
the bar the most recently modified folder. The test sends `Ctrl+D` once and
checks the saved bar after the browser exits. On the tested Chrome build a
fresh profile or equal modification times selected Other Bookmarks instead.
This is a conditional shortcut check, not evidence of choosing a folder in
the browser UI. Neither smoke is an OSWorld run or a real model decision.

For a pair supporting inset XDG geometry, use `--browser-windowed` with
`--chromium "$BROWSER" --launcher scripts/linux-labwc-session.py --reobserve`.
It requires an ordinary, non-maximized native window. It can be combined
with `--keyboard --browser-bookmark` and `--wlr-randr "$WLR_RANDR"`.
The PNG must match the logical client size at decision time. The local page
rejects clicks farther than five CSS pixels from the button center on either
axis. The client may make up to four decisions, each from a fresh observation,
only if earlier attempts were refused before input. An uncertain delivery
ends the test. A resize between first map and the first decision is possible
on a rotated display and is not, by itself, a change of window identity.

To exercise a native Qt 6 Widgets client instead, build the synthetic fixture
with a C++17 compiler, Qt 6 development headers and the Qt Wayland runtime:

```sh
c++ -std=c++17 -fPIC scripts/tests/linux-labwc-qt-fixture.cpp \
    $(pkg-config --cflags --libs Qt6Widgets) -o "$QT_FIXTURE"
```

Add `--qt-fixture "$QT_FIXTURE"` to the smoke command. The Qt run requires a
labwc build supporting destination-only viewports over a full SHM buffer. It
verifies the same screenshot mapping and native tool actions without starting
LXQt or reading an existing desktop session.

## One-use launch guard

[The guard](../scripts/linux-labwc-once.py) is a separate opt-in helper for a
trusted, unprivileged session host. It does not replace labwc, create an SDDM
entry, restart a session or provide an MCP transport. Do not install it as a
login entry without a separately verified original entry, a supervised stdio
host and an independent recovery path. The first candidate archive does not
include this helper. Keep it beside the trusted session launcher and selector.

Use a private local release root (0700, no symlink components) with trusted
parents and no untrusted writers. Select and verify the pair first. The
following requests **one attempt** within 15 minutes, using the same trusted
digests as the release selector. The deadline uses the system clock. An
existing nonempty request must be cancelled before another can be armed.

```sh
python3 -B scripts/linux-labwc-once.py --root "$RELEASE_ROOT" arm \
    --release "$CANDIDATE" --labwc-sha256 "$CANDIDATE_LABWC_SHA" \
    --ocu-sha256 "$CANDIDATE_OCU_SHA" --keyboard
```

The trusted host invokes `launch` in a fresh session with the same environment
and stdio prerequisites as the controlled launcher below. `--original` must
be last. It consumes an absolute executable path and its arguments, not a
shell command. Never take it from the model, archive or trial record. Verify
the original command independently; this guard checks executability only.

```sh
python3 -B scripts/linux-labwc-once.py --root "$RELEASE_ROOT" launch \
    --config-dir "$LABWC_CONFIG_DIR" --keyboard --original "$ORIGINAL_ENTRY"
```

The guard locks the request, clears and syncs it **before** starting the
candidate, then rechecks the selected pair and hashes. Keyboard access needs
`--keyboard` on both commands. With no request, or with an expired, malformed
or mismatched request, it invokes the host's original entry. A lock conflict
or failure to persist consumption aborts the attempt. An invalid original
command is rejected before consumption. Inspect the state after errors.

After a candidate has been attempted, the guard never starts a second
compositor in that invocation. Once the trial and its children have stopped,
the **next invocation** uses the original entry unless explicitly rearmed.
The managed `current` selector stays unchanged. To cancel a pending attempt
without touching a running session:

```sh
python3 -B scripts/linux-labwc-once.py --root "$RELEASE_ROOT" cancel
```

For offline checks use `python3 -B scripts/tests/linux-labwc-once-test.py -v`.
To include the native process test, set `K3_TEST_LABWC` and `K3_TEST_OCU`
to trusted native binaries. Use a short, private disk-backed `TMPDIR`. The
test starts a private headless compositor and D-Bus session, verifies the
MCP tool list, refuses concurrent access, closes stdin, checks cleanup and
verifies a harmless stand-in for the original command. It never tests a real
login, physical reboot or original LXQt desktop recovery.

## Start a controlled session

A trusted stdio MCP host can run the launcher in a fresh login context after
selection. Use a session-owned `XDG_RUNTIME_DIR` (mode `0700`), the D-Bus address
for that same session, and a trusted labwc configuration directory. Do not
supply an existing display, snapshot override, or AT-SPI bus override. For
headless development, use the isolated smoke instead of reusing a desktop bus.

```sh
python3 scripts/linux-labwc-session.py --root "$RELEASE_ROOT" \
    --expect-release "$CANDIDATE" --config-dir "$LABWC_CONFIG_DIR" --keyboard
```

The launcher pins the selected version directory, creates separate unnamed
socketpairs, and looks for readiness from the compositor it started. It
requires the Wayland socket's kernel PID and UID to match that process before
launching OCU. MCP uses stdin/stdout; logs go to stderr. Close the host's input
to terminate OCU and then labwc, or signal the launcher for orderly teardown.
`--keyboard` separately opts into targeted `press_key`; omit it for older pairs
without that capability. This is not an SDDM session installer, and it does not
start LXQt unless the trusted compositor configuration does so. No new MCP
listener is created. Retain the baseline pair until the candidate exits.

## Roll back

```sh
python3 scripts/linux-labwc-select-release.py --root "$RELEASE_ROOT" \
    --expect "$CANDIDATE" --release "$BASELINE" \
    --labwc-sha256 "$BASELINE_LABWC_SHA" --ocu-sha256 "$BASELINE_OCU_SHA"
```

Retest the prior pair using `--release-root "$RELEASE_ROOT" --expect-release
"$BASELINE"` and only the smoke flags that pair supports. A switch does not
change a running process. If the selector reports an error, read `current`
before retrying: a filesystem error after the atomic rename can occur after
the selector has changed.
