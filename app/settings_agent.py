"""Capy Space Settings agent - describe what you want in plain words, get the right Windows or Mac setting.

Search: nomic-embed-text over a catalog of Windows settings (title + plain-English description + keywords),
combined with keyword overlap. A handful of settings can be changed directly, but only after the user presses
Apply in the UI (each change returns the previous value so it can be undone):
  theme (dark/light), brightness, volume, mute, bluetooth, wifi
Everything else opens the exact Settings page (ms-settings: URI).
On a Mac, settings_mac.py supplies the same readers and writers (plus Do Not Disturb, minus power mode) and the
matching System Settings page for each catalog row.
"""
from __future__ import annotations

import shieldlocal
import shieldpolicy

import asyncio
import ctypes
import hashlib
import json
import os
import re
import subprocess
import threading
import sys
import time
from osenv import profile_root

if sys.platform == "win32":
    import ctypes.wintypes as wt
    import winreg

import numpy as np

ROOT = profile_root()

# id, title, uri, description (how people describe the problem), action (optional)
CATALOG = [
    ("theme", "Dark or light mode", "ms-settings:colors", "dark mode, light mode, theme colors, screen too white at night, black background apps", "theme"),
    ("brightness", "Screen brightness", "ms-settings:display", "screen too bright, too dim, dark screen, brightness level, dim the display", "brightness"),
    ("nightlight", "Night light", "ms-settings:nightlight", "blue light filter, warmer colors at night, eye strain in the evening, yellow screen", None),
    ("display", "Display resolution and scale", "ms-settings:display", "text too small, everything too big, resolution, scaling, zoom level of the screen, orientation", None),
    ("multimon", "Multiple displays", "ms-settings:display", "second monitor, extend or duplicate screen, external display, projector", None),
    ("hdr", "HDR", "ms-settings:display-advancedgraphics", "HDR video, high dynamic range, washed out colors", None),
    ("refresh", "Refresh rate", "ms-settings:display-advanced", "refresh rate, 120Hz, smooth scrolling, motion", None),
    ("volume", "Sound volume", "ms-settings:sound", "too loud, too quiet, volume level, turn it up, turn it down, can't hear", "volume"),
    ("mute", "Mute sound", "ms-settings:sound", "mute, silence the computer, unmute, no sound", "mute"),
    ("sound_out", "Sound output device", "ms-settings:sound", "headphones, speakers, which device plays sound, audio output", None),
    ("mic", "Microphone", "ms-settings:sound", "microphone not working, input level, mic volume, people can't hear me", None),
    ("mic_priv", "Microphone permissions", "ms-settings:privacy-microphone", "which apps can use the microphone, block mic access", None),
    ("cam_priv", "Camera permissions", "ms-settings:privacy-webcam", "which apps can use the camera, webcam access, block camera", None),
    ("location", "Location", "ms-settings:privacy-location", "location services, GPS, apps knowing where I am", None),
    ("studio", "Windows Studio Effects (camera)", "ms-settings:camera", "blur my background on video calls, background blur, eye contact, automatic framing, keep me centered, portrait light, webcam effects", None),
    ("voiceclarity", "Voice clarity (Studio Effects)", "ms-settings:sound", "reduce background noise on calls, noise cancellation, voice focus, echo", None),
    ("camera", "Camera settings", "ms-settings:camera", "webcam brightness, camera not working, default camera, video call camera", None),
    ("bluetooth", "Bluetooth", "ms-settings:bluetooth", "bluetooth on off, pair headphones, connect mouse, wireless devices", "bluetooth"),
    ("wifi", "Wi-Fi", "ms-settings:network-wifi", "wifi on off, wireless internet, connect to network, internet not working", "wifi"),
    ("airplane", "Airplane mode", "ms-settings:network-airplanemode", "airplane mode, flight mode, turn off all wireless", None),
    ("vpn", "VPN", "ms-settings:network-vpn", "vpn connection, private network tunnel", None),
    ("hotspot", "Mobile hotspot", "ms-settings:network-mobilehotspot", "share internet, hotspot, tether", None),
    ("proxy", "Proxy", "ms-settings:network-proxy", "proxy server settings", None),
    ("capypower", "Capy power mode", "ms-settings:batterysaver", "power mode, battery saver mode, save battery, make the battery last longer, max performance, full speed, cooler and quieter, limit power use, balanced power, battery efficiency", "power_mode"),
    ("battery", "Battery and power mode", "ms-settings:batterysaver", "battery saver, battery life, power mode, best performance, battery draining fast", None),
    ("power", "Screen and sleep timeouts", "ms-settings:powersleep", "screen turns off too quickly, sleep after, lid close, stay awake", None),
    ("energy", "Energy recommendations", "ms-settings:energyrecommendations", "save energy, energy saver, reduce power use", None),
    ("notifications", "Notifications", "ms-settings:notifications", "too many notifications, popups, banners, app alerts", None),
    ("dnd", "Do not disturb", "ms-settings:notifications", "do not disturb, focus, silence notifications, quiet hours", None),
    ("focus", "Focus sessions", "ms-settings:quiethours", "focus session, concentrate, timer", None),
    ("wallpaper", "Desktop background", "ms-settings:personalization-background", "wallpaper, desktop picture, background image, slideshow", None),
    ("lockscreen", "Lock screen", "ms-settings:lockscreen", "lock screen picture, lock screen status", None),
    ("taskbar", "Taskbar", "ms-settings:taskbar", "taskbar icons, center or left aligned start, hide taskbar, widgets button, search box", None),
    ("start", "Start menu", "ms-settings:personalization-start", "start menu layout, recommended files, pinned apps", None),
    ("fonts", "Fonts", "ms-settings:fonts", "install fonts, font list", None),
    ("textsize", "Text size", "ms-settings:easeofaccess-display", "make text bigger, larger font, hard to read", None),
    ("mouse", "Mouse", "ms-settings:mousetouchpad", "mouse speed, pointer speed, scroll direction, primary button", None),
    ("touchpad", "Touchpad", "ms-settings:devices-touchpad", "touchpad gestures, tap to click, scrolling direction, trackpad sensitivity", None),
    ("pointer", "Mouse pointer size and color", "ms-settings:easeofaccess-mousepointer", "bigger cursor, cursor color, can't see the pointer", None),
    ("keyboard", "Typing and keyboard", "ms-settings:typing", "autocorrect, text suggestions, touch keyboard, typing settings", None),
    ("language", "Language and region", "ms-settings:regionlanguage", "display language, keyboard layout, add language, region format", None),
    ("datetime", "Date and time", "ms-settings:dateandtime", "wrong time, time zone, set clock, date format", None),
    ("printers", "Printers and scanners", "ms-settings:printers", "add printer, printer not working, scanner", None),
    ("usb", "USB", "ms-settings:usb", "usb notifications, usb devices", None),
    ("defaults", "Default apps", "ms-settings:defaultapps", "default browser, open pdf with, which app opens files", None),
    ("apps", "Installed apps", "ms-settings:appsfeatures", "uninstall an app, remove program, installed software, app size", None),
    ("startup", "Startup apps", "ms-settings:startupapps", "apps that start with windows, slow startup, launch at login", None),
    ("storage", "Storage", "ms-settings:storagesense", "disk full, free up space, storage sense, delete temporary files", None),
    ("update", "Windows Update", "ms-settings:windowsupdate", "check for updates, update windows, restart to update, pause updates", None),
    ("security", "Windows Security", "ms-settings:windowsdefender", "antivirus, virus scan, firewall, defender, security", None),
    ("privacy", "Privacy and permissions", "ms-settings:privacy", "app permissions, privacy, diagnostic data, tracking", None),
    ("signin", "Sign-in options", "ms-settings:signinoptions", "password, PIN, Windows Hello, face login, fingerprint", None),
    ("accounts", "Your account", "ms-settings:yourinfo", "account picture, Microsoft account, profile", None),
    ("backup", "Backup", "ms-settings:backup", "back up files, OneDrive backup, restore", None),
    ("recovery", "Recovery", "ms-settings:recovery", "reset this PC, go back, advanced startup, fix problems", None),
    ("troubleshoot", "Troubleshoot", "ms-settings:troubleshoot", "something not working, troubleshooter, fix problems", None),
    ("about", "About this PC", "ms-settings:about", "pc name, specs, how much RAM, processor, windows version, rename pc", None),
    ("narrator", "Narrator", "ms-settings:easeofaccess-narrator", "screen reader, read text aloud, narrator", None),
    ("magnifier", "Magnifier", "ms-settings:easeofaccess-magnifier", "zoom in on part of the screen, magnify", None),
    ("contrast", "Contrast themes", "ms-settings:easeofaccess-highcontrast", "high contrast, hard to see colors", None),
    ("captions", "Live captions settings", "ms-settings:easeofaccess-closedcaptioning", "caption style, subtitles appearance", None),
    ("colorfilters", "Color filters", "ms-settings:easeofaccess-colorfilter", "color blind, grayscale, invert colors", None),
    ("speech", "Speech and voice typing", "ms-settings:speech", "voice typing, dictation, speech recognition", None),
    ("gaming", "Game mode", "ms-settings:gaming-gamemode", "game mode, gaming performance", None),
    ("clipboard", "Clipboard history", "ms-settings:clipboard", "clipboard history, copy paste history, sync clipboard", None),
    ("multitasking", "Multitasking and snap", "ms-settings:multitasking", "snap windows, side by side, alt tab, virtual desktops", None),
    ("nearby", "Nearby sharing", "ms-settings:crossdevice", "share files with nearby devices, phone link", None),
    ("phone", "Mobile devices", "ms-settings:mobile-devices", "connect my phone, phone link, android, iphone", None),
    ("recall", "Recall and snapshots (Windows)", "ms-settings:privacy-recall", "windows recall snapshots, screen history settings", None),
]

_index = None
_lock = threading.Lock()


def _embed(cfg, texts):
    import urllib.request
    import embedfmt
    body = json.dumps({"input": embedfmt.adapt(texts, cfg.get("embed_model", ""))}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{cfg['embed_port']}/v1/embeddings", body, {"Content-Type": "application/json"})
    with shieldlocal.open_model(req, timeout=60) as r:
        data = json.loads(r.read())["data"]
    v = np.array([d["embedding"] for d in sorted(data, key=lambda d: d["index"])], dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)


def _docs():
    return [f"search_document: {t}. {d}" for _, t, _, d, _ in CATALOG]


def index(cfg) -> np.ndarray:
    global _index
    with _lock:
        if _index is None:
            key = hashlib.sha1(("\n".join(_docs()) + cfg.get("embed_model", "")).encode()).hexdigest()[:12]  # per model
            cache = ROOT / "data" / f"settings_emb_{key}.npy"
            if cache.exists():
                _index = np.load(cache)
            else:
                _index = np.vstack([_embed(cfg, _docs()[i:i + 16]) for i in range(0, len(CATALOG), 16)])
                np.save(cache, _index)
        return _index


def search(cfg, q: str, k: int = 5) -> list[dict]:
    q = q.strip()
    if not q:
        return []
    sims = index(cfg) @ _embed(cfg, [f"search_query: {q}"])[0]
    words = set(re.findall(r"[a-z]{3,}", q.lower()))
    scored = []
    for i, (sid, title, uri, desc, action) in enumerate(CATALOG):
        kw = set(re.findall(r"[a-z]{3,}", (title + " " + desc).lower()))
        scored.append((float(sims[i]) + 0.03 * len(words & kw), i))
    scored.sort(reverse=True)
    out = []
    for s, i in scored:
        if len(out) == k:
            break
        sid, title, uri, desc, action = CATALOG[i]
        if sys.platform == "darwin":
            if sid not in settings_mac.PAGES:
                continue
            uri, title = settings_mac.PAGES[sid][0], settings_mac.PAGES[sid][1] or title
            action = sid if sid in settings_mac.ACTIONS else None
        out.append({"id": sid, "title": title, "uri": uri, "description": desc, "action": action,
                    "score": round(s, 3), "suggest": suggest(action, q) if action else None})
    return out


def suggest(action: str, q: str):
    """Guess the value the user wants from their words (shown pre-filled; nothing changes until Apply)."""
    ql = q.lower()
    num = re.search(r"(\d{1,3})\s*%?", ql)
    on = bool(re.search(r"\b(on|enable|turn on|start|connect)\b", ql))
    off = bool(re.search(r"\b(off|disable|turn off|stop|disconnect)\b", ql))
    if action == "theme":
        if "light" in ql or "white" in ql:
            return "light"
        return "dark"
    if action in ("brightness", "volume"):
        if num:
            return max(0, min(100, int(num.group(1))))
        cur = _read(action)
        if cur is None:
            return None
        if re.search(r"too (bright|loud)|lower|down|dim|quieter|less|reduce", ql):
            return max(0, cur - 20)
        if re.search(r"too (dim|dark|quiet)|higher|up|brighter|louder|more|increase|can't hear|cannot hear", ql):
            return min(100, cur + 20)
        return cur
    if action == "mute":
        return not bool(re.search(r"unmute|can'?t hear|cannot hear|no sound|hear nothing|silent", ql))
    if action in ("bluetooth", "wifi", "dnd"):
        return False if off and not on else True
    if action == "power_mode":
        if re.search(r"windows default|reset|stop (limiting|managing)|turn off (capy'?s? )?power", ql):
            return "windows"
        if re.search(r"\b(max(imum)? (battery|saver)|battery saver|saver|lowest power|longest|as long as possible|low power|critical)\b", ql):
            return "saver"
        if re.search(r"\b(max(imum)? performance|full speed|faster|fastest|turbo|performance|gaming|boost)\b", ql):
            return "performance"
        if re.search(r"\b(balanced|normal|default)\b", ql):
            return "balanced"
        if re.search(r"\b(efficien\w*|battery|last longer|save power|cooler|quieter|limit)\b", ql):
            return "efficiency"
        return state().get("power_mode") or "efficiency"
    return None


# --------------------------------------------------------------------------- current state and actions


def _theme_dark() -> bool:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
        apps = winreg.QueryValueEx(k, "AppsUseLightTheme")[0]
        system = winreg.QueryValueEx(k, "SystemUsesLightTheme")[0]
        if apps != system or apps not in (0, 1):
            raise ValueError("The app and system themes differ.")
        return apps == 0


def _set_theme(dark: bool):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, 0 if dark else 1)
        winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, 0 if dark else 1)
    res = wt.DWORD()  # tell running apps the colour set changed
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 3000, ctypes.byref(res))


def _ps(cmd: str) -> str:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                          text=True, timeout=20, creationflags=0x08000000).stdout.strip()


def _brightness():
    out = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -EA Stop).CurrentBrightness")
    return int(out.splitlines()[0]) if out else None


def _set_brightness(v: int):
    _ps(f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -EA Stop) | "
        f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={int(v)}}} | Out-Null")


def _endpoint_volume():
    from wasapi_loopback import GUID, CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator, CLSCTX_ALL, _vcall, ole32
    ole32.CoInitializeEx(None, 0)
    enum, dev, vol = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL, ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(enum))
    _vcall(enum, 4, 0, 1, ctypes.byref(dev), argtypes=(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)))  # eRender, eMultimedia
    iid = GUID.of("5CDF2C82-841E-4546-9722-0CF74078229A")  # IAudioEndpointVolume
    _vcall(dev, 3, ctypes.byref(iid), CLSCTX_ALL, None, ctypes.byref(vol),
           argtypes=(ctypes.POINTER(GUID), wt.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)))
    return vol, _vcall


def _volume():
    vol, call = _endpoint_volume()
    level, muted = ctypes.c_float(), wt.BOOL()
    call(vol, 9, ctypes.byref(level), argtypes=(ctypes.POINTER(ctypes.c_float),))   # GetMasterVolumeLevelScalar
    call(vol, 15, ctypes.byref(muted), argtypes=(ctypes.POINTER(wt.BOOL),))         # GetMute
    return round(level.value * 100), bool(muted.value)


def _set_volume(v: int):
    vol, call = _endpoint_volume()
    call(vol, 7, ctypes.c_float(max(0, min(100, v)) / 100), None, argtypes=(ctypes.c_float, ctypes.c_void_p))


def _set_mute(m: bool):
    vol, call = _endpoint_volume()
    call(vol, 14, wt.BOOL(1 if m else 0), None, argtypes=(wt.BOOL, ctypes.c_void_p))


async def _radios():
    from winrt.windows.devices.radios import Radio
    return await Radio.get_radios_async()


def _radio_state(kind: int):
    for r in asyncio.run(_radios()):
        if int(r.kind) == kind:
            return {1: True, 2: False}.get(int(r.state))
    return None


def _set_radio(kind: int, on: bool):
    from winrt.windows.devices.radios import Radio, RadioState

    async def go():
        await Radio.request_access_async()
        for r in await Radio.get_radios_async():
            if int(r.kind) == kind:
                return await r.set_state_async(RadioState.ON if on else RadioState.OFF)
    asyncio.run(go())


RADIO = {"wifi": 1, "bluetooth": 3}

if sys.platform == "darwin":  # same names, Mac implementations; Windows code above stays unused
    import settings_mac
    from settings_mac import (theme_dark as _theme_dark, set_theme as _set_theme, brightness as _brightness,
                              set_brightness as _set_brightness, volume as _volume, set_volume as _set_volume,
                              set_mute as _set_mute, radio_state as _radio_state, set_radio as _set_radio)


def _read_power_mode():
    import powermodes
    mode, plan = powermodes.load()["mode"], powermodes.active_plan()
    if plan and (plan == powermodes.CAPY_PLAN) == (mode != "windows"):
        return mode
    return None


_READERS = {
    "theme": lambda: "dark" if _theme_dark() else "light",
    "brightness": lambda: _brightness(),
    "volume": lambda: _volume()[0],
    "mute": lambda: _volume()[1],
    "bluetooth": lambda: _radio_state(3),
    "wifi": lambda: _radio_state(1),
    "power_mode": _read_power_mode,
}
if sys.platform == "darwin":
    del _READERS["power_mode"]  # Mac power modes are not Windows power plans
    _READERS["dnd"] = lambda: settings_mac.focus_on()


def _read(action):
    try:
        return _READERS[action]()
    except Exception:
        return None


def state() -> dict:
    return {name: _read(name) for name in _READERS}


def _requested(action, value):
    if action in ("brightness", "volume"):
        if type(value) is int and 0 <= value <= 100:
            return value
    elif action in ("mute", "dnd", *RADIO):
        if type(value) is bool:
            return value
    elif action == "theme" and value in ("light", "dark"):
        return value
    elif action == "power_mode" and value in ("windows", "custom", "performance", "balanced", "efficiency", "saver"):
        return value
    raise ValueError(f"Unsupported value for {action}.")


def apply(action: str, value) -> dict:
    """Apply once, then verify only the requested setting. HTTP maps ValueError to 400."""
    if sys.platform not in ("win32", "darwin"):
        raise ValueError("Changing settings is only available on Windows and macOS for now.")
    if action not in _READERS:
        raise ValueError(f"Capy can't change {action.replace('_', ' ')} on this computer. Open its Settings page instead.")
    value = _requested(action, value)
    before = _read(action)
    if sys.platform == "darwin" and action == "brightness" and before is None:
        raise ValueError("Capy can only change the built-in display's brightness. Use your monitor's own buttons.")
    if action == "theme":
        _set_theme(value == "dark")
    elif action == "brightness":
        _set_brightness(value)
    elif action == "volume":
        _set_volume(value)
    elif action == "mute":
        _set_mute(value)
    elif action in RADIO:
        _set_radio(RADIO[action], value)
    elif action == "dnd":
        settings_mac.set_focus(value)
    elif action == "power_mode":
        import powermodes
        powermodes.apply({"mode": value})

    after = _read(action)
    for _ in range(10 if action == "dnd" else 1):  # Focus lands in its database a moment after the shortcut
        if after == value and type(after) == type(value):
            break
        time.sleep(0.2)
        after = _read(action)
    if action == "dnd" and after is None:
        raise ValueError(settings_mac.focus_unreadable_hint())
    if after != value or type(after) != type(value):
        observed = "unavailable" if after is None else str(after)
        raise ValueError(f"Couldn't verify {action}. Requested {value}. Read back {observed}.")
    return {"action": action, "requested": value, "before": before, "after": after, "outcome": "verified",
            "summary": f"Verified {action.replace('_', ' ')} is {after}."}


def open_page(uri: str):
    if sys.platform == "darwin":
        if uri not in {page for page, _ in settings_mac.PAGES.values()}:
            raise ValueError("invalid settings page")
        return settings_mac.open_url(uri)
    if uri not in {row[2] for row in CATALOG}:
        raise ValueError("invalid settings page")
    if sys.platform != "win32":
        raise ValueError("Opening Windows Settings pages is only available on Windows.")
    os.startfile(uri)
