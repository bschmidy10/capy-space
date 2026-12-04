"""Capy power modes: whole-PC power limits (CPU cap, frequency cap, energy preference, boost, cores), a battery
power budget in watts, automatic step-down as the battery drains, and the matching NPU clock mode for Capy's model.

How it changes Windows (only after you press Apply, or say yes in voice mode):
  * Capy writes its limits into its own power plan, "Capy Space", copied from Balanced. Your own plans are never edited.
  * Choosing "Windows default" switches back to the plan and power mode you had before and removes the Capy plan.
  * The battery budget (watts) is a feedback loop: on battery, Windows reports how fast the battery drains; if the PC
    draws more than the budget, the CPU frequency cap steps down, and steps back up when there's headroom.
    Plugged in, there's no battery drain to measure, so only the fixed caps apply.
Snapdragon X has no user-adjustable TDP (PL1/PL2) on Windows; the frequency cap + max CPU state + energy preference are
the levers that set how much power the chip may draw. On Intel/AMD the same knobs apply.

Measured on this ThinkPad T14s (Snapdragon X Elite) on battery, 2026-12-03 (qualification/results/battery-*.jsonl):
a 6-core load draws 23-29 W for the first ~2-4 minutes, then the laptop itself holds sustained load to ~10-11 W
(fewer cores busy, ~0.8 GHz) whatever the plan says - even with no Capy cap and under plain Windows default. Every
cap Capy wrote read back correctly. So budgets under ~10 W are enforced by Capy; above that they only shape the
first minutes of a heavy burst.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes as wt
from pathlib import Path

log = logging.getLogger("powermodes")
STATE = Path(os.environ["LOCALAPPDATA"]) / "MyRecall" / "data" / "power_modes.json"
CAPY_PLAN = "c4b7e1a0-ca9b-4e5d-9a11-0c4b7e1aca9b"
BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
OVERLAYS = {"efficiency": "961cc777-2547-4f9d-8174-7d86181b8a7a", "balanced": "00000000-0000-0000-0000-000000000000",
            "performance": "ded574b5-45a0-4f42-8737-46345c09c238"}
SUB_PROC = "54533251-82be-4824-96c1-47b60b740d00"
SUB_ES = "de830923-a562-41af-a086-e3a2c6bad2da"
SETTINGS = {  # knob -> (subgroup, setting guid) - each written for "core class 0" and "class 1" where Windows has both
    "cpu_max": (SUB_PROC, ["bc5038f7-23e0-4960-96da-33abaf5935ec", "bc5038f7-23e0-4960-96da-33abaf5935ed"]),  # % max CPU state
    "epp": (SUB_PROC, ["36687f9e-e3a5-4dbf-b1dc-15eb381c6863", "36687f9e-e3a5-4dbf-b1dc-15eb381c6864"]),  # 0 perf … 100 efficiency
    "boost": (SUB_PROC, ["be337238-0d82-4146-a960-4f3749d470c7"]),  # 0 off, 1 on, 2 aggressive
    "freq_cap": (SUB_PROC, ["75b0ae3f-bce0-45a7-8c89-c9611c25e100", "75b0ae3f-bce0-45a7-8c89-c9611c25e101"]),  # MHz, 0 = none
    "cores": (SUB_PROC, ["ea062031-0e34-4ff1-9b6d-eb1059334028"]),  # % of cores allowed unparked
    "saver_at": (SUB_ES, ["e69653ca-cf7f-4f05-aa73-cb833fa90ad4"]),  # Windows energy saver turns on at this battery %
}
# Presets: what each mode sets plugged in ("ac") and on battery ("dc"); npu = GenieX HTP clock mode for Capy's model.
PRESETS = {
    "performance": {"label": "Max performance", "ac": dict(cpu_max=100, epp=10, boost=2, freq_cap=0, cores=100, saver_at=0),
                    "dc": dict(cpu_max=100, epp=25, boost=2, freq_cap=0, cores=100, saver_at=10), "npu": "burst",
                    "about": "Everything at full speed, plugged in or not. Fans and battery drain highest."},
    "balanced": {"label": "Balanced", "ac": dict(cpu_max=100, epp=33, boost=1, freq_cap=0, cores=100, saver_at=0),
                 "dc": dict(cpu_max=100, epp=55, boost=1, freq_cap=0, cores=100, saver_at=20), "npu": "burst",
                 "about": "Fast when you're doing something, frugal when you're not. Capy answers at full NPU speed."},
    "efficiency": {"label": "Battery efficiency", "ac": dict(cpu_max=100, epp=50, boost=1, freq_cap=0, cores=100, saver_at=0),
                   "dc": dict(cpu_max=85, epp=80, boost=0, freq_cap=2600, cores=100, saver_at=30), "npu": "balanced",
                   "about": "On battery: no turbo boost, CPU capped at 2.6 GHz, background work waits for the charger. "
                            "Everyday apps feel the same; long battery life."},
    "saver": {"label": "Max battery saver", "ac": dict(cpu_max=90, epp=70, boost=0, freq_cap=0, cores=100, saver_at=0),
              "dc": dict(cpu_max=65, epp=95, boost=0, freq_cap=1800, cores=60, saver_at=100), "npu": "power_saver",
              "about": "On battery: CPU capped at 1.8 GHz and 65%, fewer active cores, Windows energy saver always on, "
                       "screen history paused. Quiet and cool, slower heavy work."},
}
NPU_MODES = ["burst", "sustained_high_performance", "high_performance", "balanced", "low_balanced", "high_power_saver",
             "power_saver", "low_power_saver"]
DEFAULT = {"mode": "windows", "custom": {"ac": PRESETS["balanced"]["ac"], "dc": PRESETS["efficiency"]["dc"], "npu": "burst"},
           "budget_w": 0, "step_down": True, "step_low": 40, "step_critical": 15}
_lock = threading.RLock()
_loop = {"cap": None, "draw_w": None, "t": 0.0, "note": ""}


# --------------------------------------------------------------------------- Windows power API (reads) + powercfg (writes)

class _GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]

    @staticmethod
    def of(s: str) -> "_GUID":
        g = _GUID()
        ctypes.memmove(g.b, uuid.UUID(s).bytes_le, 16)
        return g


_P = ctypes.WinDLL("powrprof") if sys.platform == "win32" else None  # power plans are Windows-only (pmset on macOS later)


def active_plan() -> str:
    p = ctypes.POINTER(_GUID)()
    _P.PowerGetActiveScheme(None, ctypes.byref(p))
    g = str(uuid.UUID(bytes_le=bytes(p.contents.b)))
    ctypes.windll.kernel32.LocalFree(p)
    return g


def overlay() -> str:
    g = _GUID()
    _P.PowerGetEffectiveOverlayScheme(ctypes.byref(g))
    return str(uuid.UUID(bytes_le=bytes(g.b)))


def set_overlay(g: str) -> bool:
    return _P.PowerSetActiveOverlayScheme(ctypes.byref(_GUID.of(g))) == 0


def read(plan: str, knob: str) -> dict:
    sub, guids = SETTINGS[knob]
    out = {}
    for side, fn in (("ac", _P.PowerReadACValueIndex), ("dc", _P.PowerReadDCValueIndex)):
        v = wt.DWORD()
        if fn(None, ctypes.byref(_GUID.of(plan)), ctypes.byref(_GUID.of(sub)), ctypes.byref(_GUID.of(guids[0])), ctypes.byref(v)) == 0:
            out[side] = v.value
    return out


def _pc(*args) -> str:
    r = subprocess.run(["powercfg", *args], capture_output=True, text=True, timeout=20, creationflags=0x08000000)
    if r.returncode:
        raise RuntimeError((r.stdout + r.stderr).strip() or f"powercfg {args[0]} failed")
    return r.stdout


def plan_exists(g: str) -> bool:
    return g.lower() in _pc("/list").lower()


def write_plan(plan: str, ac: dict, dc: dict):
    for side, vals in (("/setacvalueindex", ac), ("/setdcvalueindex", dc)):
        for knob, val in vals.items():
            sub, guids = SETTINGS[knob]
            for g in guids:
                try:
                    _pc(side, plan, sub, g, str(int(val)))
                except RuntimeError as e:  # e.g. a "class 1" twin this CPU doesn't have
                    if g == guids[0]:
                        raise RuntimeError(f"{knob}: {e}")


def ensure_capy_plan(plan: str = CAPY_PLAN) -> str:
    listing = _pc("/list").splitlines()
    entry = next((line for line in listing if plan.lower() in line.lower()), None)
    if entry is None:
        _pc("/duplicatescheme", BALANCED, plan)
    elif plan != CAPY_PLAN or not entry.rstrip(" *").endswith("(Capy Here)"):
        return plan
    _pc("/changename", plan, "Capy Space", "Power limits set by Capy Space (choose another plan anytime)")
    return plan


# --------------------------------------------------------------------------- battery telemetry

def battery() -> dict:
    """Live battery numbers from Windows (root\\wmi BatteryStatus): % , plugged in, draw in watts while discharging."""
    import power
    s = power.status()
    out = {"percent": s.get("percent"), "ac": s.get("ac"), "has_battery": s.get("battery"), "saver": s.get("saver"),
           "draw_w": None, "charge_w": None, "full_wh": None, "left_wh": None, "minutes_left": None}
    if sys.platform != "win32":
        return out
    try:
        ps = ("$b = Get-CimInstance -Namespace root\\wmi -ClassName BatteryStatus | Select -First 1;"
              "$f = Get-CimInstance -Namespace root\\wmi -ClassName BatteryFullChargedCapacity | Select -First 1;"
              "@{d=$b.DischargeRate;c=$b.ChargeRate;r=$b.RemainingCapacity;dis=$b.Discharging;f=$f.FullChargedCapacity} | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15,
                           creationflags=0x08000000)
        j = json.loads(r.stdout or "{}")
        out["full_wh"] = round((j.get("f") or 0) / 1000, 1) or None
        out["left_wh"] = round((j.get("r") or 0) / 1000, 1) or None
        if j.get("dis") and j.get("d"):
            out["draw_w"] = round(j["d"] / 1000, 1)
            out["minutes_left"] = round(60 * out["left_wh"] / out["draw_w"]) if out["left_wh"] and out["draw_w"] else None
        if j.get("c"):
            out["charge_w"] = round(j["c"] / 1000, 1)
    except Exception as e:
        log.info("battery telemetry: %s", e)
    return out


# --------------------------------------------------------------------------- state

def load() -> dict:
    try:
        return {**DEFAULT, **json.loads(STATE.read_text(encoding="utf-8"))}
    except Exception:
        return dict(DEFAULT)


def _save(s: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1), encoding="utf-8")


def values_for(s: dict, mode: str | None = None) -> dict:
    m = mode or s["mode"]
    if m == "custom":
        return s["custom"]
    return PRESETS.get(m) or {}


def npu_mode(s: dict | None = None, on_ac: bool | None = None) -> str:
    """The GenieX --power-mode Capy's model should use right now."""
    s = s or load()
    if s["mode"] == "windows":
        return "burst"
    v = values_for(s, effective_mode(s))
    if on_ac is None:
        import power
        on_ac = power.status().get("ac", True)
    n = v.get("npu", "burst")
    return "burst" if on_ac and n in ("balanced", "power_saver") and s["mode"] != "custom" else n


def effective_mode(s: dict) -> str:
    """With step-down on: battery below step_low -> efficiency, below step_critical -> saver (never steps up past your pick)."""
    m = s["mode"]
    if m in ("windows", "custom") or not s.get("step_down"):
        return m
    import power
    st = power.status()
    if st.get("ac") or st.get("percent") is None:
        return m
    order = ["performance", "balanced", "efficiency", "saver"]
    want = "saver" if st["percent"] <= int(s.get("step_critical", 15)) else \
        "efficiency" if st["percent"] <= int(s.get("step_low", 40)) else m
    return order[max(order.index(m), order.index(want))]


# --------------------------------------------------------------------------- apply / revert (only from Apply or a spoken yes)

def apply(req: dict, plan: str = CAPY_PLAN, activate: bool = True) -> dict:
    """req: {"mode": windows|performance|balanced|efficiency|saver|custom, "custom": {...}, "budget_w": 0, "step_down": bool,
    "step_low": 40, "step_critical": 15}. Returns what changed. plan/activate are for tests (write a scratch plan only)."""
    with _lock:
        s = load()
        before = {"mode": s["mode"], "plan": active_plan(), "overlay": overlay()}
        mode = str(req.get("mode", s["mode"]))
        if mode not in ("windows", "custom", *PRESETS):
            raise ValueError("unknown power mode")
        if mode == "custom":
            c = req.get("custom") or s["custom"]
            s["custom"] = {"ac": _clean(c.get("ac") or {}), "dc": _clean(c.get("dc") or {}),
                           "npu": c.get("npu") if c.get("npu") in NPU_MODES else "burst"}
        s["budget_w"] = max(0.0, min(80.0, float(req.get("budget_w", s.get("budget_w", 0)) or 0)))
        s["step_down"] = bool(req.get("step_down", s.get("step_down", True)))
        s["step_low"] = max(10, min(80, int(req.get("step_low", s.get("step_low", 40)))))
        s["step_critical"] = max(5, min(s["step_low"] - 5, int(req.get("step_critical", s.get("step_critical", 15)))))
        if mode == "windows":
            if s.get("orig") and activate:
                if plan_exists(s["orig"]["plan"]):
                    _pc("/setactive", s["orig"]["plan"])
                set_overlay(s["orig"].get("overlay", OVERLAYS["balanced"]))
            if plan_exists(plan) and active_plan() != plan:
                _pc("/delete", plan)
            s.pop("orig", None)
        else:
            if "orig" not in s and before["plan"] != plan:  # remember yours once, to put it back later
                s["orig"] = {"plan": before["plan"], "overlay": before["overlay"]}
            ensure_capy_plan(plan)
            v = values_for({**s, "mode": mode}, _eff_for_apply(s, mode))
            write_plan(plan, v["ac"], v["dc"])
            if activate:
                _pc("/setactive", plan)
        s["mode"] = mode
        _loop.update(cap=None, note="")
        _save(s)
        return {"before": before, "mode": mode, "plan": plan if mode != "windows" else (s.get("orig") or {}).get("plan"),
                "values": values_for(s) if mode != "windows" else None}


def _eff_for_apply(s, mode):
    return effective_mode({**s, "mode": mode})


def _clean(v: dict) -> dict:
    lim = {"cpu_max": (20, 100), "epp": (0, 100), "boost": (0, 2), "freq_cap": (0, 5000), "cores": (25, 100), "saver_at": (0, 100)}
    out = {}
    for k, (lo, hi) in lim.items():
        if k in v:
            x = int(float(v[k]))
            if k == "freq_cap" and 0 < x < 800:
                x = 800  # below this the PC becomes unusable
            out[k] = max(lo, min(hi, x))
    return out


# --------------------------------------------------------------------------- the background loop: step-down + watt budget

def tick(cfg) -> dict:
    """Every ~20 s from the server. Keeps the Capy plan's battery values in line with step-down and the watt budget."""
    with _lock:
        s = load()
        if s["mode"] == "windows" or active_plan() != CAPY_PLAN:
            return {"mode": s["mode"]}
        eff = effective_mode(s)
        v = values_for(s, eff)
        dc = dict(v["dc"])
        b = battery()
        budget = float(s.get("budget_w") or 0)
        if budget and not b["ac"] and b["draw_w"]:
            # feedback on the battery draw. Windows reports it 20-40 s late (battery test 2026-12-03: stepping on
            # stale readings drove the cap to the 1.0 GHz floor at 8.3 W under a 10 W budget), so: favour the newest
            # reading, wait one reading after every change, and take smaller steps the closer the draw is to budget
            ema = b["draw_w"] if _loop["draw_w"] is None else 0.4 * _loop["draw_w"] + 0.6 * b["draw_w"]
            _loop["draw_w"] = ema
            top = dc.get("freq_cap") or 3400
            cap = min(_loop["cap"] or top, top)  # never looser than the mode's own cap (e.g. after a step-down)
            ratio = ema / budget
            if _loop.get("hold"):
                _loop["hold"] -= 1  # let the delayed reading catch up with the last change
            elif ratio > 1.05 and cap > 1000:
                cap = max(1000, cap - (400 if ratio > 1.5 else 200 if ratio > 1.15 else 100))
                _loop["hold"] = 1
            elif ratio < 0.85 and cap < top:
                cap = min(top, cap + (200 if ratio < 0.7 else 100))
                _loop["hold"] = 1
            _loop["cap"] = cap
            dc["freq_cap"] = cap if cap < 3400 else 0
            _loop["note"] = f"drawing {ema:.1f} W (budget {budget:g} W) → CPU capped at {cap / 1000:.1f} GHz on battery" \
                if cap < top else f"drawing {ema:.1f} W, under the {budget:g} W budget"
        elif b["ac"]:
            _loop.update(cap=None, draw_w=None, note="", hold=0)
        want = (eff, dc.get("freq_cap"))
        if _loop.get("written") != want:
            write_plan(CAPY_PLAN, v["ac"], dc)
            _pc("/setactive", CAPY_PLAN)  # re-activate so Windows picks up the new values now
            _loop["written"] = want
            try:  # what Windows actually holds now (diagnostics for the cap-raise check)
                _loop["readback"] = {"freq_cap_dc": read(CAPY_PLAN, "freq_cap").get("dc"), "active": active_plan() == CAPY_PLAN}
            except Exception:
                _loop["readback"] = None
        return {"mode": s["mode"], "effective": eff, "note": _loop["note"]}


def describe() -> dict:
    s = load()
    try:
        plan = active_plan()
    except Exception:
        plan = ""
    eff = effective_mode(s) if s["mode"] != "windows" else "windows"
    cur = {k: read(plan, k) for k in SETTINGS} if plan else {}
    return {"mode": s["mode"], "effective": eff, "label": "Windows default" if s["mode"] == "windows" else
            "Custom" if s["mode"] == "custom" else PRESETS[s["mode"]]["label"],
            "presets": {k: {"label": p["label"], "about": p["about"], "ac": p["ac"], "dc": p["dc"], "npu": p["npu"]} for k, p in PRESETS.items()},
            "custom": s["custom"], "budget_w": s["budget_w"], "step_down": s["step_down"], "step_low": s["step_low"],
            "step_critical": s["step_critical"], "plan_is_capy": plan == CAPY_PLAN, "current": cur, "npu": npu_mode(s),
            "battery": battery(), "loop": _loop.get("note", ""), "npu_modes": NPU_MODES,
            "loop_detail": {"cap": _loop.get("cap"), "hold": _loop.get("hold", 0), "readback": _loop.get("readback")},
            "max_mhz": _max_mhz()}


def _max_mhz() -> int:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return int(winreg.QueryValueEx(k, "~MHz")[0])
    except Exception:
        return 3400
