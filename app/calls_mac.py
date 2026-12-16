"""Which apps are using the microphone right now? The Mac counterpart of calls.py (for "Take meeting notes?").

macOS 14 and later: Core Audio lists every process doing audio and says, for each one, whether it is taking input
right now, with its pid and bundle id (kAudioHardwarePropertyProcessObjectList). Reading these properties opens no
device and needs no microphone permission.

macOS 13 has no such list. There we ask whether any input device is running at all, and if one is, report the call
apps that are running. That can't tell which app holds the microphone, so it is only a best guess.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os

from macpool import pooled

# Bundle id (or its prefix: helper processes add ".helper", ".helper.Renderer"...) -> friendly name. Names match
# calls.py where both platforms have the app, so "Never ask for these apps" carries over.
CALL_BUNDLES = {
    "com.microsoft.teams2": "Teams", "com.microsoft.teams": "Teams",
    "us.zoom.xos": "Zoom", "us.zoom.CptHost": "Zoom", "us.zoom.ZoomPhone": "Zoom",
    "Cisco-Systems.Spark": "Webex", "com.webex.meetingmanager": "Webex", "com.cisco.webexmeetingsapp": "Webex",
    "com.tinyspeck.slackmacgap": "Slack", "com.hnc.Discord": "Discord", "com.skype.skype": "Skype",
    "net.whatsapp.WhatsApp": "WhatsApp", "desktop.WhatsApp": "WhatsApp",
    "org.whispersystems.signal-desktop": "Signal", "ru.keepcoder.Telegram": "Telegram", "org.telegram.desktop": "Telegram",
    "com.ringcentral.glip": "RingCentral", "com.ringcentral.RingCentral": "RingCentral",
    "com.logmein.GoToMeeting": "GoTo Meeting", "com.logmein.goto": "GoTo", "com.goto.GoTo": "GoTo",
    "com.amazon.Amazon-Chime": "Amazon Chime", "com.bluejeansnet.Blue": "BlueJeans",
    "com.facebook.archon": "Messenger", "com.facebook.Messenger": "Messenger", "im.riot.app": "Element",
    "org.jitsi.jitsi-meet": "Jitsi", "com.dialpad.desktop": "Dialpad", "com.apple.FaceTime": "FaceTime",
    "com.apple.avconferenced": "FaceTime",  # FaceTime's audio runs in this daemon, not in the FaceTime app
    "com.google.Chrome": "Chrome", "com.microsoft.edgemac": "Edge", "org.mozilla.firefox": "Firefox",
    "com.brave.Browser": "Brave", "com.operasoftware.Opera": "Opera", "com.vivaldi.Vivaldi": "Vivaldi",
    "company.thebrowser.Browser": "Arc", "com.apple.Safari": "Safari",
    "com.apple.WebKit.GPU": "Safari",  # Safari (and other WebKit apps) capture the microphone in WebKit's GPU process
}
BROWSERS = {"Edge", "Chrome", "Firefox", "Brave", "Opera", "Vivaldi", "Arc", "Safari"}


def app_for_bundle(bundle_id: str) -> str | None:
    """The friendly call-app name for a bundle id, its helpers included ("com.google.Chrome.helper" -> "Chrome")."""
    bundle_id = (bundle_id or "").strip()
    if not bundle_id:
        return None
    best = None
    for known, name in CALL_BUNDLES.items():
        if (bundle_id == known or bundle_id.startswith(known + ".")) and (best is None or len(known) > len(best[0])):
            best = (known, name)
    return best[1] if best else None


# --------------------------------------------------------------------------- Core Audio through ctypes


def fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


SYSTEM_OBJECT = 1
SCOPE_GLOBAL, SCOPE_INPUT = fourcc("glob"), fourcc("inpt")
ELEMENT_MAIN = 0
PROCESS_OBJECT_LIST = fourcc("prs#")    # kAudioHardwarePropertyProcessObjectList (macOS 14)
PROCESS_PID = fourcc("ppid")            # kAudioProcessPropertyPID
PROCESS_BUNDLE_ID = fourcc("pbid")      # kAudioProcessPropertyBundleID (a CFString the caller releases)
PROCESS_IS_RUNNING_INPUT = fourcc("piri")  # kAudioProcessPropertyIsRunningInput
DEVICES = fourcc("dev#")                # kAudioHardwarePropertyDevices
DEVICE_STREAMS = fourcc("stm#")         # kAudioDevicePropertyStreams
DEVICE_RUNNING_SOMEWHERE = fourcc("gone")  # kAudioDevicePropertyDeviceIsRunningSomewhere


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


_ca = _cf = None


def _libs():
    global _ca, _cf
    if _ca is None:
        ca = ctypes.CDLL(ctypes.util.find_library("CoreAudio") or "/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation")
                         or "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        for fn in (ca.AudioObjectGetPropertyDataSize,):
            fn.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_uint32)]
            fn.restype = ctypes.c_int32
        ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32,
                                                  ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        ca.AudioObjectGetPropertyData.restype = ctypes.c_int32
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        _ca, _cf = ca, cf
    return _ca, _cf


def _size(obj: int, selector: int, scope=SCOPE_GLOBAL) -> int | None:
    ca, _ = _libs()
    size = ctypes.c_uint32(0)
    status = ca.AudioObjectGetPropertyDataSize(obj, ctypes.byref(_Address(selector, scope, ELEMENT_MAIN)), 0, None,
                                               ctypes.byref(size))
    return size.value if status == 0 else None


def _ids(obj: int, selector: int) -> list[int] | None:
    ca, _ = _libs()
    size = _size(obj, selector)
    if size is None:
        return None
    count = size // 4
    buf = (ctypes.c_uint32 * max(count, 1))()
    n = ctypes.c_uint32(count * 4)
    status = ca.AudioObjectGetPropertyData(obj, ctypes.byref(_Address(selector, SCOPE_GLOBAL, ELEMENT_MAIN)), 0, None,
                                           ctypes.byref(n), buf)
    return list(buf[:n.value // 4]) if status == 0 else None


def _u32(obj: int, selector: int, scope=SCOPE_GLOBAL) -> int | None:
    ca, _ = _libs()
    value, n = ctypes.c_uint32(0), ctypes.c_uint32(4)
    status = ca.AudioObjectGetPropertyData(obj, ctypes.byref(_Address(selector, scope, ELEMENT_MAIN)), 0, None,
                                           ctypes.byref(n), ctypes.byref(value))
    return value.value if status == 0 else None


def _string(obj: int, selector: int) -> str:
    ca, cf = _libs()
    ref, n = ctypes.c_void_p(), ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
    if ca.AudioObjectGetPropertyData(obj, ctypes.byref(_Address(selector, SCOPE_GLOBAL, ELEMENT_MAIN)), 0, None,
                                     ctypes.byref(n), ctypes.byref(ref)) != 0 or not ref.value:
        return ""
    try:
        buf = ctypes.create_string_buffer(512)
        return buf.value.decode("utf-8", "replace") if cf.CFStringGetCString(ref, buf, len(buf), 0x08000100) else ""
    finally:
        cf.CFRelease(ref)


# --------------------------------------------------------------------------- the answer


def _process_users() -> list[dict] | None:
    """macOS 14+: one row per process with an active input stream. None when this macOS has no process list."""
    processes = _ids(SYSTEM_OBJECT, PROCESS_OBJECT_LIST)
    if processes is None:
        return None
    out, seen = [], set()
    for proc in processes:
        if not _u32(proc, PROCESS_IS_RUNNING_INPUT):
            continue
        pid = _u32(proc, PROCESS_PID) or 0
        if not pid or pid in seen:
            continue
        seen.add(pid)
        bundle = _string(proc, PROCESS_BUNDLE_ID)
        out.append({"pid": pid, "exe": bundle, "name": bundle.lower(), "app": app_for_bundle(bundle)})
    return out


def input_device_running() -> bool:
    """Some device with inputs is running for some process (the macOS 13 fallback)."""
    for dev in _ids(SYSTEM_OBJECT, DEVICES) or []:
        if (_size(dev, DEVICE_STREAMS, SCOPE_INPUT) or 0) > 0 and _u32(dev, DEVICE_RUNNING_SOMEWHERE):
            return True
    return False


@pooled
def running_apps() -> list[tuple[int, str]]:
    """(pid, bundle id) of every running app with a bundle id."""
    from AppKit import NSWorkspace
    return [(int(a.processIdentifier()), str(a.bundleIdentifier())) for a in NSWorkspace.sharedWorkspace().runningApplications()
            if a.bundleIdentifier()]


def _fallback_users() -> list[dict]:
    if not input_device_running():
        return []
    out = []
    for pid, bundle in running_apps():
        app = app_for_bundle(bundle)
        if app and app not in BROWSERS:  # a running browser says nothing about a call on macOS 13
            out.append({"pid": pid, "exe": bundle, "name": bundle.lower(), "app": app, "guess": True})
    return out


@pooled
def mic_users() -> list[dict]:
    """[{pid, exe, name, app}] for every process taking microphone input right now (calls.py's shape; exe is the
    bundle id). Our own process is left to the caller, as on Windows."""
    users = _process_users()
    return _fallback_users() if users is None else users


if __name__ == "__main__":
    import json
    print(json.dumps(mic_users(), indent=1))
    print("pid", os.getpid())
