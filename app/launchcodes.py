"""One-time launch codes: open the hub in a browser without putting the permanent launcher token in its address.

The browser keeps every address it opens in its history (and may sync it to the cloud), so "Open as a window" on a Mac
opens http://127.0.0.1:<port>/?c=<code> instead of ?t=<token>. The server takes the code once, within a minute, sets
the usual HttpOnly cookie and redirects to the same page without it. A code from history is useless afterwards.
"""
from __future__ import annotations

import secrets
import threading
import time

TTL = 60.0  # seconds
_lock = threading.Lock()
_codes: dict[str, float] = {}


def mint(ttl: float = TTL) -> str:
    code = secrets.token_urlsafe(18)
    now = time.monotonic()
    with _lock:
        for old in [c for c, until in _codes.items() if until <= now]:
            del _codes[old]
        _codes[code] = now + ttl
    return code


def consume(code) -> bool:
    if not isinstance(code, str) or not code.isascii() or len(code) > 64:
        return False
    with _lock:
        until = _codes.pop(code, None)
    return until is not None and time.monotonic() < until
