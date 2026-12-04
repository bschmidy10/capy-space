"""Battery-aware mode: is this PC plugged in, on battery, or saving energy?

mode(cfg) -> "full"    plugged in (or no battery, or the feature is off): everything runs normally
             "battery" on battery: heavy background work (file indexing, image descriptions) waits for the charger,
                       screen history checks half as often, the meaning index catches up in small batches
             "saver"   energy saver on, or battery at/below the low threshold: screen history pauses too
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time


class _SPS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", wt.DWORD), ("BatteryFullLifeTime", wt.DWORD)]


_cache = {"t": 0.0, "v": None}
_override: dict | None = None  # for testing: {"ac": False, "percent": 50, "saver": False}


def status() -> dict:
    """{"ac": bool, "percent": int | None, "saver": bool, "battery": bool}; cached for 5 s."""
    if _override is not None:
        return {"battery": True, **_override}
    if time.time() - _cache["t"] < 5 and _cache["v"]:
        return _cache["v"]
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


def mode(cfg: dict) -> str:
    if not cfg.get("power_save", True):
        return "full"
    s = status()
    if s["ac"]:
        return "full"
    try:  # Capy power mode "Max battery saver" (picked, or stepped down to as the battery drained) = saver here too
        import powermodes
        st = powermodes.load()
        if st["mode"] != "windows" and powermodes.effective_mode(st) == "saver":
            return "saver"
    except Exception:
        pass
    low = int(cfg.get("power_low_percent", 20))
    if s["saver"] or (s["percent"] is not None and s["percent"] <= low):
        return "saver"
    return "battery"


def describe(cfg: dict) -> dict:
    s, m = status(), mode(cfg)
    what = {"full": "", "battery": "On battery: file indexing paused, screen history checks less often",
            "saver": "Saving energy: screen history and indexing paused" if cfg.get("power_pause_history_on_saver", True)
            else "Saving energy: indexing paused, screen history slowed"}[m]
    return {**s, "mode": m, "what": what}
