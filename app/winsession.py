"""Current-process Windows logon session monitor. Run watch on a dedicated thread.

check_available() returns an opaque process-local identity for one uninterrupted
ready interval. Compare it across authentication and at grant use. on_ready()
announces availability only. on_revoke() invalidates any grant and must also be
safe to call when there is none. Both callbacks run on the watcher thread.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
import logging
import math
import os
import sys
import threading
import time
from typing import Callable
from uuid import uuid4

_WM_QUERYENDSESSION = 0x0011
_WM_ENDSESSION = 0x0016
_WM_WTSSESSION_CHANGE = 0x02B1
_WM_CLOSE, _WM_DESTROY, _WM_NCDESTROY, _WM_QUIT = 0x10, 0x02, 0x82, 0x12
_CONSOLE_CONNECT, _CONSOLE_DISCONNECT, _REMOTE_CONNECT, _REMOTE_DISCONNECT = range(1, 5)
_LOGON, _LOGOFF, _LOCK, _UNLOCK = range(5, 9)
_TERMINATE = 0x0B
_POLL = 5.0
_AUDIT = 30.0
_MAX_AGE = 90.0
_guard = threading.Lock()
_current = None
_log = logging.getLogger(__name__)


def check_available() -> object | None:
    """Return the ready identity, or None while unverified (including a stale heartbeat).

    A scheduling stall alone may temporarily hide an identity. Verified continuity
    restores it. A real session boundary or a failed audit permanently retires it.
    """
    with _guard:
        m = _current
        if m is not None and not m.stop.is_set() and time.monotonic() < m.expires:
            return m.identity
        return None


def request_stop(stop: threading.Event) -> None:
    """Set stop and wake its message pump immediately, including during idle waits."""
    stop.set()
    with _guard:
        m = _current
        if m is not None and m.stop is stop and m.wake is not None:
            m.wake()


class _Level1(c.Structure):
    # Only numeric session fields are read. Keep the SDK's WCHAR arrays opaque.
    _fields_ = [("session", w.DWORD), ("state", c.c_int), ("flags", w.LONG),
                ("_names", w.WCHAR * (33 + 21 + 18)), ("logon", c.c_int64),
                ("connect", c.c_int64), ("disconnect", c.c_int64),
                ("_other_times", c.c_int64 * 2), ("_counters", w.DWORD * 6)]


class _InfoEx(c.Structure):
    _fields_ = [("level", w.DWORD), ("data", _Level1)]


class _WindowClass(c.Structure):
    _fields_ = [("style", w.UINT), ("proc", c.c_void_p), ("class_extra", c.c_int),
                ("window_extra", c.c_int), ("instance", w.HINSTANCE), ("icon", w.HICON),
                ("cursor", w.HANDLE), ("brush", w.HBRUSH), ("menu", w.LPCWSTR),
                ("name", w.LPCWSTR)]


class _Message(c.Structure):
    _fields_ = [("hwnd", w.HWND), ("message", w.UINT), ("wparam", w.WPARAM),
                ("lparam", w.LPARAM), ("time", w.DWORD), ("point", w.POINT),
                ("private", w.DWORD)]


def _bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


def _require(result):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


class _Windows:
    def __init__(self):
        if sys.platform != "win32" or sys.getwindowsversion()[:2] < (6, 2):
            raise OSError("Unsupported WTS session flags")
        k, u, t = (c.WinDLL(name, use_last_error=True)
                   for name in ("kernel32", "user32", "wtsapi32"))
        self.instance = _require(_bind(k, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)(None))
        sid = w.DWORD()
        get_session = _bind(k, "ProcessIdToSessionId", w.BOOL, w.DWORD, c.POINTER(w.DWORD))
        _require(get_session(os.getpid(), c.byref(sid)))
        if not sid.value:
            raise OSError("Session zero is noninteractive")
        self.session = sid.value

        self.query = _bind(t, "WTSQuerySessionInformationW", w.BOOL, w.HANDLE, w.DWORD,
                           c.c_int, c.POINTER(c.c_void_p), c.POINTER(w.DWORD))
        self.free = _bind(t, "WTSFreeMemory", None, c.c_void_p)
        self.register = _bind(t, "WTSRegisterSessionNotification", w.BOOL, w.HWND, w.DWORD)
        self.unregister = _bind(t, "WTSUnRegisterSessionNotification", w.BOOL, w.HWND)
        self.register_class = _bind(u, "RegisterClassW", w.ATOM, c.POINTER(_WindowClass))
        self.unregister_class = _bind(u, "UnregisterClassW", w.BOOL, w.LPCWSTR, w.HINSTANCE)
        self.create = _bind(u, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR,
                            w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int,
                            w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
        self.post = _bind(u, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.destroy = _bind(u, "DestroyWindow", w.BOOL, w.HWND)
        self.default = _bind(u, "DefWindowProcW", c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.peek = _bind(u, "PeekMessageW", w.BOOL, c.POINTER(_Message), w.HWND,
                          w.UINT, w.UINT, w.UINT)
        self.dispatch = _bind(u, "DispatchMessageW", c.c_ssize_t, c.POINTER(_Message))
        self.wait = _bind(u, "MsgWaitForMultipleObjectsEx", w.DWORD, w.DWORD,
                          c.POINTER(w.HANDLE), w.DWORD, w.DWORD, w.DWORD)

    def state(self):
        ptr, size = c.c_void_p(), w.DWORD()
        _require(self.query(None, self.session, 25, c.byref(ptr), c.byref(size)))  # WTSSessionInfoEx
        try:
            if not ptr.value or size.value < c.sizeof(_InfoEx):
                raise OSError("Incomplete WTS session information")
            info = c.cast(ptr, c.POINTER(_InfoEx)).contents
            d = info.data
            if info.level != 1 or d.session != self.session or d.flags not in (0, 1):
                raise OSError("Unverified WTS session information")
            if not 0 <= d.state <= 9:
                raise OSError("Unknown WTS connection state")
            if d.state != 0 or d.flags != 1:  # WTSActive and WTS_SESSIONSTATE_UNLOCK
                return None
            if d.logon <= 0:
                raise OSError("Missing logon identity")
            return (d.logon, d.connect, d.disconnect)
        finally:
            self.free(ptr)


class _Monitor:
    def __init__(self, stop, on_revoke, on_ready):
        self.stop, self.on_revoke, self.on_ready = stop, on_revoke, on_ready
        self.identity = self.fingerprint = None
        self.expires = 0.0
        self.wake = None
        self.finished = self.locked = self.disconnected = self.ending = False
        self.revision = 0

    def revoke(self, force=False):
        with _guard:
            was_ready = self.identity is not None
            self.identity = self.fingerprint = None
            self.expires = 0.0
        if was_ready or force:
            self.on_revoke()

    def change(self, event):
        if event == _LOCK:
            self.locked = True
        elif event == _UNLOCK:
            self.locked = False
        elif event in (_CONSOLE_DISCONNECT, _REMOTE_DISCONNECT):
            self.disconnected = True
        elif event in (_CONSOLE_CONNECT, _REMOTE_CONNECT):
            self.disconnected = False
        elif event in (_LOGOFF, _TERMINATE):
            self.finished = True
        elif event != _LOGON:
            return
        self.revision += 1
        self.revoke()

    def sample(self, state, observed_at=None):
        if (state is None or self.finished or self.stop.is_set() or self.ending
                or self.locked or self.disconnected):
            self.revoke()
            return
        if observed_at is None:
            observed_at = time.monotonic()
        expires = observed_at + _MAX_AGE
        if self.fingerprint != state:
            self.revoke()
        with _guard:
            if self.stop.is_set() or time.monotonic() >= expires:
                return
            newly_ready = self.identity is None
            if newly_ready:
                self.identity = object()
            self.fingerprint, self.expires = state, expires
        if newly_ready:
            self.on_ready()


class _WindowsWatch:
    def __init__(self, api, monitor):
        self.api, self.monitor = api, monitor
        self.name = "MyRecallSession_" + uuid4().hex
        self.proc = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)(self.message)
        self.primary = self.standby = None
        self.window_cleanup = ExitStack()
        self.registered = set()
        self.destroyed = set()
        self.callback_error = None
        self.closing = False

    def message(self, hwnd, msg, wp, lp):
        m = self.monitor
        try:
            if msg == _WM_NCDESTROY:
                self.destroyed.add(hwnd)
            if not self.closing:
                if msg == _WM_WTSSESSION_CHANGE and lp == self.api.session:
                    m.change(wp)
                    return 0
                if msg == _WM_QUERYENDSESSION:
                    m.ending = True
                    m.revision += 1
                    m.revoke()
                    return 1  # Allow Windows to end the session.
                if msg == _WM_ENDSESSION:
                    m.ending = bool(wp)
                    m.finished |= bool(wp)
                    m.revision += 1
                    m.revoke()
                    return 0
                if msg in (_WM_CLOSE, _WM_DESTROY, _WM_NCDESTROY):
                    m.finished = True
                    m.revoke()
                    if msg == _WM_CLOSE:
                        return 0  # Unregister before destroying our windows.
            return self.api.default(hwnd, msg, wp, lp)
        except BaseException as exc:
            # ctypes cannot propagate exceptions through a native callback.
            self.callback_error = exc
            m.finished = True
            return int(msg == _WM_QUERYENDSESSION)

    def open(self, stack):
        a = self.api
        wc = _WindowClass(proc=c.cast(self.proc, c.c_void_p), instance=a.instance, name=self.name)
        _require(a.register_class(c.byref(wc)))
        stack.callback(lambda: _require(a.unregister_class(self.name, a.instance)))
        stack.enter_context(self.window_cleanup)
        self.primary = self.new_window(None)  # Top-level HWND receives shutdown broadcasts.
        stack.callback(self.unregister_all)
        self.subscribe(self.primary)
        with _guard:
            self.monitor.wake = lambda: a.post(self.primary, 0, 0, 0)  # WM_NULL

    def new_window(self, parent):
        hwnd = _require(self.api.create(0, self.name, None, 0, 0, 0, 0, 0, parent,
                                        None, self.api.instance, None))
        self.window_cleanup.callback(self.destroy, hwnd)
        return hwnd

    def destroy(self, hwnd):
        if hwnd not in self.destroyed:
            _require(self.api.destroy(hwnd))

    def unregister_all(self):
        with ExitStack() as stack:
            for hwnd in self.registered - self.destroyed:
                stack.callback(lambda h=hwnd: _require(self.api.unregister(h)))

    def subscribe(self, hwnd):
        _require(self.api.register(hwnd, 0))  # NOTIFY_FOR_THIS_SESSION
        self.registered.add(hwnd)

    def unsubscribe(self, hwnd):
        _require(self.api.unregister(hwnd))
        self.registered.remove(hwnd)

    def audit_registration(self):
        # WTS exposes no read-only test for an existing registration. Releasing
        # our reference detects its loss. Cover that brief interval with a second
        # subscription and keep its HWND alive for messages already in flight.
        if self.standby is None:
            self.standby = self.new_window(-3)  # HWND_MESSAGE
        self.subscribe(self.standby)
        self.unsubscribe(self.primary)
        self.subscribe(self.primary)
        self.unsubscribe(self.standby)

    def pump(self):
        msg = _Message()
        for _ in range(64):  # Bound a busy queue so stop and verification still run.
            if not self.api.peek(c.byref(msg), None, 0, 0, 1):  # PM_REMOVE, also dispatches sent messages
                if self.callback_error is not None:
                    raise self.callback_error
                return True
            if msg.message == _WM_QUIT:
                self.monitor.finished = True
                break
            self.api.dispatch(c.byref(msg))
            if self.monitor.finished:
                break
        if self.callback_error is not None:
            raise self.callback_error
        return False

    def run(self):
        m = self.monitor
        deadline, sampled_revision = 0.0, -1
        next_audit = time.monotonic() + _AUDIT
        while not m.finished and not m.stop.is_set():
            self.pump()
            if m.finished or m.stop.is_set():
                break
            due = time.monotonic() >= deadline
            if due or sampled_revision != m.revision:
                if time.monotonic() >= next_audit:
                    self.audit_registration()
                    next_audit = time.monotonic() + _AUDIT
                revision = m.revision
                observed_at = time.monotonic()
                state = self.api.state()
                drained = self.pump()
                # Queued boundaries must be consumed before publishing this sample.
                if drained and revision == m.revision and time.monotonic() < next_audit:
                    m.sample(state, observed_at)
                    sampled_revision = revision
                else:
                    sampled_revision = -1
                if due:
                    deadline = time.monotonic() + _POLL
                continue
            ms = max(0, math.ceil((deadline - time.monotonic()) * 1000))
            # QS_ALLINPUT, MWMO_INPUTAVAILABLE. Wake for sent and posted messages.
            result = self.api.wait(0, None, ms, 0x04FF, 0x0004)
            if result not in (0, 258):  # WAIT_OBJECT_0 or WAIT_TIMEOUT
                raise c.WinError(c.get_last_error())


def watch(stop: threading.Event, on_revoke: Callable[[], None], on_ready: Callable[[], None]) -> None:
    """Block until stop, logoff, shutdown, or monitor failure. One watcher per process.

    A caller may start a fresh watcher after return. Stop and setup/monitor
    failure both clear availability and call on_revoke before resource teardown.
    request_stop(stop) wakes the pump. Plain stop.set() is seen by the next poll.
    """
    global _current
    m = _Monitor(stop, on_revoke, on_ready)
    with _guard:
        if _current is not None:
            raise RuntimeError("A Windows session watcher is already running")
        _current = m
    try:
        with ExitStack() as stack:
            try:
                if not stop.is_set():
                    native = _WindowsWatch(_Windows(), m)
                    stack.callback(setattr, native, "proc", None)
                    try:
                        native.open(stack)
                        native.run()
                    finally:
                        with _guard:
                            m.wake = None
                        native.closing = True
            finally:
                m.revoke(force=True)
    except OSError as exc:
        code = getattr(exc, "winerror", None)
        _log.warning("Windows session monitor unavailable%s", f" (Win32 error {code})" if code else "")
    finally:
        with _guard:
            _current = None
