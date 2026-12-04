"""Which apps are using the microphone right now? (for "Take meeting notes?" when a call starts)

Asks the Windows audio engine directly: every active capture session on every microphone, with its process.
(The ConsentStore registry keys that older tools read are no longer updated on current Windows 11 builds.)
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os

from wasapi_loopback import CLSCTX_ALL, CLSID_MMDeviceEnumerator, GUID, IID_IMMDeviceEnumerator, _release, _vcall, ole32

c_void_p = ctypes.c_void_p
IID_IAudioSessionManager2 = GUID.of("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_IAudioSessionControl2 = GUID.of("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
E_CAPTURE, DEVICE_STATE_ACTIVE, SESSION_ACTIVE = 1, 1, 1

# exe name -> friendly name. Browsers count because Meet / Teams web / Zoom web run there.
CALL_APPS = {
    "ms-teams.exe": "Teams", "teams.exe": "Teams", "msteams.exe": "Teams", "lync.exe": "Skype for Business",
    "zoom.exe": "Zoom", "cpthost.exe": "Zoom", "webex.exe": "Webex", "ciscocollabhost.exe": "Webex", "atmgr.exe": "Webex",
    "slack.exe": "Slack", "discord.exe": "Discord", "skype.exe": "Skype", "whatsapp.exe": "WhatsApp",
    "whatsapp.root.exe": "WhatsApp", "signal.exe": "Signal", "telegram.exe": "Telegram", "ringcentral.exe": "RingCentral",
    "g2mcomm.exe": "GoTo Meeting", "gotomeeting.exe": "GoTo Meeting", "goto.exe": "GoTo", "chime.exe": "Amazon Chime",
    "bluejeans.exe": "BlueJeans", "phoneexperiencehost.exe": "Phone Link", "facebook messenger.exe": "Messenger",
    "messenger.exe": "Messenger", "element.exe": "Element", "jitsi meet.exe": "Jitsi", "dialpad.exe": "Dialpad",
    "msedge.exe": "Edge", "chrome.exe": "Chrome", "firefox.exe": "Firefox", "brave.exe": "Brave", "opera.exe": "Opera",
    "vivaldi.exe": "Vivaldi", "arc.exe": "Arc",
}
BROWSERS = {"Edge", "Chrome", "Firefox", "Brave", "Opera", "Vivaldi", "Arc"}

kernel32 = ctypes.windll.kernel32
kernel32.OpenProcess.restype = wt.HANDLE


def exe_of(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(len(buf))
        return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        kernel32.CloseHandle(h)


def mic_users() -> list[dict]:
    """[{pid, exe, name, app}] for every process with an ACTIVE capture session right now."""
    ole32.CoInitializeEx(None, 0)
    enum, coll = c_void_p(), c_void_p()
    out, seen = [], set()
    hr = ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL,
                                ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(enum))
    if hr < 0:
        raise OSError(f"CoCreateInstance failed 0x{hr & 0xFFFFFFFF:08X}")
    try:
        _vcall(enum, 3, E_CAPTURE, DEVICE_STATE_ACTIVE, ctypes.byref(coll),
               argtypes=(ctypes.c_int, wt.DWORD, ctypes.POINTER(c_void_p)))  # EnumAudioEndpoints
        count = wt.UINT()
        _vcall(coll, 3, ctypes.byref(count), argtypes=(ctypes.POINTER(wt.UINT),))
        for d in range(count.value):
            dev, mgr, senum = c_void_p(), c_void_p(), c_void_p()
            try:
                _vcall(coll, 4, d, ctypes.byref(dev), argtypes=(wt.UINT, ctypes.POINTER(c_void_p)))
                _vcall(dev, 3, ctypes.byref(IID_IAudioSessionManager2), CLSCTX_ALL, None, ctypes.byref(mgr),
                       argtypes=(ctypes.POINTER(GUID), wt.DWORD, c_void_p, ctypes.POINTER(c_void_p)))
                _vcall(mgr, 5, ctypes.byref(senum), argtypes=(ctypes.POINTER(c_void_p),))  # GetSessionEnumerator
                n = ctypes.c_int()
                _vcall(senum, 3, ctypes.byref(n), argtypes=(ctypes.POINTER(ctypes.c_int),))
                for i in range(n.value):
                    ctl, ctl2 = c_void_p(), c_void_p()
                    try:
                        _vcall(senum, 4, i, ctypes.byref(ctl), argtypes=(ctypes.c_int, ctypes.POINTER(c_void_p)))
                        state = ctypes.c_int()
                        _vcall(ctl, 3, ctypes.byref(state), argtypes=(ctypes.POINTER(ctypes.c_int),))  # GetState
                        if state.value != SESSION_ACTIVE:
                            continue
                        _vcall(ctl, 0, ctypes.byref(IID_IAudioSessionControl2), ctypes.byref(ctl2),
                               argtypes=(ctypes.POINTER(GUID), ctypes.POINTER(c_void_p)))  # QueryInterface
                        pid = wt.DWORD()
                        try:
                            _vcall(ctl2, 14, ctypes.byref(pid), argtypes=(ctypes.POINTER(wt.DWORD),))  # GetProcessId
                        except OSError:
                            continue  # multi-process session: no single owner
                        if not pid.value or pid.value in seen:
                            continue
                        seen.add(pid.value)
                        exe = exe_of(pid.value)
                        name = os.path.basename(exe).lower()
                        out.append({"pid": pid.value, "exe": exe, "name": name, "app": CALL_APPS.get(name)})
                    finally:
                        _release(ctl2)
                        _release(ctl)
            except OSError:
                continue
            finally:
                _release(senum)
                _release(mgr)
                _release(dev)
    finally:
        _release(coll)
        _release(enum)
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(mic_users(), indent=1))
