"""Native overlay selection, package verification and one-shot command delivery."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from contextlib import ExitStack, contextmanager
import hashlib
import msvcrt
import os
import stat
import subprocess
import threading
import time
from functools import lru_cache
import logging
from pathlib import Path

_DLL = Path(__file__).resolve().parent.parent / "bin" / "capy_platform.dll"
ABSENT = 1
_UNAVAILABLE = 8
_ERRORS = {
    2: "invalid command",
    3: "ambiguous host",
    4: "target changed",
    5: "delivery unconfirmed",
    6: "command rejected",
    7: "unverified host",
    8: "controller unavailable",
    9: "controller error",
}
_log = logging.getLogger(__name__)


# Release pins are independent of the package being verified. Only the parent
# of this installed module supplies executable paths. Settings supply no code.
RUST_PINS = {
    "capy-overlay.exe": "f49bf335b7000be852bf1b1355e440aec0683d8bf019e1e64ee56f256b2250ae",
    "WebView2Loader.dll": "a0de1844933a10c898f833771a85f0ab9a0e3c745d4715f63d2d9730f9416025",
}
_BUNDLE = hashlib.sha256(b"".join(bytes.fromhex(v) for v in RUST_PINS.values())).hexdigest()[:16]
_INSTALL = Path(__file__).resolve().parents[1]
RUST_EXE = _INSTALL / "overlay" / "rust" / _BUNDLE / "capy-overlay.exe"
RUST_CLASS = "CapySpace.RustOverlay.1"
_RUST_CALL = threading.Lock()
_VIEWS = frozenset("home tools agent prefs meetings files clipboard capysend capyfind capyplugins capyshield".split())


def rust_selected():
    return os.environ.get("CAPY_OVERLAY_HOST") == "rust"


def plain_directory(path):
    entry = path.lstat()
    if entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISDIR(entry.st_mode):
        raise OSError("invalid overlay package directory")


def _api(lib, name, result, *args):
    fn = getattr(ctypes.WinDLL(lib, use_last_error=True), name)
    fn.argtypes, fn.restype = args, result
    return fn


_open_file = _api("kernel32", "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD,
                  wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
_close = _api("kernel32", "CloseHandle", wt.BOOL, wt.HANDLE)
_open_process = _api("kernel32", "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_image = _api("kernel32", "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD,
              wt.LPWSTR, ctypes.POINTER(wt.DWORD))
_find = _api("user32", "FindWindowExW", wt.HWND, wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
_desktop = _api("user32", "GetDesktopWindow", wt.HWND)
_class_name = _api("user32", "GetClassNameW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_title = _api("user32", "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_pid = _api("user32", "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
_allow_foreground = _api("user32", "AllowSetForegroundWindow", wt.BOOL, wt.DWORD)


@contextmanager
def _locked_file(path):
    # Deny write/delete sharing across verification and CreateProcess. Do not follow
    # a replacement file symlink. The CRT fd owns the handle after conversion.
    handle = _open_file(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise
    with os.fdopen(fd, "rb") as stream:
        yield stream


@contextmanager
def rust_package():
    parts = [RUST_EXE.parents[i] for i in (3, 2, 1, 0)]
    for path in parts:
        plain_directory(path)
    directory = RUST_EXE.parent
    if {p.name for p in directory.iterdir()} != set(RUST_PINS):
        raise OSError("unexpected overlay package contents")
    with ExitStack() as stack:
        for name, expected in RUST_PINS.items():
            p = directory / name
            entry = p.lstat()
            if entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISREG(entry.st_mode):
                raise OSError("invalid overlay package file")
            stream = stack.enter_context(_locked_file(p))
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise OSError("overlay package hash mismatch")
        yield RUST_EXE


def rust_window():
    """The one Rust receiver on this thread's desktop, or None. Reject lookalikes."""
    desktop = _desktop()
    if not desktop:
        raise OSError("Rust overlay desktop unavailable")
    hwnd = _find(desktop, None, RUST_CLASS, "Capy Space")
    if not hwnd:
        return None
    if _find(desktop, hwnd, RUST_CLASS, "Capy Space"):
        raise OSError("ambiguous Rust overlay")
    # USER32 searches case-insensitively. Bind the exact caption and class.
    name = ctypes.create_unicode_buffer(128)
    if (not _class_name(hwnd, name, len(name)) or name.value != RUST_CLASS
            or not _title(hwnd, name, len(name)) or name.value != "Capy Space"):
        raise OSError("unexpected Rust overlay window")
    pid = wt.DWORD()
    tid = _pid(hwnd, ctypes.byref(pid))
    h = _open_process(0x1000, False, pid.value) if tid else None
    if not h:
        raise OSError("unverified Rust overlay")
    try:
        size = wt.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        again = wt.DWORD()
        if not _image(h, 0, path, ctypes.byref(size)) or Path(path.value) != RUST_EXE or (
                _pid(hwnd, ctypes.byref(again)) != tid or again.value != pid.value):
            raise OSError("unexpected Rust overlay image")
        return hwnd
    finally:
        _close(h)


def rust_command(cmd, startup_url):
    verb, _, view = cmd.partition(" ")
    if cmd not in ("", "prep", "hide", "quit", "show", "toggle") and not (
            verb in ("show", "toggle") and view in _VIEWS):
        raise ValueError("invalid Rust overlay command")
    with _RUST_CALL, rust_package() as exe:
        hwnd = rust_window()
        if not hwnd and cmd in ("hide", "quit"):
            return
        if hwnd and not cmd:
            return
        args = [str(exe)]
        if not hwnd:
            args.append("--url=" + startup_url())
        args.extend(cmd.split())
        child = subprocess.Popen(args, cwd=exe.parent, creationflags=0x08000000)
        if verb in ("show", "toggle"):
            _allow_foreground(child.pid)
        if hwnd:
            # The executable validates and forwards to its own instance. Even a
            # timeout is terminal; a delayed command could already be queued.
            if child.wait(timeout=8) != 0:
                raise OSError("Rust overlay delivery unconfirmed")
            return
        # Serialize calls from hotkey threads through receiver publication. A
        # separate launcher racing us is resolved by the host instance mutex.
        until = time.monotonic() + 4
        while not rust_window():
            if child.poll() is not None or time.monotonic() >= until:
                raise OSError("Rust overlay startup unconfirmed")
            time.sleep(.01)


class _NotStaged(Exception):
    pass


@lru_cache(maxsize=1)
def _sender(path):
    try:
        path.stat()
    except FileNotFoundError:
        # Never cache a missing stage. A later call can use a newly installed DLL.
        raise _NotStaged from None
    # The loader only searches beside this absolute DLL and in System32.
    dll = ctypes.CDLL(str(path), winmode=0x100 | 0x800)
    send = dll.capy_overlay_send_v1
    send.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
    send.restype = ctypes.c_int32
    return send


def try_send(command: str) -> int | None:
    """None selects the unstaged Python implementation. Only ABSENT allows startup."""
    try:
        send = _sender(_DLL)
        if not isinstance(command, str) or len(command) > 63 or not command.isascii():
            result = 2
        else:
            wire = command.encode("ascii")
            result = send(wire, len(wire))
    except _NotStaged:
        return None
    except (AttributeError, OSError, ctypes.ArgumentError):
        # Includes a missing dependency/entry point in an existing installation.
        # The Win32 call may already have delivered the command.
        result = _UNAVAILABLE
    if result not in (0, ABSENT):
        _log.warning("Native overlay command stopped (%s)", _ERRORS.get(result, "unknown result"))
    return result
