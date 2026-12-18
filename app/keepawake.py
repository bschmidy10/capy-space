"""Keep awake: stop the computer (and, when it matters, the screen) from going to sleep, like Amphetamine or
PowerToys Awake.

Two ways to turn it on:
  * By hand, from the menu bar menu (Mac), the tray menu (Windows), the toolbox hotkey or Settings: indefinitely or
    for a while ("for 1 hour"). The session survives a restart of Capy's service until it ends.
  * By rule, checked every 15 s while Capy runs:
      downloads   a browser download is still being written to the Downloads folder (system stays awake, the
                  screen may sleep)
      apps        one of the chosen apps is open, Zoom by default (system and screen stay awake)
      presenting  a slideshow is playing full screen (Keynote or PowerPoint), Windows presentation mode is on, or
                  the Mac's displays are mirrored to a projector (system and screen stay awake)

It follows Capy's power settings: below the battery floor everything lets go so the computer can sleep and save
the battery, rules can be limited to "only while plugged in", and Capy's low-power mode (power.mode() == "saver":
energy saver, macOS Low Power Mode or the Max battery saver power mode) pauses the rules but not a session you
started yourself.

How it holds the computer awake. Nothing here changes a system setting, so nothing needs undoing if Capy quits:
  macOS    an IOKit power assertion (IOPMAssertionCreateWithName), the same thing `caffeinate` takes. macOS drops
           it by itself when this process ends. Closing a MacBook's lid still sleeps it unless an external display,
           keyboard and power are connected; that's macOS, not a setting Capy can lift without admin rights.
  Windows  SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED [| ES_DISPLAY_REQUIRED]) from one thread that
           lives as long as the hold; Windows drops it when that thread or process ends.
  Linux    `systemd-inhibit --what=idle:sleep` for as long as the hold lasts.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from osenv import profile_root

log = logging.getLogger("keepawake")
windll: Any = getattr(ctypes, "windll", None)  # Windows only
IS_MAC, IS_WINDOWS = sys.platform == "darwin", sys.platform == "win32"
STATE = profile_root() / "data" / "keep_awake.json"
TICK_S = 15

# Friendly app name -> process names to look for. Mac names are the executable or the .app's name; Windows names
# are .exe names. Anything else a person types is matched the same way, case-insensitively.
APP_CATALOG = {
    "Zoom": {"mac": ["zoom.us"], "win": ["zoom.exe"]},
    "Microsoft Teams": {"mac": ["Microsoft Teams", "MSTeams"], "win": ["ms-teams.exe", "teams.exe", "msteams.exe"]},
    "Webex": {"mac": ["Webex", "Cisco Webex Meetings"], "win": ["webex.exe", "ciscocollabhost.exe"]},
    "FaceTime": {"mac": ["FaceTime"], "win": []},
    "Slack": {"mac": ["Slack"], "win": ["slack.exe"]},
    "Discord": {"mac": ["Discord"], "win": ["discord.exe"]},
    "OBS": {"mac": ["OBS"], "win": ["obs64.exe", "obs.exe"]},
}
PRESENTERS_MAC = {"Keynote", "Microsoft PowerPoint"}
# Unfinished downloads: Chrome / Edge / Brave / Arc, Safari (a folder), Firefox, old Edge, Opera, aria2, qBittorrent
PARTIAL = (".crdownload", ".download", ".part", ".partial", ".opdownload", ".aria2", ".!qb")
PARTIAL_FRESH_S = 300  # an unfinished download counts while it was written to in the last 5 minutes
ANY_FRESH_S = 45  # any file in Downloads that changed this recently (a download that writes straight to its name)

DEFAULT: dict[str, Any] = {
    "manual": None,  # {"until": epoch seconds or 0 for indefinitely, "display": bool, "started": epoch}
    "rules": {"downloads": False, "apps": False, "presenting": False},
    "apps": ["Zoom"],
    "battery_floor": 10,  # on battery at or below this %, let the computer sleep (0 = never)
    "rules_on_battery": True,  # False: rules only while plugged in
    "pause_rules_in_low_power": True,
}
_lock = threading.RLock()
_cfg: list[dict] = [{}]  # the server's config, as last passed to tick()
_last: dict = {"active": False, "display": False, "reasons": [], "blocked": "", "t": 0.0}


# --------------------------------------------------------------------------- state

def load() -> dict:
    try:
        saved = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    s = {**DEFAULT, **(saved if isinstance(saved, dict) else {})}
    rules = s.get("rules")
    s["rules"] = {**DEFAULT["rules"], **(rules if isinstance(rules, dict) else {})}
    return s


def _save(s: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def _manual(s: dict, now: float) -> dict | None:
    m = s.get("manual")
    if not isinstance(m, dict):
        return None
    until = float(m.get("until") or 0)
    return None if until and until <= now else m


# --------------------------------------------------------------------------- what the user changes

def start(minutes: float | None = None, display: bool = True, now: float | None = None) -> dict:
    """Keep awake by hand: for `minutes` (None or 0 = until turned off)."""
    now = time.time() if now is None else now
    if minutes is not None:
        minutes = float(minutes)
        if not 0 <= minutes <= 7 * 24 * 60:
            raise ValueError("Choose up to 7 days.")
    with _lock:
        s = load()
        s["manual"] = {"until": now + minutes * 60 if minutes else 0, "display": bool(display), "started": now}
        _save(s)
    return tick(now=now)


def stop(now: float | None = None) -> dict:
    with _lock:
        s = load()
        s["manual"] = None
        _save(s)
    return tick(now=now)


def toggle(now: float | None = None) -> dict:
    """The toolbox hotkey: start indefinitely, or end the session you started."""
    return stop(now) if _manual(load(), time.time() if now is None else now) else start(None, now=now)


def configure(body: dict) -> dict:
    """Rules and power limits from Settings. Unknown keys are ignored; values are checked."""
    with _lock:
        s = load()
        rules = body.get("rules")
        if isinstance(rules, dict):
            for k in DEFAULT["rules"]:
                if k in rules:
                    if type(rules[k]) is not bool:
                        raise ValueError(f"Rule {k} must be on or off.")
                    s["rules"][k] = rules[k]
        if "apps" in body:
            apps = body["apps"]
            if not isinstance(apps, list) or len(apps) > 20 or not all(isinstance(a, str) for a in apps):
                raise ValueError("Choose up to 20 apps.")
            cleaned: list[str] = []
            for a in apps:
                a = a.strip()
                if a and len(a) <= 80 and a.lower() not in (c.lower() for c in cleaned):
                    cleaned.append(a)
            s["apps"] = cleaned
        if "battery_floor" in body:
            floor = body["battery_floor"]
            if type(floor) not in (int, float) or not 0 <= floor <= 90:
                raise ValueError("Choose a battery floor from 0 to 90%.")
            s["battery_floor"] = int(floor)
        for k in ("rules_on_battery", "pause_rules_in_low_power"):
            if k in body:
                if type(body[k]) is not bool:
                    raise ValueError(f"{k} must be on or off.")
                s[k] = body[k]
        _save(s)
    return tick()


# --------------------------------------------------------------------------- detectors

def downloads_dirs() -> list[Path]:
    out = []
    if IS_WINDOWS:
        try:
            out.append(_known_folder("{374DE290-123F-4565-9164-39C4925E467B}"))
        except OSError:
            pass
    out.append(Path.home() / "Downloads")
    seen, unique = set(), []
    for p in out:
        key = str(p).lower()
        if key not in seen and p.is_dir():
            seen.add(key)
            unique.append(p)
    return unique


def _newest_mtime(entry: os.DirEntry) -> float:
    """A file's mtime; for a Safari .download folder, its newest file's (the folder's own mtime doesn't move)."""
    try:
        t = entry.stat().st_mtime
        if entry.is_dir(follow_symlinks=False):
            with os.scandir(entry.path) as inner:
                for child in inner:
                    try:
                        t = max(t, child.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        pass
        return t
    except OSError:
        return 0.0


def active_download(dirs: list[Path] | None = None, now: float | None = None) -> str:
    """The name of a download in progress, or ''. Only the top level of Downloads is read, so this stays cheap."""
    now = time.time() if now is None else now
    for d in downloads_dirs() if dirs is None else dirs:
        try:
            with os.scandir(d) as it:
                for e in it:
                    name = e.name
                    if name.startswith("."):
                        continue
                    partial = name.lower().endswith(PARTIAL)
                    t = _newest_mtime(e) if partial else _mtime(e)
                    if now - t <= (PARTIAL_FRESH_S if partial else ANY_FRESH_S) and t <= now + 60:
                        return re.sub(r"\.(crdownload|download|part|partial|opdownload|aria2|!qb)$", "", name, flags=re.I)
        except OSError:
            continue
    return ""


def _mtime(e: os.DirEntry) -> float:
    try:
        return e.stat(follow_symlinks=False).st_mtime if e.is_file(follow_symlinks=False) else 0.0
    except OSError:
        return 0.0


def process_names() -> set[str]:
    """Lower-case names of running processes: executable names, and on a Mac the names of the .app bundles too."""
    names: set[str] = set()
    if IS_WINDOWS:
        for path in _win_process_paths():
            names.add(os.path.basename(path).lower())
        return names
    try:
        out = subprocess.run(["/bin/ps", "-axo", "comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return names
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        names.add(os.path.basename(line).lower())
        m = re.search(r"/([^/]+)\.app/Contents/MacOS/", line)
        if m:
            names.add(m.group(1).lower())
    return names


def open_apps(wanted: list[str], running: set[str] | None = None) -> list[str]:
    """Which of the chosen apps are open, by their friendly names."""
    running = process_names() if running is None else running
    side = "win" if IS_WINDOWS else "mac"
    found = []
    for app in wanted:
        cat = next((v for k, v in APP_CATALOG.items() if k.lower() == app.lower()), None)
        candidates = [n.lower() for n in (cat[side] if cat else [])]
        typed = app.lower()
        candidates += [typed, typed.removesuffix(".app")]
        if IS_WINDOWS and not typed.endswith(".exe"):
            candidates.append(typed + ".exe")
        if any(c and c in running for c in candidates):
            found.append(app)
    return found


def presenting() -> str:
    """What is being presented, or ''."""
    try:
        if IS_MAC:
            return _mac_presenting()
        if IS_WINDOWS:
            return _win_presenting()
    except Exception as e:  # a detector must never break the loop
        log.info("presenting check: %s", e)
    return ""


def _mac_presenting() -> str:
    import Quartz
    err, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
    displays = [Quartz.CGDisplayBounds(i) for i in (ids or [])[:count]] if not err else []
    for d in (ids or [])[:count] if not err else []:
        if Quartz.CGDisplayIsInMirrorSet(d):
            return "Displays are mirrored"
    # Owner names and bounds of on-screen windows need no Screen Recording permission (window titles would).
    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []
    for w in windows:
        owner = w.get("kCGWindowOwnerName") or ""
        if owner not in PRESENTERS_MAC:
            continue
        b = w.get("kCGWindowBounds") or {}
        for d in displays:
            if abs(b.get("Width", 0) - d.size.width) < 2 and abs(b.get("Height", 0) - d.size.height) < 2 \
                    and abs(b.get("X", 0) - d.origin.x) < 2 and abs(b.get("Y", 0) - d.origin.y) < 2:
                return f"{owner} slideshow"
    return ""


def _win_presenting() -> str:
    state = ctypes.c_int()
    if windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value == 4:
        return "Presentation mode"  # QUNS_PRESENTATION_MODE (Windows Mobility Center / presentationsettings)
    user32 = windll.user32
    hwnd = user32.GetForegroundWindow()
    if hwnd:
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "screenClass":  # PowerPoint's full-screen slideshow window
            return "PowerPoint slideshow"
    return ""


# --------------------------------------------------------------------------- platform helpers (Windows)

def _known_folder(guid: str) -> Path:
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("b", ctypes.c_ubyte * 16)]
    g = GUID()
    ctypes.memmove(g.b, uuid.UUID(guid).bytes_le, 16)
    p = ctypes.c_wchar_p()
    if windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) != 0:
        raise OSError("SHGetKnownFolderPath failed")
    try:
        return Path(p.value or "")
    finally:
        windll.ole32.CoTaskMemFree(p)


def _win_process_paths() -> list[str]:
    import ctypes.wintypes as wt
    psapi, kernel32 = windll.psapi, windll.kernel32
    kernel32.OpenProcess.restype = wt.HANDLE
    arr = (wt.DWORD * 4096)()
    needed = wt.DWORD()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(needed)):
        return []
    out = []
    buf = ctypes.create_unicode_buffer(1024)
    for pid in arr[:needed.value // ctypes.sizeof(wt.DWORD)]:
        h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            n = wt.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                out.append(buf.value)
        finally:
            kernel32.CloseHandle(h)
    return out


# --------------------------------------------------------------------------- the hold itself

class _Hold:
    """Holds the system (and optionally the display) awake. set(None) lets go."""

    def __init__(self):
        self.level: str | None = None  # None, "system" or "display"

    def set(self, level: str | None):
        if level == self.level:
            return
        self._apply(level)
        self.level = level

    def _apply(self, level):  # pragma: no cover - replaced per platform
        pass


class _MacHold(_Hold):
    def __init__(self):
        super().__init__()
        self._id: int | None = None
        self._iokit = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
        self._cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]
        self._iokit.IOPMAssertionCreateWithName.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                                            ctypes.POINTER(ctypes.c_uint32)]
        self._iokit.IOPMAssertionCreateWithName.restype = ctypes.c_int
        self._iokit.IOPMAssertionRelease.argtypes = [ctypes.c_uint32]

    def _cfstr(self, s: str):
        return self._cf.CFStringCreateWithCString(None, s.encode(), 0x08000100)  # kCFStringEncodingUTF8

    def _apply(self, level):
        if self._id is not None:
            self._iokit.IOPMAssertionRelease(self._id)
            self._id = None
        if level is None:
            return
        kind = self._cfstr("PreventUserIdleDisplaySleep" if level == "display" else "PreventUserIdleSystemSleep")
        name = self._cfstr("Capy Space: Keep awake")
        out = ctypes.c_uint32()
        try:
            rc = self._iokit.IOPMAssertionCreateWithName(kind, 255, name, ctypes.byref(out))  # kIOPMAssertionLevelOn
        finally:
            self._cf.CFRelease(kind)
            self._cf.CFRelease(name)
        if rc != 0:
            raise OSError(f"IOPMAssertionCreateWithName failed ({rc})")
        self._id = out.value


class _WinHold(_Hold):
    """SetThreadExecutionState belongs to the calling thread, so one thread owns it for the life of the process."""
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002

    def __init__(self):
        super().__init__()
        self._want: str | None = None
        self._cv = threading.Condition()
        self._applied = threading.Event()
        threading.Thread(target=self._run, name="keep-awake", daemon=True).start()

    def _run(self):
        kernel32 = windll.kernel32
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint32
        kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
        current = object()
        while True:
            with self._cv:
                while self._want == current:
                    self._cv.wait()
                want = self._want
            flags = self.ES_CONTINUOUS
            if want:
                flags |= self.ES_SYSTEM_REQUIRED | (self.ES_DISPLAY_REQUIRED if want == "display" else 0)
            kernel32.SetThreadExecutionState(flags)
            current = want
            self._applied.set()

    def _apply(self, level):
        self._applied.clear()
        with self._cv:
            self._want = level
            self._cv.notify()
        self._applied.wait(2)


class _LinuxHold(_Hold):
    def __init__(self):
        super().__init__()
        self._proc: subprocess.Popen | None = None

    def _apply(self, level):
        if self._proc:
            self._proc.terminate()
            self._proc = None
        if level:
            what = "idle:sleep" if level == "display" else "sleep"
            self._proc = subprocess.Popen(["systemd-inhibit", f"--what={what}", "--who=Capy Space", "--why=Keep awake",
                                           "sleep", "infinity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_hold: _Hold | None = None


def _holder() -> _Hold:
    global _hold
    if _hold is None:
        _hold = _MacHold() if IS_MAC else _WinHold() if IS_WINDOWS else _LinuxHold()
    return _hold


# --------------------------------------------------------------------------- deciding

def evaluate(s: dict, power_status: dict, low_power: bool, now: float, probes: dict | None = None) -> dict:
    """Pure decision: should the computer stay awake now, and the screen too? `probes` overrides the detectors (tests).
    Returns {"active", "display", "reasons": [str], "blocked": str, "manual": {...} | None}."""
    probes = probes or {}
    manual = _manual(s, now)
    reasons, display = [], False
    on_battery = not power_status.get("ac", True)
    pct = power_status.get("percent")
    floor = int(s.get("battery_floor") or 0)
    if on_battery and pct is not None and floor and pct <= floor:
        return {"active": False, "display": False, "reasons": [], "manual": manual,
                "blocked": f"Battery at {pct}%: letting the computer sleep (below {floor}%)."}
    blocked = ""
    if manual:
        reasons.append("Turned on by you")
        display = bool(manual.get("display", True))
    rules = s.get("rules") or {}
    rules_ok = True
    if any(rules.values()):
        if on_battery and not s.get("rules_on_battery", True):
            rules_ok, blocked = False, "Rules wait for the charger."
        elif low_power and s.get("pause_rules_in_low_power", True):
            rules_ok, blocked = False, "Rules are paused in low-power mode."
    if rules_ok:
        if rules.get("downloads"):
            name = probes["downloads"] if "downloads" in probes else active_download(now=now)
            if name:
                reasons.append(f"Downloading {name}")
        if rules.get("apps") and s.get("apps"):
            found = probes["apps"] if "apps" in probes else open_apps(s["apps"])
            if found:
                reasons.append(", ".join(found) + (" is open" if len(found) == 1 else " are open"))
                display = True
        if rules.get("presenting"):
            what = probes["presenting"] if "presenting" in probes else presenting()
            if what:
                reasons.append(what)
                display = True
    return {"active": bool(reasons), "display": display and bool(reasons), "reasons": reasons, "blocked": blocked,
            "manual": manual}


def switched_off(cfg: dict) -> bool:
    """Whether Keep awake is turned off in Settings › Toolbox (False when the Toolbox isn't installed)."""
    try:
        import toolbox
        return toolbox.get("keep-awake") is not None and not toolbox.is_on(cfg, "keep-awake")
    except Exception:
        return False


def tick(cfg: dict | None = None, now: float | None = None) -> dict:
    """Re-check the rules and hold or let go. Runs every TICK_S seconds and after every change."""
    import power
    now = time.time() if now is None else now
    if cfg is None:
        cfg = _cfg[0]
    else:
        _cfg[0] = cfg
    with _lock:
        s = load()
        if s.get("manual") and not _manual(s, now):  # a timed session ended
            s["manual"] = None
            _save(s)
        try:
            low = power.mode(cfg) == "saver"
        except Exception:
            low = False
        if switched_off(cfg):
            r = {"active": False, "display": False, "reasons": [], "manual": None,
                 "blocked": "Keep awake is turned off in Settings › Toolbox."}
        else:
            r = evaluate(s, power.status(), low, now)
        level = ("display" if r["display"] else "system") if r["active"] else None
        try:
            _holder().set(level)
            r["error"] = ""
        except Exception as e:
            log.warning("keep awake: %s", e)
            r["error"] = "This computer didn't accept the keep-awake request."
        _last.update(r, t=now)
        return describe(s, r)


def describe(s: dict | None = None, r: dict | None = None) -> dict:
    s = load() if s is None else s
    r = dict(_last) if r is None else r
    m = r.get("manual")
    return {"active": bool(r.get("active")), "display": bool(r.get("display")), "reasons": r.get("reasons", []),
            "blocked": r.get("blocked", ""), "error": r.get("error", ""),
            "manual": {"until": m.get("until") or 0, "display": bool(m.get("display", True))} if m else None,
            "rules": s["rules"], "apps": s["apps"], "battery_floor": s["battery_floor"],
            "rules_on_battery": s["rules_on_battery"], "pause_rules_in_low_power": s["pause_rules_in_low_power"],
            "app_suggestions": list(APP_CATALOG), "platform": "macos" if IS_MAC else "windows" if IS_WINDOWS else "linux",
            "lid_note": IS_MAC}


def loop(cfg_getter, stop_event: threading.Event):
    """Background thread body: tick now, then every TICK_S seconds until stop_event is set; let go on the way out."""
    while True:
        try:
            tick(cfg_getter())
        except Exception as e:
            log.info("keep awake: %s", e)
        if stop_event.wait(TICK_S):
            break
    try:
        if _hold is not None:
            _hold.set(None)
    except Exception:
        pass


# --------------------------------------------------------------------------- API (toolboxroutes)

def dispatch_get() -> dict:
    return tick() if time.time() - _last.get("t", 0) > 3 else describe()


def dispatch_post(action: str, body: dict, cfg: dict | None = None) -> dict:
    if cfg is not None:
        _cfg[0] = cfg
    if action == "start":
        minutes = body.get("minutes")
        if minutes is not None and type(minutes) not in (int, float):
            raise ValueError("Minutes must be a number.")
        display = body.get("display", True)
        if type(display) is not bool:
            raise ValueError("display must be on or off.")
        return start(minutes, display)
    if action == "stop":
        return stop()
    if action == "toggle":
        return toggle()
    if action == "configure":
        return configure(body)
    raise LookupError("Unknown keep-awake action.")
