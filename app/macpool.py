"""Autorelease pools for PyObjC calls made from Python threads.

Cocoa hands back most objects "autoreleased": they are freed when the thread's current autorelease pool drains.
A plain Python thread (and the main thread of a process without a run loop, like Capy's server) never drains
one, so every autoreleased object stays alive until the thread exits. For a thread that runs for days, such as
the screen history loop or the file indexer, that is a leak: each Vision OCR call kept about 6.6 MB (measured on
an M-series MacBook: 120 calls grew the process from 40 MB to 1.4 GB, and with a pool it levelled off near
640 MB), and each ScreenCaptureKit grab kept its image.

Wrap every function that talks to Cocoa with `@pooled` (or a block with `with pool():`). Returned PyObjC proxies
keep their own reference, so values are safe to use after the pool drains. Off macOS, or without PyObjC, both
are free no-ops.
"""
from __future__ import annotations

import contextlib
import functools
import sys
import threading

_objc = None
_checked = False
_idle_lookup = threading.Lock()


def _module():
    global _objc, _checked
    if not _checked:
        _checked = True
        if sys.platform == "darwin":
            try:
                import objc
                _objc = objc
            except ImportError:
                _objc = None
    return _objc


def pool():
    """A context manager that drains everything Cocoa autoreleased inside it."""
    objc = _module()
    return objc.autorelease_pool() if objc is not None else contextlib.nullcontext()


def pooled(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with pool():
            return fn(*args, **kwargs)
    return wrapper


def input_idle_seconds() -> float:
    """Seconds since the last keyboard or pointer input. PyObjC resolves each Quartz name on first use, and two
    threads doing that at once can raise KeyError, so every caller looks them up here, one at a time."""
    import Quartz
    with _idle_lookup:
        seconds, session, any_input = (Quartz.CGEventSourceSecondsSinceLastEventType,
                                       Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGAnyInputEventType)
    return float(seconds(session, any_input))
