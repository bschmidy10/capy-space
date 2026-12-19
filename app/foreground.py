"""Process-local foreground work shared by the HTTP, voice and background SIM paths."""
from contextlib import contextmanager, nullcontext
import threading
import time

ACTIVITY_PATH = "/api/foreground"
_lock = threading.Lock()
_active = 0
_last = time.monotonic()

# These reads initiate user work. Status, inbox, live updates and assets are polled.
_INTERACTIVE_READS = frozenset({
    "/api/search", "/api/files", "/api/files/passages", "/api/files/similar",
    "/api/life/sources", "/api/settings/search", "/api/briefing", "/api/rewind",
    "/api/timeline", "/api/history/week", "/api/clips", "/api/screenshots",
})


@contextmanager
def request():
    """Cover the full lifetime of one foreground operation, including nested calls."""
    global _active, _last
    with _lock:
        _active += 1
        _last = time.monotonic()
    try:
        yield
    finally:
        with _lock:
            _active -= 1
            _last = time.monotonic()


def http_request(method, path):
    # Utility panels poll these authenticated reads over POST. Merely leaving
    # a panel open must not keep background work waiting for idle time.
    if path in ("/api/utilities/send/status", "/api/utilities/find/status",
                "/api/utilities/plugins/sports-status", "/api/utilities/plugins/sports-games"):
        return nullcontext()
    if path in _INTERACTIVE_READS or (method == "POST" and path.startswith("/api/")):
        return request()
    return nullcontext()


def snapshot():
    """Only scheduling information can cross the local HTTP boundary."""
    with _lock:
        return {"active": bool(_active), "idle_seconds": 0.0 if _active else time.monotonic() - _last}


def idle_for(seconds):
    state = snapshot()
    return not state["active"] and state["idle_seconds"] >= seconds
