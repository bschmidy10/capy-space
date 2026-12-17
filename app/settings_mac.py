"""macOS side of the Settings agent (settings_agent.py): read and change a few settings, and System Settings pages.

Changed directly (each only after the user presses Apply, then read back to verify):
  Dark Mode        System Events appearance preferences (asks once for Automation permission)
  volume, mute     AppleScript `volume settings`
  brightness       DisplayServices on the built-in display (external displays keep their own buttons)
  Wi-Fi            networksetup
  Bluetooth        IOBluetooth controller power (asks once for Bluetooth permission)
  Do Not Disturb   macOS has no public switch for Focus, so Capy runs two shortcuts the user makes once in the
                   Shortcuts app ("Capy Focus On" / "Capy Focus Off", each one "Set Focus" action) and reads the
                   result back from the Focus database (~/Library/DoNotDisturb, readable with Full Disk Access).
Everything else opens the matching System Settings page (x-apple.systempreferences: URL, macOS 13 and later).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import re
import subprocess
from pathlib import Path

FOCUS_ON, FOCUS_OFF = "Capy Focus On", "Capy Focus Off"
FOCUS_DB = Path.home() / "Library" / "DoNotDisturb" / "DB" / "Assertions.json"

_P = "x-apple.systempreferences:"
_DISPLAYS = _P + "com.apple.Displays-Settings.extension"
_SOUND = _P + "com.apple.Sound-Settings.extension"
_PRIVACY = _P + "com.apple.settings.PrivacySecurity.extension"
_ACCESS = _P + "com.apple.Accessibility-Settings.extension"
_BATTERY = _P + "com.apple.Battery-Settings.extension"
_DOCK = _P + "com.apple.Desktop-Settings.extension"
_FOCUS = _P + "com.apple.Focus-Settings.extension"
_LOCK = _P + "com.apple.Lock-Screen-Settings.extension"

# settings_agent.CATALOG id -> (System Settings URL, Mac title or None to keep the catalog's).
# Catalog rows with no Mac twin (Windows Studio Effects, Recall, Start menu...) are left out of results on a Mac.
PAGES = {
    "theme": (_P + "com.apple.Appearance-Settings.extension", "Dark or light mode (Appearance)"),
    "brightness": (_DISPLAYS, None),
    "nightlight": (_DISPLAYS, "Night Shift"),
    "display": (_DISPLAYS, None),
    "multimon": (_DISPLAYS, "Arrange displays"),
    "hdr": (_DISPLAYS, None),
    "refresh": (_DISPLAYS, None),
    "volume": (_SOUND, None),
    "mute": (_SOUND, None),
    "sound_out": (_SOUND, None),
    "mic": (_SOUND, "Microphone (sound input)"),
    "mic_priv": (_PRIVACY + "?Privacy_Microphone", None),
    "cam_priv": (_PRIVACY + "?Privacy_Camera", None),
    "camera": (_PRIVACY + "?Privacy_Camera", "Camera access"),
    "location": (_PRIVACY + "?Privacy_LocationServices", "Location Services"),
    "bluetooth": (_P + "com.apple.BluetoothSettings", None),
    "wifi": (_P + "com.apple.wifi-settings-extension", None),
    "vpn": (_P + "com.apple.NetworkExtensionSettingsUI.NESettingsUIExtension", None),
    "hotspot": (_P + "com.apple.Sharing-Settings.extension", "Internet Sharing"),
    "proxy": (_P + "com.apple.Network-Settings.extension", "Network and proxies"),
    "battery": (_BATTERY, "Battery and Low Power Mode"),
    "energy": (_BATTERY, "Energy and battery"),
    "power": (_LOCK, "Screen and sleep timing"),
    "notifications": (_P + "com.apple.Notifications-Settings.extension", None),
    "dnd": (_FOCUS, "Do Not Disturb"),
    "focus": (_FOCUS, "Focus"),
    "wallpaper": (_P + "com.apple.Wallpaper-Settings.extension", "Wallpaper"),
    "lockscreen": (_LOCK, None),
    "taskbar": (_DOCK, "Dock"),
    "textsize": (_ACCESS + "?Display", None),
    "mouse": (_P + "com.apple.Mouse-Settings.extension", None),
    "touchpad": (_P + "com.apple.Trackpad-Settings.extension", "Trackpad"),
    "pointer": (_ACCESS + "?Display", "Pointer size and color"),
    "keyboard": (_P + "com.apple.Keyboard-Settings.extension", "Keyboard"),
    "language": (_P + "com.apple.Localization-Settings.extension", None),
    "datetime": (_P + "com.apple.Date-Time-Settings.extension", None),
    "printers": (_P + "com.apple.Print-Scan-Settings.extension", None),
    "defaults": (_DOCK, "Default web browser"),
    "apps": (_P + "com.apple.settings.Storage", "Apps and storage"),
    "startup": (_P + "com.apple.LoginItems-Settings.extension", "Login items"),
    "storage": (_P + "com.apple.settings.Storage", None),
    "update": (_P + "com.apple.Software-Update-Settings.extension", "Software Update"),
    "security": (_PRIVACY, "Privacy & Security"),
    "privacy": (_PRIVACY, None),
    "signin": (_P + "com.apple.Touch-ID-Settings.extension", "Touch ID & Password"),
    "accounts": (_P + "com.apple.Users-Groups-Settings.extension", "Users & Groups"),
    "backup": (_P + "com.apple.Time-Machine-Settings.extension", "Time Machine"),
    "recovery": (_P + "com.apple.Transfer-Reset-Settings.extension", "Transfer or Reset"),
    "about": (_P + "com.apple.SystemProfiler.AboutExtension", "About this Mac"),
    "narrator": (_ACCESS + "?VoiceOver", "VoiceOver"),
    "magnifier": (_ACCESS + "?Zoom", "Zoom"),
    "contrast": (_ACCESS + "?Display", "Increase contrast"),
    "captions": (_ACCESS + "?Captioning", None),
    "colorfilters": (_ACCESS + "?Display", None),
    "speech": (_P + "com.apple.Keyboard-Settings.extension", "Dictation"),
    "multitasking": (_DOCK, "Desktop & Dock (Stage Manager, Mission Control)"),
    "nearby": (_P + "com.apple.AirDrop-Handoff-Settings.extension", "AirDrop & Handoff"),
}

# What Apply can change on a Mac. Windows' power_mode is not here; Do Not Disturb is.
ACTIONS = ("theme", "brightness", "volume", "mute", "wifi", "bluetooth", "dnd")


def _run(args, timeout=10):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def _osascript(script: str) -> str:
    r = _run(["/usr/bin/osascript", "-e", script])
    if r.returncode:
        raise OSError(r.stderr.strip() or "osascript failed")
    return r.stdout.strip()


# --------------------------------------------------------------------------- Dark Mode
_APPEARANCE = 'tell application "System Events" to tell appearance preferences to '


def theme_dark() -> bool:
    out = _osascript(_APPEARANCE + "get dark mode")
    if out not in ("true", "false"):
        raise ValueError(f"unexpected dark mode reading {out!r}")
    return out == "true"


def set_theme(dark: bool):
    _osascript(_APPEARANCE + f"set dark mode to {'true' if dark else 'false'}")


# --------------------------------------------------------------------------- volume and mute
def parse_volume_settings(out: str):
    """'output volume:50, input volume:75, alert volume:100, output muted:false' -> (50, False).
    Some outputs (HDMI, many USB devices) report 'missing value': the Mac can't set their level."""
    fields = dict(p.split(":", 1) for p in (s.strip() for s in out.split(",")) if ":" in p)
    level, muted = fields.get("output volume", "").strip(), fields.get("output muted", "").strip()
    if not level.isdigit() or muted not in ("true", "false"):
        raise ValueError("This sound output doesn't let the Mac change its volume.")
    return int(level), muted == "true"


def volume():
    return parse_volume_settings(_osascript("get volume settings"))


def set_volume(v: int):
    _osascript(f"set volume output volume {max(0, min(100, int(v)))}")


def set_mute(m: bool):
    _osascript(f"set volume {'with' if m else 'without'} output muted")


# --------------------------------------------------------------------------- brightness (built-in display)
_ds = _cg = None


def _libs():
    global _ds, _cg
    if _ds is None:
        _cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        _cg.CGGetActiveDisplayList.argtypes = (ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32))
        _cg.CGDisplayIsBuiltin.argtypes = (ctypes.c_uint32,)
        _cg.CGDisplayIsBuiltin.restype = ctypes.c_bool
        _ds = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
        _ds.DisplayServicesGetBrightness.argtypes = (ctypes.c_uint32, ctypes.POINTER(ctypes.c_float))
        _ds.DisplayServicesSetBrightness.argtypes = (ctypes.c_uint32, ctypes.c_float)
    return _ds, _cg


def _builtin_display():
    _, cg = _libs()
    ids, n = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
    cg.CGGetActiveDisplayList(16, ids, ctypes.byref(n))
    for d in ids[:n.value]:
        if cg.CGDisplayIsBuiltin(d):
            return d
    return None


def brightness():
    ds, _ = _libs()
    d = _builtin_display()
    level = ctypes.c_float()
    if d is None or ds.DisplayServicesGetBrightness(d, ctypes.byref(level)) != 0:
        return None
    return round(level.value * 100)


def set_brightness(v: int):
    ds, _ = _libs()
    d = _builtin_display()
    if d is None:
        raise ValueError("Capy can only change the built-in display's brightness. Use your monitor's own buttons.")
    ds.DisplayServicesSetBrightness(d, ctypes.c_float(max(0, min(100, int(v))) / 100))


# --------------------------------------------------------------------------- Wi-Fi and Bluetooth
def wifi_device():
    """The Wi-Fi interface name from `networksetup -listallhardwareports` (usually en0)."""
    out = _run(["/usr/sbin/networksetup", "-listallhardwareports"]).stdout
    m = re.search(r"Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (\S+)", out)
    return m.group(1) if m else None


def wifi_on():
    dev = wifi_device()
    if not dev:
        return None
    out = _run(["/usr/sbin/networksetup", "-getairportpower", dev]).stdout.strip()
    return True if out.endswith(": On") else False if out.endswith(": Off") else None


def set_wifi(on: bool):
    dev = wifi_device()
    if not dev:
        raise ValueError("This Mac has no Wi-Fi interface.")
    _run(["/usr/sbin/networksetup", "-setairportpower", dev, "on" if on else "off"])


_bt = None


def _iobluetooth():
    global _bt
    if _bt is None:
        _bt = ctypes.CDLL("/System/Library/Frameworks/IOBluetooth.framework/IOBluetooth")
        _bt.IOBluetoothPreferenceGetControllerPowerState.restype = ctypes.c_int
        _bt.IOBluetoothPreferenceSetControllerPowerState.argtypes = (ctypes.c_int,)
    return _bt


def bluetooth_on():
    return bool(_iobluetooth().IOBluetoothPreferenceGetControllerPowerState())


def set_bluetooth(on: bool):
    _iobluetooth().IOBluetoothPreferenceSetControllerPowerState(1 if on else 0)


WIFI, BLUETOOTH = 1, 3  # the same kinds settings_agent.RADIO uses on Windows


def radio_state(kind: int):
    return wifi_on() if kind == WIFI else bluetooth_on() if kind == BLUETOOTH else None


def set_radio(kind: int, on: bool):
    (set_wifi if kind == WIFI else set_bluetooth)(on)


# --------------------------------------------------------------------------- Do Not Disturb (Focus)
def focus_on(db: Path = FOCUS_DB):
    """True while any Focus is turned on by hand (Control Center, a shortcut), False when none is, None when the
    Focus database can't be read (Capy Space needs Full Disk Access for ~/Library/DoNotDisturb)."""
    try:
        data = json.loads(db.read_text())
    except (OSError, ValueError):
        return None
    return any(entry.get("storeAssertionRecords") for entry in data.get("data") or [])


def _shortcuts():
    r = _run(["/usr/bin/shortcuts", "list"])
    return set(r.stdout.splitlines()) if r.returncode == 0 else set()


def set_focus(on: bool):
    name = FOCUS_ON if on else FOCUS_OFF
    if name not in _shortcuts():
        raise ValueError(f'macOS only lets apps change Focus through Shortcuts. Make two shortcuts in the Shortcuts app, '
                         f'"{FOCUS_ON}" and "{FOCUS_OFF}", each with one "Set Focus" action that turns Do Not Disturb '
                         f'on or off. Then press Apply again.')
    r = _run(["/usr/bin/shortcuts", "run", name], timeout=20)
    if r.returncode:
        raise ValueError(f'The "{name}" shortcut didn\'t finish. {r.stderr.strip()}'.strip())


def focus_unreadable_hint() -> str:
    return ("The Focus shortcut ran, but Capy can't read whether Do Not Disturb is on without Full Disk Access "
            "(System Settings › Privacy & Security › Full Disk Access › Capy Space). Check Control Center.")


def open_url(url: str):
    _run(["/usr/bin/open", url])
