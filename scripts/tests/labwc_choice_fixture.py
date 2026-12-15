"""One or more local model decisions against an isolated native browser."""

import contextlib
import itertools
import json
import secrets
import subprocess
import time
from pathlib import Path

from labwc_local_choice import LABELS, LocalChoice
from labwc_mcp_client import ControlledWindow, NewDecisionRequired


def order_cases():
    rng = secrets.SystemRandom()
    targets = rng.sample(LABELS, len(LABELS))
    layouts = rng.sample(list(itertools.permutations(LABELS)), len(targets))
    paths = ["/".join(route) for route in itertools.product(LABELS, repeat=len(targets))]
    quantities = dict(zip(paths, rng.sample(range(100, 1000), len(paths))))
    return targets, layouts, quantities


def select_order(window, targets, decide, verify):
    """Advance only on observed progress, never replay an acknowledged click."""
    for index, target in enumerate(targets):
        for attempt in range(3):
            verify(index)
            try:
                status = window.step(lambda png: decide(target, png))
            except NewDecisionRequired:
                if attempt == 2:
                    raise
                time.sleep(0.2)
                continue
            if status != "queued":
                raise RuntimeError("model click not acknowledged")
            break
    verify(len(targets))


def order_page(layouts, quantities):
    # The page knows the complete synthetic catalog but not the requested route.
    return '''<!doctype html><meta charset="utf-8"><title>OCU order loading</title>
<style>body{margin:40px;background:#fff}button{display:block;width:320px;height:85px;
margin:20px;background:#f5f5f5;color:#111;border:none;font:42px sans-serif}</style>
<main></main><script>
const layouts = %s, catalog = %s, path = [];
const panel = document.querySelector('main');
let copies = 0;
function render() {
    panel.replaceChildren();
    if (path.length === layouts.length) {
        const qty = document.createElement('input');
        qty.readOnly = true;
        qty.value = catalog[path.join('/')];
        qty.style.fontSize = '32px';
        qty.addEventListener('copy', event => {
            if (event.isTrusted && document.activeElement === qty &&
                qty.selectionStart === 0 && qty.selectionEnd === qty.value.length) {
                document.title = 'OCU quantity copied ' + (++copies);
            }
        });
        panel.append(qty);
        qty.focus();
    } else {
        for (const label of layouts[path.length]) {
            const button = document.createElement('button');
            button.textContent = label;
            panel.append(button);
        }
    }
    document.title = 'OCU order step ' + path.length;
}
document.addEventListener('click', event => {
    if (!event.isTrusted) return;
    if (event.target.tagName !== 'BUTTON' || path.length >= layouts.length) {
        document.title = 'OCU order unexpected input';
        return;
    }
    path.push(event.target.textContent);
    render();
});
render();
</script>''' % (json.dumps(layouts), json.dumps(quantities))


def choice_smoke(model, browser, root, env, call, snapshot, spawn):
    if env.get("WLR_BACKENDS") != "headless" or Path(env["HOME"]).parent != root:
        raise RuntimeError("local choice smoke requires a private headless fixture")
    policy = LocalChoice(model)
    labels = list(LABELS)
    secrets.SystemRandom().shuffle(labels)
    target = secrets.choice(LABELS)
    page = root / "choices.html"
    profile = root / "choices-profile"
    profile.mkdir(mode=0o700)
    buttons = "".join(f"<button>{label}</button>" for label in labels)
    page.write_text('''<!doctype html><meta charset="utf-8"><title>OCU choices ready</title>
<style>body{margin:40px;background:#fff}button{display:block;width:320px;height:85px;
margin:20px;background:#f5f5f5;color:#111;border:none;font:42px sans-serif}</style>
''' + buttons + '''<script>
let clicks = 0;
document.addEventListener('click', event => {
    if (!event.isTrusted) return;
    const hit = event.target.tagName === 'BUTTON' ? event.target.textContent : 'miss';
    document.title = 'OCU choice ' + hit + ' ' + (++clicks);
});
</script>''', encoding="utf-8")
    with contextlib.ExitStack() as stack:
        proc = spawn(stack, browser(profile, page), env, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stop_timeout=8)

        def current():
            doc = snapshot()
            views = [v for v in doc["views"] if v["pid"] == proc.pid and v["visible"]]
            if len(views) != 1 or views[0]["type"] != "xdg_shell" or not views[0]["activated"]:
                return None, None
            return (doc["pid"], views[0]["id"]), views[0]["title"].split(" - ", 1)[0]

        deadline = time.monotonic() + 15
        while True:
            identity, title = current()
            if title == "OCU choices ready":
                break
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("no unique active synthetic choices window")
            time.sleep(0.1)
        window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
        for attempt in range(3):
            if current() != (identity, "OCU choices ready"):
                raise RuntimeError("choice window changed before input")
            try:
                status = window.step(lambda png: policy.decide(target, png))
                break
            except NewDecisionRequired:
                if attempt == 2:
                    raise
                time.sleep(0.2)
        if status != "queued":
            raise RuntimeError("no model click acknowledgement")
        deadline = time.monotonic() + 5
        while True:
            actual, title = current()
            if actual != identity or proc.poll() is not None:
                raise RuntimeError("choice window changed during verification")
            if title != "OCU choices ready":
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("page did not confirm the model click")
            time.sleep(0.05)
        print(f"Local model={model}, target={target}, inference_ms={policy.inference_ms}, "
              f"decision_ms={window.model_ms}, operation_ms={window.operation_ms}", flush=True)
        if title != f"OCU choice {target} 1":
            raise RuntimeError("wrong button or unexpected click count")
        print("PASS: one model-selected click confirmed by the pinned browser page", flush=True)
