"""The paste stack: clips queued in the clipboard picker, pasted one by one with "Paste next" (Settings › Toolbox).

It lives in memory only and belongs to one unlock: a new unlock (or a lock) starts it empty, so nothing about what
was queued outlasts the session. Ids are clipboard history ids; a clip deleted meanwhile is skipped by the caller.
"""
import threading

MAX = 50
_lock = threading.Lock()
_grant = None
_ids: list[int] = []


def _owned(grant) -> list[int]:
    global _grant, _ids
    if grant != _grant:
        _grant, _ids = grant, []
    return _ids


def get(grant) -> list[int]:
    with _lock:
        return list(_owned(grant))


def put(grant, ids) -> list[int]:
    """Replace the stack. Duplicates keep their first place; more than MAX is refused."""
    if not isinstance(ids, list) or len(ids) > MAX or any(type(i) is not int or not 0 < i < 2**63 for i in ids):
        raise ValueError("Invalid paste stack.")
    global _ids
    with _lock:
        _owned(grant)
        _ids = list(dict.fromkeys(ids))
        return list(_ids)


def pop(grant) -> tuple[int | None, int]:
    """The next clip to paste and how many remain after it."""
    with _lock:
        ids = _owned(grant)
        if not ids:
            return None, 0
        return ids.pop(0), len(ids)
