"""Local, single-choice model adapter for an isolated synthetic label task."""

import csv
import http.client
import io
import json
import os
import re
import struct
import subprocess
from time import monotonic_ns


LABELS = ("Amber", "Green", "Violet")
OPTIONS = "ABC"


class RejectedChoice(RuntimeError):
    """No model action may be dispatched for this observation."""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise RejectedChoice("duplicate field in model response")
    return obj


def _decode(raw):
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise RejectedChoice("invalid model response") from exc
    if not isinstance(value, dict):
        raise RejectedChoice("model response must be one object")
    return value


def _post(path, body, *, timeout=65):
    # No proxy credentials, redirects, downloads or remote endpoint selection.
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
    try:
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RejectedChoice(f"local model request failed: {response.status}")
        data = response.read(2**21 + 1)
        if len(data) > 2**21:
            raise RejectedChoice("oversized local model response")
        return _decode(data)
    except (OSError, http.client.HTTPException) as exc:
        raise RejectedChoice("local model service unavailable") from exc
    finally:
        conn.close()


def candidates(tsv, width, height):
    """Return window-local centers in visual order, never document source order."""
    found = {}
    try:
        for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
            label = row["text"]
            if row["level"] != "5" or label not in LABELS:
                continue
            left, top, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
            if (label in found or not 80 <= float(row["conf"]) <= 100
                    or min(left, top) < 0 or min(w, h) <= 0
                    or left + w > width or top + h > height):
                raise RejectedChoice("ambiguous or out-of-bounds label")
            found[label] = (label, left + w // 2, top + h // 2)
    except (ValueError, TypeError, KeyError, csv.Error) as exc:
        raise RejectedChoice("invalid OCR table") from exc
    if len(found) != len(LABELS) or len({v[2] for v in found.values()}) != len(LABELS):
        raise RejectedChoice("expected three distinct label rows")
    return sorted(found.values(), key=lambda item: item[2])


class LocalChoice:
    def __init__(self, model):
        if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+", model)
                or "cloud" in model.lower()):
            raise RejectedChoice("expected an explicit local model tag")
        info = _post("/api/show", {"model": model})
        if (info.get("remote_model") or info.get("remote_host")
                or "completion" not in info.get("capabilities", [])):
            raise RejectedChoice("local completion model required")
        self.model = model
        self.inference_ms = []

    def decide(self, target, png):
        width, height = struct.unpack_from(">II", png, 16)
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"],
            input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"}, timeout=10,
        )
        labels = candidates(result.stdout.decode("utf-8"), width, height)
        return self.select(target, labels)

    def select(self, target, labels):
        letter = self.choose_letter(target, [item[0] for item in labels])
        _, x, y = labels[OPTIONS.index(letter)]
        return {"tool": "click", "x": x, "y": y}

    def choose_letter(self, target, names):
        if (target not in LABELS or len(names) != len(LABELS)
                or any(type(name) is not str or name not in LABELS for name in names)
                or set(names) != set(LABELS)):
            raise RejectedChoice("unexpected synthetic labels")
        buttons = ", ".join(f"{key}: {name}" for key, name in zip(OPTIONS, names))
        payload = {
            "model": self.model, "stream": False, "keep_alive": "1m",
            "messages": [
                {"role": "system", "content": "Return only the letter of the requested button as a JSON choice."},
                {"role": "user", "content": f"Click the button labeled {target}. Buttons: {buttons}. Choose stop if missing."},
            ],
            "format": {"type": "object", "properties": {
                "choice": {"type": "string", "enum": [*OPTIONS, "stop"]}},
                "required": ["choice"], "additionalProperties": False},
            "options": {"num_ctx": 1024, "num_thread": 3, "temperature": 0, "num_predict": 25},
        }
        start = monotonic_ns()
        try:
            reply = _post("/api/chat", payload)
        finally:
            self.inference_ms.append((monotonic_ns() - start) // 1_000_000)
        message = reply.get("message")
        if (reply.get("model") != self.model or reply.get("done") is not True
                or reply.get("done_reason") != "stop" or not isinstance(message, dict)
                or message.get("role") != "assistant" or message.get("tool_calls")
                or not isinstance(message.get("content"), str) or len(message["content"]) > 128):
            raise RejectedChoice("incomplete or unexpected model reply")
        decision = _decode(message["content"])
        if set(decision) != {"choice"} or decision["choice"] not in tuple(OPTIONS):
            raise RejectedChoice("model stopped or returned an invalid choice")
        return decision["choice"]
