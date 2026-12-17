"""Battery-aware mode: is this PC plugged in, on battery, or saving energy?

mode(cfg) -> "full"    plugged in (or no battery, or the feature is off): everything runs normally
             "battery" on battery: heavy background work (file indexing, image descriptions) waits for the charger,
                       screen history checks half as often, the meaning index catches up in small batches
             "saver"   low-power mode: screen history, indexing and photo descriptions pause, and on a Mac the chat
                       model switches to the smaller one if it's installed. One switch, cfg "low_power":
                       "auto" (default) turns it on with energy saver / macOS Low Power Mode (on a Mac also while
                       plugged in) or at power_low_percent on battery; "on" keeps it on; "off" never turns it on.
"""
from __future__ import annotations

import ctypes
import re
import subprocess
import sys
import time
from pathlib import Path

if sys.platform == "win32":
    import ctypes.wintypes as wt

    class _SPS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", wt.DWORD), ("BatteryFullLifeTime", wt.DWORD)]


IS_MAC = sys.platform == "darwin"
_NO_BATTERY = {"ac": True, "percent": None, "saver": False, "battery": False}


def _mac_low_power() -> bool:
    """Low Power Mode, read in-process (NSProcessInfo, macOS 12+); `pmset -g` only as a fallback."""
    try:
        from Foundation import NSProcessInfo
        return bool(NSProcessInfo.processInfo().isLowPowerModeEnabled())
    except Exception:
        pass
    try:
        settings = subprocess.run(["/usr/bin/pmset", "-g"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"lowpowermode\s+1", settings))


def _mac_status() -> dict:
    """pmset: 'Now drawing from 'Battery Power'' / '-InternalBattery-0 ... 85%;' and Low Power Mode."""
    try:
        batt = subprocess.run(["/usr/bin/pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return dict(_NO_BATTERY)
    battery_line = re.search(r"InternalBattery[^\n]*", batt)
    pct = re.search(r"(\d{1,3})%", battery_line[0]) if battery_line else None
    if not pct:
        return dict(_NO_BATTERY)
    discharging = bool(re.search(r";\s*discharging\b", battery_line[0], re.I))
    return {"ac": "AC Power" in batt and not discharging, "percent": min(100, int(pct.group(1))),
            "saver": _mac_low_power(), "battery": True}


def _linux_status() -> dict:
    root = Path("/sys/class/power_supply")
    try:
        bats = [d for d in root.iterdir() if (d / "type").read_text().strip() == "Battery"]
        if not bats:
            return dict(_NO_BATTERY)
        on_battery = (bats[0] / "status").read_text().strip() == "Discharging"
        return {"ac": not on_battery, "percent": int((bats[0] / "capacity").read_text()), "saver": False, "battery": True}
    except (OSError, ValueError):
        return dict(_NO_BATTERY)


_cache = {"t": 0.0, "v": None}
# Windows reads a struct in-process; macOS and Linux start a process or read sysfs, so keep their answer longer.
# Every background loop asks, so a short cache meant two pmset launches every few seconds on a Mac.
_TTL = 5 if sys.platform == "win32" else 30
_override: dict | None = None  # for testing: {"ac": False, "percent": 50, "saver": False}


def status() -> dict:
    """{"ac": bool, "percent": int | None, "saver": bool, "battery": bool}; cached for _TTL seconds."""
    if _override is not None:
        return {"battery": True, **_override}
    if time.time() - _cache["t"] < _TTL and _cache["v"]:
        return _cache["v"]
    if sys.platform != "win32":
        v = _mac_status() if sys.platform == "darwin" else _linux_status()
        _cache.update(t=time.time(), v=v)
        return v
    s = _SPS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        v = {"ac": True, "percent": None, "saver": False, "battery": False}
    else:
        has_battery = s.BatteryFlag != 128 and s.BatteryFlag != 255
        v = {"ac": s.ACLineStatus != 0 or not has_battery,  # 1 = plugged in, 255 = unknown (treat as plugged in)
             "percent": s.BatteryLifePercent if s.BatteryLifePercent <= 100 else None,
             "saver": bool(s.SystemStatusFlag & 1), "battery": has_battery}
    _cache.update(t=time.time(), v=v)
    return v


def low_power(cfg: dict) -> bool:
    """Whether low-power mode is on right now (see the module docstring)."""
    want = cfg.get("low_power", "auto")
    if want == "on":
        return True
    if want == "off" or not cfg.get("power_save", True):
        return False
    s = status()
    if s["saver"] and (not s["ac"] or IS_MAC):  # macOS Low Power Mode can be on while charging
        return True
    return not s["ac"] and s["percent"] is not None and s["percent"] <= int(cfg.get("power_low_percent", 20))


def mode(cfg: dict) -> str:
    if cfg.get("low_power") == "on":
        return "saver"
    if not cfg.get("power_save", True):
        return "full"
    s = status()
    if s["ac"]:
        return "saver" if low_power(cfg) else "full"
    try:  # Capy power mode "Max battery saver" (picked, or stepped down to as the battery drained) = saver here too
        import powermodes
        st = powermodes.load()
        if st["mode"] != "windows" and powermodes.effective_mode(st) == "saver":
            return "saver"
    except Exception:
        pass
    return "saver" if low_power(cfg) else "battery"


def describe(cfg: dict) -> dict:
    s, m = status(), mode(cfg)
    what = {"full": "", "battery": "On battery: file indexing paused, screen history checks less often",
            "saver": "Low-power mode: screen history and indexing paused" if cfg.get("power_pause_history_on_saver", True)
            else "Low-power mode: indexing paused, screen history slowed"}[m]
    return {**s, "mode": m, "what": what, "low_power": m == "saver", "low_power_setting": cfg.get("low_power", "auto")}
