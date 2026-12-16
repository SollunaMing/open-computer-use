"""One visual decision at a time on a dedicated, serial controlled MCP session."""

import base64
import re
import struct
from time import monotonic_ns
from typing import Callable
import zlib


class NewDecisionRequired(RuntimeError):
    """No input sent. A new step must obtain a new image and model decision."""


class DeliveryUnknown(RuntimeError):
    """Stop this trial. Do not repeat an action on a lost or unrecognised reply."""


def confirmed_stale_refusal(result, tool, app, observation_id):
    """Recognise a no-delivery response bound to this particular input request."""
    return (tool in ('click', 'drag', 'press_key', 'scroll', 'commit_text', 'place_window', 'drag_between')
            and isinstance(app, str) and re.fullmatch(r'[1-9][0-9]*', app) is not None
            and isinstance(observation_id, str) and re.fullmatch(r'[0-9a-f]{32}', observation_id) is not None
            and isinstance(result, dict) and result.get('isError') is True
            and result.get('structuredContent') == {
                'code': 'STALE', 'delivery': 'not_delivered', 'tool': tool,
                'app': app, 'observation_id': observation_id,
            } and result.get('content') == [
                {'type': 'text', 'text': 'Observation changed; no input sent.'}
            ])


def _content(result, count):
    if not isinstance(result, dict) or result.get("isError") is not False:
        raise NewDecisionRequired("MCP tool did not confirm success")
    items = result.get("content")
    if not isinstance(items, list) or len(items) != count or not all(isinstance(x, dict) for x in items):
        raise NewDecisionRequired("unexpected MCP result")
    if items[0].get("type") != "text" or not isinstance(items[0].get("text"), str):
        raise NewDecisionRequired("missing MCP status")
    return items[0]["text"], items[-1]


def _snapshot(result, pid):
    text, image = _content(result, 2)
    header = text.partition("\n")[0]
    match = re.search(r"^For one coordinate click or same-window drag, pass observation_id=([0-9a-f]{32}) "
                      r"\(valid for at most two seconds\)\.$", text, re.MULTILINE)
    if (not re.fullmatch(rf"App=.+ \(pid {pid}\)", header) or not match or text.count("observation_id=") != 1
            or image.get("type") != "image" or image.get("mimeType") != "image/png"):
        raise NewDecisionRequired("unverified screenshot target or observation")
    data = image.get("data")
    if not isinstance(data, str) or len(data) > 96 * 1024 * 1024:
        raise NewDecisionRequired("missing or oversized screenshot")
    try:
        png = base64.b64decode(data, validate=True)
    except ValueError as error:
        raise NewDecisionRequired("invalid image encoding") from error
    if (len(png) < 57 or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            or zlib.crc32(png[12:29]) != int.from_bytes(png[29:33], "big")
            or not png.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")):
        raise NewDecisionRequired("invalid screenshot header or trailer")
    width, height = struct.unpack_from(">II", png, 16)
    if not 0 < width * height <= 16 * 1024 * 1024:
        raise NewDecisionRequired("invalid screenshot dimensions")
    return match[1], png, width, height


def _action(decision, width, height):
    if type(decision) is not dict:
        raise ValueError("expected a single action object")
    args = decision.copy()
    tool = args.pop("tool", None)
    if tool == 'place_window':
        limits = {'x': (-32768, 32767), 'y': (-32768, 32767), 'width': (160, 8192), 'height': (120, 8192)}
        if set(args) != set(limits) or any(type(args[k]) is not int or not low <= args[k] <= high
                                          for k, (low, high) in limits.items()):
            raise ValueError('invalid content bounds')
        return tool, args
    if tool == 'commit_text':
        text = args.get('text')
        if (set(args) != {'text'} or not isinstance(text, str) or not text
                or not text.isprintable() or '\ufffd' in text or len(text.encode()) > 1024):
            raise ValueError('expected printable text up to 1024 UTF-8 bytes')
        return tool, args
    if tool == "press_key":
        if set(args) != {"key"} or not isinstance(args["key"], str) or not args["key"].strip():
            raise ValueError("expected a key combination")
        return tool, args
    if tool == "scroll":
        if set(args) != {"x", "y", "direction", "steps"}:
            raise ValueError("unexpected scroll arguments")
        for name, limit in (("x", width), ("y", height)):
            if type(args[name]) is not int or not 0 <= args[name] < limit:
                raise ValueError("pixel outside screenshot")
        if args["direction"] not in ("up", "down", "left", "right"):
            raise ValueError("invalid scroll direction")
        if type(args["steps"]) is not int or not 1 <= args["steps"] <= 8:
            raise ValueError("invalid scroll steps")
        return tool, args
    if tool not in ("click", "drag"):
        raise ValueError("unsupported visual action")
    fields = ("x", "y") if tool == "click" else ("from_x", "from_y", "to_x", "to_y")
    if set(args) != set(fields):
        raise ValueError("unexpected action arguments")
    for name in fields:
        limit = width if name.endswith("x") else height
        if type(args[name]) is not int or not 0 <= args[name] < limit:
            raise ValueError("pixel outside screenshot")
    if tool == "drag":
        distance = max(abs(args[f"to_{axis}"] - args[f"from_{axis}"]) for axis in "xy")
        if not 0 < distance <= 2048:
            raise ValueError("invalid drag distance")
    return tool, args


class ControlledWindow:
    """Host supplies the trusted PID and single-attempt MCP call, never the model."""

    def __init__(self, call: Callable, pid: int, *, compositor_pid: int, view_id: int):
        for value in (pid, compositor_pid):
            if type(value) is not int or not 0 < value < 2**31:
                raise ValueError("invalid launcher PID")
        if type(view_id) is not int or not 0 <= view_id < 2**64:
            raise ValueError("invalid labwc view ID")
        self._call = call
        self._pid = pid
        self._pin = {"compositor_pid": str(compositor_pid), "view_id": str(view_id)}
        self._uncertain = False
        self.operation_ms = []
        self.model_ms = []

    @staticmethod
    def _timed(samples, fn, *args, **kwargs):
        start = monotonic_ns()
        try:
            return fn(*args, **kwargs)
        finally:
            samples.append((monotonic_ns() - start) // 1_000_000)

    def _request(self, tool, **args):
        return self._timed(self.operation_ms, self._call, tool, app=str(self._pid), **args)

    def _capture(self):
        if self._uncertain:
            raise DeliveryUnknown("previous input unconfirmed; stop this trial")
        return _snapshot(self._request("observe_window", **self._pin), self._pid)

    def observe(self) -> bytes:
        """Read only the pinned image, for effect checks without another action."""
        return self._capture()[1]

    def step(self, decide: Callable[[bytes], dict]) -> str:
        """Run exactly one model decision. 'queued' does not prove the GUI effect."""
        old, png, width, height = self._capture()
        decision = self._timed(self.model_ms, decide, png)
        tool, args = _action(decision, width, height)

        # Use a conservative deadline starting before the new capture request.
        deadline = monotonic_ns() + 2_000_000_000
        text, _ = _content(self._request("reobserve_window", observation_id=old), 1)
        fresh = re.fullmatch(r"Unchanged window image; observation_id=([0-9a-f]{32}) "
                             r"\(one use within two seconds\)\. No input sent\.", text)
        if not fresh or fresh[1] == old or monotonic_ns() >= deadline:
            raise NewDecisionRequired("no fresh observation; decide again")

        # A transport failure must never be mistaken for a pre-input refusal.
        self._uncertain = True
        try:
            result = self._request(tool, observation_id=fresh[1], **args)
        except Exception as error:
            raise DeliveryUnknown("input unconfirmed; stop this trial") from error
        if confirmed_stale_refusal(result, tool, str(self._pid), fresh[1]):
            self._uncertain = False
            raise NewDecisionRequired("stale input refused; obtain a new observation")
        try:
            status, _ = _content(result, 1)
        except NewDecisionRequired as error:
            raise DeliveryUnknown("input unconfirmed; stop this trial") from error
        action = {'press_key': 'key', 'commit_text': 'text', 'place_window': 'placement'}.get(tool, tool)
        if status != f"Targeted {action} queued; application effect unverified.":
            raise DeliveryUnknown("unexpected input acknowledgement; stop this trial")
        self._uncertain = False
        return "queued"


def drag_between(source: ControlledWindow, target: ControlledWindow, decide: Callable, *, focus_destination=False) -> str:
    """Reobserve both trusted pins after inference; the destination has no standalone input authority."""
    if (type(focus_destination) is not bool or source._call is not target._call or source._pid == target._pid
            or source._pin['compositor_pid'] != target._pin['compositor_pid']
            or source._pin['view_id'] == target._pin['view_id']):
        raise ValueError('expected distinct pinned processes in one controlled session')
    src = source._capture()
    dst = target._capture()
    coords = source._timed(source.model_ms, decide, src[1], dst[1])
    if (not isinstance(coords, tuple) or len(coords) != 4 or any(
            type(v) is not int or not 0 <= v < bound for v, bound in zip(coords, src[2:] + dst[2:]))):
        raise ValueError('drag endpoints outside their images')
    deadline = monotonic_ns() + 2_000_000_000
    fresh = target._capture()
    if fresh[0] == dst[0] or fresh[1:] != dst[1:]:
        raise NewDecisionRequired('destination changed')
    status, _ = _content(target._request('prepare_drop', observation_id=fresh[0]), 1)
    if status != 'Drop destination reserved; no input sent.':
        raise NewDecisionRequired('destination unavailable')
    current = source._capture()
    if current[1:] != src[1:] or len({current[0], fresh[0], src[0], dst[0]}) != 4 or monotonic_ns() >= deadline:
        raise NewDecisionRequired('source changed or destination expired')
    source._uncertain = target._uncertain = True
    try:
        result = source._request('drag_between', observation_id=current[0], target_app=str(target._pid),
                                 target_observation_id=fresh[0], from_x=coords[0], from_y=coords[1],
                                 to_x=coords[2], to_y=coords[3], **({'focus_destination': True} if focus_destination else {}))
    except Exception as error:
        raise DeliveryUnknown('drag delivery unconfirmed') from error
    if confirmed_stale_refusal(result, 'drag_between', str(source._pid), current[0]):
        source._uncertain = target._uncertain = False
        raise NewDecisionRequired('stale pair; no input sent')
    try:
        status, _ = _content(result, 1)
    except NewDecisionRequired as error:
        raise DeliveryUnknown('drag not confirmed; stop') from error
    if status != 'Targeted drag_between queued; application effect unverified.':
        raise DeliveryUnknown('unexpected drag acknowledgement')
    source._uncertain = target._uncertain = False
    return 'queued'
