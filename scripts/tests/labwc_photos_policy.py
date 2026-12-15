"""Bound the public photos recursion task to the observed entries of one directory."""

import json

from labwc_local_choice import RejectedChoice, _decode, _post


FILES = ('cover.jpg', 'first.jpg', 'last.jpg', 'notes.jpg.txt', 'ignore.jpeg')
DIRECTORIES = ('trip', 'day2')
ALLOWLIST = FILES + DIRECTORIES
MAX_ENTRIES = 5
TASK = (
    "Recursively go through the folders of the 'photos' directory and copy any .jpg "
    "files found into another directory named 'cpjpg'. Keep the originals and exclude "
    "all other files."
)


def _entries(entries):
    if (type(entries) is not list or not 1 <= len(entries) <= MAX_ENTRIES
            or not all(type(name) is str for name in entries)
            or len(set(entries)) != len(entries)
            or not set(entries) <= set(ALLOWLIST)):
        raise RejectedChoice('unexpected photos entries')
    return entries


def photos_request(raw):
    item = _decode(raw)
    if set(item) != {'task', 'entries'} or item['task'] != 'photos':
        raise RejectedChoice('unexpected photos observation')
    return {'task': 'photos', 'entries': list(_entries(item['entries']))}


def photos_plan(raw, entries):
    observed = _entries(entries)
    plan = _decode(raw)
    if set(plan) != {'copy', 'enter'}:
        raise RejectedChoice('unexpected photos plan fields')
    categories = (('copy', FILES), ('enter', DIRECTORIES))
    for field, allowed in categories:
        chosen = plan[field]
        if (type(chosen) is not list or not all(type(name) is str for name in chosen)
                or len(set(chosen)) != len(chosen)
                or not set(chosen) <= (set(observed) & set(allowed))):
            raise RejectedChoice('photos plan outside the observed entries')
    if set(plan['copy']) & set(plan['enter']):
        raise RejectedChoice('photos plan repeats an observed entry')
    return plan


def model_photos_plan(model, observation):
    seen = photos_request(json.dumps(observation))
    entries = seen['entries']
    # The model still chooses which observed files to copy (including decoys) and
    # which observed directories to enter; only the file/folder split is fixed.
    files = [name for name in entries if name in FILES]
    directories = [name for name in entries if name in DIRECTORIES]
    reply = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m', 'think': False,
        'format': {'type': 'object', 'properties': {
            'copy': {'type': 'array', 'items': {'type': 'string', 'enum': files},
                     'maxItems': len(files), 'uniqueItems': True},
            'enter': {'type': 'array', 'items': {'type': 'string', 'enum': directories},
                      'maxItems': len(directories), 'uniqueItems': True},
        }, 'required': ['copy', 'enter'], 'additionalProperties': False},
        'messages': [
            {'role': 'system', 'content': 'Plan a recursive photo copy. Return JSON with copy and enter. '
                                          'copy lists observed files to copy into cpjpg now; '
                                          'enter lists observed subfolders to open. '
                                          "A file's extension is the text after its LAST dot. "
                                          'Copy a file only if its extension is exactly jpg; '
                                          'e.g. a.jpg yes, a.jpeg and a.jpg.txt no. Use exact observed names.'},
            {'role': 'user', 'content': f'{TASK} Observed entries in the current directory: '
                                        f'{", ".join(entries)}. '
                                        'These are the only entries in the current directory. '
                                        'Choose files to copy and subfolders to enter.'},
        ],
        'options': {'num_ctx': 1024, 'num_thread': 12, 'temperature': 0, 'num_predict': 128},
    }, timeout=100)
    msg = reply.get('message')
    if (reply.get('model') != model or reply.get('done') is not True or reply.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or not isinstance(msg.get('content'), str) or len(msg['content']) > 256):
        raise RejectedChoice('incomplete photos model response')
    return photos_plan(msg['content'], entries)
