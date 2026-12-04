"""A Windows Hello grant owned by a broker in the interactive logon session.

Only unlock() starts a broker. The pagefile-backed mapping selects an attempt.
Its manual-reset cancel event is never reset. Each grant check challenges the
live broker, which checks its WTS registration interval before replying.
All objects use the creating token's default DACL and the Windows Local namespace.
"""
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
import hmac
import mmap
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import threading
import time
import _winapi

_SCRIPT = Path(__file__).resolve()
_EMPTY = bytes(16)
_FAILURES = ("Error", "Canceled", "DeviceBusy", "RetriesExhausted",
             "DeviceNotPresent", "NotConfiguredForUser", "DisabledByPolicy")
_TIMEOUT = 258
_FOREVER = 0xffffffff


def _api(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, arguments
    return fn


_kernel = C.WinDLL("kernel32", use_last_error=True)
_create_mutex = _api(_kernel, "CreateMutexW", W.HANDLE, W.LPVOID, W.BOOL, W.LPCWSTR)
_release = _api(_kernel, "ReleaseMutex", W.BOOL, W.HANDLE)
_create_event = _api(_kernel, "CreateEventW", W.HANDLE, W.LPVOID, W.BOOL, W.BOOL, W.LPCWSTR)
_open_event = _api(_kernel, "OpenEventW", W.HANDLE, W.DWORD, W.BOOL, W.LPCWSTR)
_signal = _api(_kernel, "SetEvent", W.BOOL, W.HANDLE)
_token_info = _api(C.WinDLL("advapi32", use_last_error=True), "GetTokenInformation",
                   W.BOOL, W.HANDLE, W.DWORD, W.LPVOID, W.DWORD, C.POINTER(W.DWORD))
_wait = _winapi.WaitForSingleObject


def _check(value):
    if not value:
        raise C.WinError(C.get_last_error())
    return value


@contextmanager
def _handle(value):
    try:
        yield _check(value)
    finally:
        if value:
            _winapi.CloseHandle(value)


def _namespace():
    root = _SCRIPT.parent.parent
    key = (root / "data" / "token.txt").read_bytes().strip()
    if len(key) < 16:
        raise ValueError("Missing installation token")
    # TOKEN_STATISTICS starts with TokenId and AuthenticationId (two LUIDs).
    stats = C.create_string_buffer(128)
    _check(_token_info(-4, 10, stats, len(stats), C.byref(W.DWORD())))
    binding = os.fsencode(os.path.normcase(str(root))) + b"\0" + stats.raw[8:16]
    return "Local\\MyRecall.Hello." + hmac.digest(key, binding, "sha256").hex()


@contextmanager
def _gate(name):
    with _handle(_create_mutex(None, False, name + ".gate")) as mutex:
        # WAIT_ABANDONED also transfers ownership. Only a live broker can reply.
        if _wait(mutex, 5000) not in (0, 0x80):
            raise TimeoutError("Session broker busy")
        try:
            yield
        finally:
            _check(_release(mutex))


def _mapping(name):
    return mmap.mmap(-1, 2 * len(_EMPTY), tagname=name + ".current")


def _attempt(name, nonce):
    return name + "." + nonce.hex()


def _open(name):
    h = _open_event(0x100002, False, name)  # SYNCHRONIZE | EVENT_MODIFY_STATE
    if not h and C.get_last_error() != 2:
        raise C.WinError(C.get_last_error())
    return h


def _event(name, manual=True):
    return _handle(_create_event(None, manual, False, name))


def _status(name, current, nonce):
    """The caller holds the gate until this single-use challenge completes."""
    if nonce == _EMPTY or current[:16] != nonce:
        return "Canceled"
    attempt = _attempt(name, nonce)
    cancel = _open(attempt + ".cancel")
    if not cancel:
        return "Canceled"
    with _handle(cancel):
        if _wait(cancel, 0) == 0:
            return "Canceled"
        probe = _open(attempt + ".probe")
        if not probe:
            return "DeviceBusy"
        challenge = secrets.token_bytes(16)
        with _handle(probe), _event(attempt + challenge.hex()) as reply:
            current[16:] = challenge
            _check(_signal(probe))
            answer = _winapi.WaitForMultipleObjects([cancel, reply], False, 750)
            if _wait(cancel, 0) == 0:
                return "Canceled"
            return "Verified" if answer == 1 else "DeviceBusy"


def grant_id() -> bytes | None:
    """Identify the currently verified broker grant without starting one."""
    try:
        name = _namespace()
        with _gate(name + ".checks"), _mapping(name) as current:
            nonce = current[:16]
            return nonce if _status(name, current, nonce) == "Verified" else None
    except (OSError, ValueError):
        return None


def active() -> bool:
    """Check a live grant without starting a helper or prompting."""
    return grant_id() is not None


def revoke() -> None:
    """Fence an outstanding attempt or grant. Propagate failure to fence."""
    name = _namespace()
    with _gate(name), _mapping(name) as current:
        nonce = current[:16]
        if nonce != _EMPTY:
            cancel = _open(_attempt(name, nonce) + ".cancel")
            if cancel:
                with _handle(cancel):
                    _check(_signal(cancel))
            current[:16] = _EMPTY


def _broker_command():
    """Select a helper only after reserving a fresh, explicit unlock attempt."""
    native = _SCRIPT.parent.parent / "bin" / "capy-session-broker.exe"
    try:
        info = native.lstat()
    except FileNotFoundError:
        return [sys.executable, "-I", "-B", str(_SCRIPT), "--broker"]
    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("Invalid Windows Hello broker")
    return [str(native), "--broker"]


def _request(name, current, nonce, cancel):
    # Reserve before doing a slow probe. A raced manual lock fences this call,
    # including one that was trying to reuse the preceding grant.
    with _gate(name):
        previous = current[:16]
        pending = _open(_attempt(name, previous) + ".cancel") if previous != _EMPTY else None
        reuse = False
        if pending:
            with _handle(pending):
                reuse = _wait(pending, 0) == _TIMEOUT
        if not reuse:
            current[:16] = nonce
    if reuse:
        with _gate(name + ".checks"):
            return _status(name, current, previous)

    with _event(_attempt(name, nonce) + ".published") as published:
        proc = subprocess.Popen(_broker_command(),
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        # The caller can exit independently. A surviving caller reaps its helper.
        threading.Thread(target=proc.wait, daemon=True).start()
        with proc.stdin:
            proc.stdin.write(nonce)
        outcome = _winapi.WaitForMultipleObjects([cancel, int(proc._handle), published], False, 165_000)
        if outcome == 1:
            code = proc.wait()
            return _FAILURES[code - 1] if 1 <= code <= len(_FAILURES) else "Error"
        if outcome == 2:
            with _gate(name + ".checks"):
                return _status(name, current, nonce)
        return "Error" if outcome == _TIMEOUT else "Canceled"


def unlock() -> str:
    """An explicit unlock request. Only a currently live grant returns Verified."""
    try:
        name = _namespace()
        nonce = secrets.token_bytes(len(_EMPTY))
        attempt = _attempt(name, nonce)
        with _mapping(name) as current, _event(attempt + ".cancel") as cancel:
            result = None
            try:
                result = _request(name, current, nonce, cancel)
                return result
            finally:
                if result != "Verified":
                    _check(_signal(cancel))
    except (OSError, ValueError):
        return "Error"


def _contain_verifier():
    # Join a private, non-inheritable kill-on-close job BEFORE starting PowerShell.
    # The broker deliberately owns this one handle until process exit, including
    # abnormal exit. Windows automatically puts its verifier in the same job.
    class BasicLimits(C.Structure):
        _fields_ = [("times", C.c_int64 * 2), ("flags", W.DWORD),
                    ("working_set", C.c_size_t * 2), ("processes", W.DWORD),
                    ("affinity", C.c_size_t), ("priority", W.DWORD), ("schedule", W.DWORD)]

    class Limits(C.Structure):
        _fields_ = [("basic", BasicLimits), ("io", C.c_uint64 * 6), ("memory", C.c_size_t * 4)]

    create = _api(_kernel, "CreateJobObjectW", W.HANDLE, W.LPVOID, W.LPCWSTR)
    configure = _api(_kernel, "SetInformationJobObject", W.BOOL, W.HANDLE, C.c_int, W.LPVOID, W.DWORD)
    assign = _api(_kernel, "AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
    limits = Limits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    job = _check(create(None, None))
    try:
        _check(configure(job, 9, C.byref(limits), C.sizeof(limits)))
        _check(assign(job, -1))  # GetCurrentProcess()
    except BaseException:
        _winapi.CloseHandle(job)
        raise


_VERIFY_MS = 150_000


def _verify(cancel):
    system_dir = C.create_unicode_buffer(32768)
    get_directory = _api(_kernel, "GetSystemDirectoryW", W.UINT, W.LPWSTR, W.UINT)
    if _check(get_directory(system_dir, len(system_dir))) >= len(system_dir):
        raise OSError("Invalid Windows system directory")
    ps = Path(system_dir.value) / "WindowsPowerShell/v1.0/powershell.exe"
    if _wait(cancel, 0) == 0:
        return "Canceled"
    proc = subprocess.Popen([str(ps), "-NoProfile", "-ExecutionPolicy", "Bypass",
                             "-File", str(_SCRIPT.with_name("hello.ps1")), "verify",
                             "Unlock Capy Space to see your screen history, meeting notes and files"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        outcome = _winapi.WaitForMultipleObjects([cancel, int(proc._handle)], False, _VERIFY_MS)
        if outcome != 1:
            return "Canceled" if outcome == 0 else "Error"
        output, _ = proc.communicate(timeout=2)
        return output.strip().decode("ascii") if proc.returncode == 0 else "Error"
    finally:
        if proc.poll() is None:
            proc.terminate()  # Only the child we just launched, via its process handle.
        proc.wait(timeout=3)
        proc.stdout.close()


def _until(event, cancel, seconds):
    deadline = time.monotonic() + seconds
    while not event.is_set():
        if time.monotonic() >= deadline or _wait(cancel, 30) == 0:
            return False
    return _wait(cancel, 0) == _TIMEOUT


def _broker(nonce):
    # -I excludes the working directory and PYTHONPATH. Import only our sibling watcher.
    sys.path.insert(0, str(_SCRIPT.parent))
    import winsession

    name = _namespace()
    attempt = _attempt(name, nonce)
    with _mapping(name) as current:
        with _gate(name):
            if nonce == _EMPTY or current[:16] != nonce:
                return "Canceled"
            cancel = _open(attempt + ".cancel")
            if not cancel:
                return "Canceled"
        with _handle(cancel):
            _contain_verifier()
            stop, ready = threading.Event(), threading.Event()

            def listen():
                # Independent handle remains valid through watcher teardown.
                with _handle(_open(attempt + ".cancel")) as alarm:
                    def invalidate():
                        if not stop.is_set():
                            _check(_signal(alarm))
                    try:
                        winsession.watch(stop, invalidate, ready.set)
                    finally:
                        invalidate()

            watcher = threading.Thread(target=listen, daemon=True)
            watcher.start()
            try:
                if not _until(ready, cancel, 10):
                    return "Canceled"
                interval = winsession.check_available()
                if interval is None:
                    return "Canceled"
                result = _verify(cancel)
                if result != "Verified":
                    return result
                if winsession.check_available() is not interval:
                    return "Canceled"
                with _event(attempt + ".probe", manual=False) as probe:
                    with _event(attempt + ".published") as published:
                        _check(_signal(published))
                    while _winapi.WaitForMultipleObjects([cancel, probe], False, _FOREVER) == 1:
                        challenge = current[16:]
                        live = winsession.check_available()
                        if live is None:  # Deny this probe while a WTS sample is overdue.
                            continue
                        if current[:16] != nonce or live is not interval:
                            _check(_signal(cancel))
                            break
                        reply = _open(attempt + challenge.hex())
                        if reply:
                            with _handle(reply):
                                _check(_signal(reply))
                return "Canceled"
            finally:
                winsession.request_stop(stop)
                watcher.join(0.5)


if __name__ == "__main__":
    outcome = "Error"
    if sys.argv[1:] == ["--broker"]:
        request = sys.stdin.buffer.read(17)
        if len(request) == len(_EMPTY):
            outcome = _broker(request)
    sys.exit(1 + _FAILURES.index(outcome) if outcome in _FAILURES else 1)
