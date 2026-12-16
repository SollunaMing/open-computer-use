"""Validate the trusted collector's record of one dedicated compositor session."""

import re
import socket
import struct
import time


EVENTS = {'begin', 'end', 'capture', 'click', 'drag', 'scroll', 'key', 'text', 'place', 'drop'}
FIELD = re.compile(rb'K3AUDIT1\t([1-9][0-9]{0,19})\t([1-9][0-9]{0,9})\t([a-z]+)\t(0|[1-9][0-9]{0,19})\t(0|[1-9][0-9]{0,9})')


def audit_socketpair():
    reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
    except OSError:
        reader.close()
        writer.close()
        raise
    return reader, writer


def drain_socket(reader, compositor_pid, compositor_uid, *, timeout=35, limit=4096):
    """Return bounded packets and EOF/provenance evidence from a private socket."""
    headers = struct.Struct('=iII')
    deadline = time.monotonic() + timeout
    packets = []
    intact = True
    while (remaining := deadline - time.monotonic()) > 0:
        reader.settimeout(remaining)
        try:
            data, ancillary, flags, _ = reader.recvmsg(128, socket.CMSG_SPACE(headers.size))
        except OSError:
            return packets, False
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            intact = False
            continue
        if not data and not ancillary:
            return packets, intact
        if len(ancillary) != 1 or ancillary[0][:2] != (socket.SOL_SOCKET, socket.SCM_CREDENTIALS):
            intact = False
            continue
        credential = ancillary[0][2]
        if len(credential) != headers.size or headers.unpack(credential)[:2] != (compositor_pid, compositor_uid):
            intact = False
            continue
        if len(packets) >= limit:
            intact = False
            continue
        packets.append(data)
    return packets, False


def validate(packets, *, compositor_pid, targets, collector_complete):
    """Targets and completeness must come from the supervisor, never the agent."""
    stats = {'capture_events': 0, 'input_events': 0, 'unrelated_captures': 0, 'wrong_inputs': 0}
    ended = False
    reason = None
    last = 0
    targets = frozenset(targets)
    for seq, packet in enumerate(packets, 1):
        if ended or not isinstance(packet, bytes) or len(packet) >= 128:
            reason = 'malformed stream'
            break
        match = FIELD.fullmatch(packet)
        if match is None:
            reason = 'malformed packet'
            break
        ordinal, sender, event, view, client = match.groups()
        kind = event.decode('ascii')
        view, client = int(view), int(client)
        if int(ordinal) != seq or int(sender) != compositor_pid or view >= 2**64:
            reason = 'sequence or compositor mismatch'
            break
        if kind not in EVENTS or (kind == 'begin') != (seq == 1):
            reason = 'invalid event order'
            break
        if kind in ('begin', 'end') and (view, client) != (0, 0):
            reason = 'invalid boundary event'
            break
        last = seq
        if kind == 'end':
            ended = True
        elif kind == 'capture':
            stats['capture_events'] += 1
            stats['unrelated_captures'] += (view, client) not in targets or client == 0
        elif kind != 'begin':
            stats['input_events'] += 1
            stats['wrong_inputs'] += (view, client) not in targets or client == 0
    if not reason and (not ended or collector_complete is not True):
        reason = 'no verified end of collection'
    if not reason and (not stats['capture_events'] or not stats['input_events']):
        reason = 'no observed capture or input'
    return {'audit_complete': reason is None, 'reason': reason, 'last_sequence': last, **stats}
