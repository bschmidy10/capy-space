"""Read only the Core Audio peak for a supplied, same-user System32 Narrator PID.

Run with the native Windows Python. Output is one JSON object. Exit 0 means a
measurable session, 1 means no attributable sample (including access failure).
No sound samples, device names or session identifiers are collected.
"""
import argparse
import ctypes as c
import json
import os
import time
import uuid
from contextlib import ExitStack
from ctypes import wintypes as w

P = c.c_void_p
ptr = c.pointer


def bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args
    return fn


def guid(value):
    return ptr((c.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


ENUM_CLASS = guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
ENUM = guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
MANAGER = guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
CONTROL = guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
METER = guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")


def call(obj, slot, *args):
    table = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    fn = c.WINFUNCTYPE(w.LONG, P, *(type(arg) for arg in args))(table[slot])
    return fn(obj, *args)


def interface(stack, obj, slot, *args):
    result = P()
    if obj and call(obj, slot, *args, ptr(result)) == 0 and result:
        stack.callback(call, result, 2)  # IUnknown.Release
        return result
    return None


def items(collection, number):
    count = number()
    if collection and call(collection, 3, ptr(count)) == 0:  # GetCount
        for index in range(count.value):
            with ExitStack() as item:
                obj = interface(item, collection, 4, number(index))
                if obj:
                    yield obj


def single_owner(control, pid):
    owner = w.DWORD()
    # A shared session can return a *positive success code* and its creator PID.
    return control and call(control, 14, ptr(owner)) == 0 and owner.value == pid


def find_sessions(devices, pid, held):
    matched = []
    with ExitStack() as scan:
        # IMMDeviceEnumerator.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE)
        endpoints = interface(scan, devices, 3, c.c_int(0), w.DWORD(1))
        for device in items(endpoints, w.UINT):
            with ExitStack() as endpoint:
                manager = interface(endpoint, device, 3, MANAGER, w.DWORD(1), P())
                sessions = interface(endpoint, manager, 5)  # GetSessionEnumerator
                for session in items(sessions, c.c_int):
                    with ExitStack() as refs:
                        control = interface(refs, session, 0, CONTROL)
                        if single_owner(control, pid):
                            meter = interface(refs, session, 0, METER)
                            if meter:
                                held.enter_context(refs.pop_all())
                                matched.append((control, meter))
    return matched


def sample(control, meter, pid, alive):
    state, peak = c.c_int(), c.c_float()
    if not alive() or not single_owner(control, pid):
        return None
    if call(control, 3, ptr(state)) != 0 or state.value not in (0, 1):
        return None
    if call(meter, 3, ptr(peak)) != 0 or not 0 <= peak.value <= 1:
        return None
    if alive() and single_owner(control, pid):
        return peak.value, state.value == 1
    return None


def verified_target(pid, stack):
    k, a = c.windll.kernel32, c.windll.advapi32
    close = bind(k, "CloseHandle", w.BOOL, w.HANDLE)
    process = bind(k, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)(
        0x101000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    stack.callback(close, process)
    image, system = c.create_unicode_buffer(32768), c.create_unicode_buffer(32768)
    size = w.DWORD(len(image))
    query = bind(k, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, P)
    sysdir = bind(k, "GetSystemDirectoryW", w.UINT, w.LPWSTR, w.UINT)
    if not query(process, 0, image, ptr(size)) or not 0 < sysdir(system, len(system)) < len(system):
        return None
    if os.path.normcase(image.value) != os.path.normcase(os.path.join(system.value, "Narrator.exe")):
        return None

    # TokenUser SID and interactive SessionId must both match; deny on access failure.
    open_token = bind(a, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, P)
    info = bind(a, "GetTokenInformation", w.BOOL, w.HANDLE, c.c_int, P, w.DWORD, P)
    sids = []
    session_ids = []
    for handle in (process, bind(k, "GetCurrentProcess", w.HANDLE)()):
        token, needed, session_id = w.HANDLE(), w.DWORD(), w.DWORD()
        if not open_token(handle, 8, ptr(token)):  # TOKEN_QUERY
            return None
        stack.callback(close, token)
        if not info(token, 12, ptr(session_id), c.sizeof(session_id), ptr(needed)):
            return None
        session_ids.append(session_id.value)
        needed.value = 0
        info(token, 1, None, 0, ptr(needed))  # TokenUser size
        if not 0 < needed.value <= 4096:
            return None
        user = c.create_string_buffer(needed.value)
        if not info(token, 1, user, len(user), ptr(needed)):
            return None
        sids.append(user)  # SID_AND_ATTRIBUTES starts with PSID, pointing into user.
    equal = bind(a, "EqualSid", w.BOOL, P, P)
    if not session_ids[0] or session_ids[0] != session_ids[1]:
        return None
    if not equal(P.from_buffer(sids[0]), P.from_buffer(sids[1])):
        return None
    wait = bind(k, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
    return lambda: wait(process, 0) == 258  # WAIT_TIMEOUT, same process still alive


def observe(devices, pid, alive, seconds):
    peak, active = None, False
    deadline = time.monotonic() + seconds
    while alive() and time.monotonic() < deadline:
        with ExitStack() as held:
            matches = find_sessions(devices, pid, held)
            refresh = min(deadline, time.monotonic() + 0.5)
            while alive() and time.monotonic() < refresh:
                for control, meter in matches:
                    result = sample(control, meter, pid, alive)
                    if result is not None:
                        value, running = result
                        peak = value if peak is None else max(peak, value)
                        active |= running
                time.sleep(min(0.025, max(0, refresh - time.monotonic())))
    return {"peak": peak, "active": active, "no_session": peak is None}


def measure(pid, seconds):
    unavailable = {"peak": None, "active": False, "no_session": True}
    with ExitStack() as stack:
        alive = verified_target(pid, stack)
        if not alive or not alive():
            return unavailable
        ole = c.windll.ole32
        init = bind(ole, "CoInitializeEx", w.LONG, P, w.DWORD)
        if init(None, 0) not in (0, 1):
            return unavailable
        stack.callback(bind(ole, "CoUninitialize", None))
        create = bind(ole, "CoCreateInstance", w.LONG, P, P, w.DWORD, P, P)
        devices = P()
        if create(ENUM_CLASS, None, 1, ENUM, ptr(devices)) != 0 or not devices:
            return unavailable
        stack.callback(call, devices, 2)
        return observe(devices, pid, alive, seconds)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pid", type=int, required=True, help="current Windows Narrator process ID")
    cli.add_argument("--seconds", type=int, default=5, help="observation window, 1 to 30 seconds")
    args = cli.parse_args()
    if not 0 < args.pid <= 0xffffffff or not 1 <= args.seconds <= 30:
        cli.error("use a positive Windows PID and 1 to 30 seconds")
    result = measure(args.pid, args.seconds)
    print(json.dumps(result))
    raise SystemExit(int(result["no_session"]))
