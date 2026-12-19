"""The Toolbox: one registry for Capy's tools, their on/off switches and their shortcuts.

Each tool registers itself from its own file in app/toolbox_tools/ (found automatically, so tools added in parallel
never edit a shared list):

    import toolbox
    toolbox.register(toolbox.Tool(
        id="snap", name="Window snapping", summary="Move windows to halves, thirds and corners",
        mac_hotkey="off", win_hotkey="off",       # the shortcut that opens the tool, or "off"
        shortcuts=(toolbox.Shortcut("left", "Left half", mac="ctrl+option+left", win="off"),),
        page="",                                  # hub page to open when nothing native handles the shortcut
        opener=None,                              # optional callable(cfg, action) -> dict | None
        commands=(toolbox.Command("snap.left", "Snap window left", ("half", "tile")),),
    ))

Settings (Settings › Toolbox) reads `state()` and saves through `save()`, which refuses a shortcut that another Capy
tool, a core Capy shortcut or the system already uses. Choices live in config.json under "toolbox":
{"<id>": {"on": bool, "mac": spec, "win": spec, "keys": {"<shortcut id>": {"mac": spec, "win": spec}}}}.

A tool that already had its own config keys (the clipboard's `mac_clipboard_hotkey` and `clipboard_hotkey`) names
them in `config_keys`, so existing settings and the code that reads them keep working; its shortcut is registered by
that code, not by the Toolbox (`managed=False`).

Opening a tool from its shortcut must feel instant (the target is under 100 ms from key press to a usable window):
the Mac app and the Windows key helper register the shortcuts natively and open native tools without a round trip.
Only tools without a native handler go through POST /api/toolbox/<id>/open.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import importlib
import pkgutil
import re
import threading
from typing import Callable

MAC, WIN = "mac", "win"
PLATFORMS = (MAC, WIN)
OFF = "off"

_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_MODS = {MAC: ("ctrl", "option", "shift", "cmd"), WIN: ("ctrl", "alt", "shift", "win")}
_ALIASES = {"control": "ctrl", "⌃": "ctrl", "opt": "option", "⌥": "option", "command": "cmd", "⌘": "cmd",
            "⇧": "shift", "meta": "cmd", "super": "win", "windows": "win"}
_NAMED = ("space", "return", "enter", "tab", "escape", "delete", "backspace", "left", "right", "up", "down",
          "home", "end", "pageup", "pagedown")
_KEY = re.compile(r"[a-z0-9]|f(?:[1-9]|1[0-9]|2[0-4])|[-=\[\];',./`\\]|" + "|".join(_NAMED))
_FKEY = re.compile(r"f(?:[1-9]|1[0-9]|2[0-4])")


@dataclass(frozen=True)
class Command:
    """One entry the launcher lists for a tool. `action` is passed to the tool's opener ("open" opens the tool)."""
    id: str
    title: str
    keywords: tuple[str, ...] = ()
    action: str = "open"


@dataclass(frozen=True)
class Shortcut:
    """A tool's extra shortcut (window snapping's "left half"), checked for clashes and editable in Settings."""
    id: str
    title: str
    mac: str = OFF
    win: str = OFF


@dataclass(frozen=True)
class Tool:
    id: str
    name: str
    summary: str = ""
    mac_hotkey: str = OFF
    win_hotkey: str = OFF
    enabled: bool = True
    platforms: tuple[str, ...] = PLATFORMS
    page: str = ""
    opener: Callable[[dict, str], dict | None] | None = None
    commands: tuple[Command, ...] = ()
    shortcuts: tuple[Shortcut, ...] = ()
    # Existing config keys that hold this tool's switch or shortcut: {"on": key, "mac": key, "win": key}.
    config_keys: dict = field(default_factory=dict)
    # False when the tool's own code registers its shortcut (the Toolbox only stores and checks it).
    managed: bool = True
    order: int = 100


_TOOLS: dict[str, Tool] = {}
_LOCK = threading.Lock()
_LOADED = False


def register(tool: Tool) -> Tool:
    """Add a tool, or replace one with the same id (a module reloaded in tests). Bad definitions raise ValueError."""
    if not _ID.fullmatch(tool.id):
        raise ValueError(f"Toolbox id {tool.id!r} must be 1–32 lowercase letters, digits, - or _")
    if not tool.name.strip():
        raise ValueError(f"Toolbox tool {tool.id} needs a name")
    if not set(tool.platforms) <= set(PLATFORMS) or not tool.platforms:
        raise ValueError(f"Toolbox tool {tool.id} has unknown platforms {tool.platforms}")
    for platform in PLATFORMS:
        if normalize(default_hotkey(tool, platform), platform) is None:
            raise ValueError(f"Toolbox tool {tool.id} has an invalid {platform} shortcut")
    seen = set()
    for s in tool.shortcuts:
        if not _ID.fullmatch(s.id) or s.id in seen:
            raise ValueError(f"Toolbox tool {tool.id} has a bad or repeated shortcut id {s.id!r}")
        seen.add(s.id)
        if normalize(s.mac, MAC) is None or normalize(s.win, WIN) is None:
            raise ValueError(f"Toolbox shortcut {tool.id}.{s.id} is invalid")
    with _LOCK:
        _TOOLS[tool.id] = tool
    return tool


def unregister(tool_id: str) -> None:
    with _LOCK:
        _TOOLS.pop(tool_id, None)


def load() -> None:
    """Import every module in app/toolbox_tools once, so each registers its tool. A broken tool is skipped."""
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    import logging
    import toolbox_tools
    for info in pkgutil.iter_modules(toolbox_tools.__path__):
        try:
            importlib.import_module(f"toolbox_tools.{info.name}")
        except Exception:  # noqa: BLE001 - one broken tool must not take the others (or Settings) down
            logging.getLogger(__name__).exception("toolbox tool %s failed to load", info.name)


def tools(platform: str | None = None) -> list[Tool]:
    """Every registered tool (for one platform if given), in Settings order."""
    load()
    with _LOCK:
        found = list(_TOOLS.values())
    if platform:
        found = [t for t in found if platform in t.platforms]
    return sorted(found, key=lambda t: (t.order, t.name.lower()))


def get(tool_id: str) -> Tool | None:
    load()
    with _LOCK:
        return _TOOLS.get(tool_id)


# --------------------------------------------------------------------------- shortcuts


def normalize(spec, platform: str) -> str | None:
    """A shortcut in canonical spelling ("ctrl+option+v", "ctrl+shift+c"), "off", or None when it can't be used.

    A shortcut needs a modifier other than Shift (or an F-key), so it can't take over typing."""
    v = str(spec if spec is not None else "").strip().lower().replace(" ", "")
    if v in ("", OFF, "none"):
        return OFF
    if platform == WIN and v == "copilot":
        return v
    parts = [_ALIASES.get(p, p) for p in v.split("+")]
    if platform == WIN:
        parts = ["alt" if p == "option" else "win" if p == "cmd" else p for p in parts]
    else:
        parts = ["option" if p == "alt" else p for p in parts]
    mods, key = parts[:-1], parts[-1]
    key = {"enter": "return", "backspace": "delete"}.get(key, key)
    order = _MODS[platform]
    if not _KEY.fullmatch(key) or len(set(mods)) != len(mods) or any(m not in order for m in mods):
        return None
    if set(mods) <= {"shift"} and not _FKEY.fullmatch(key):
        return None
    return "+".join(sorted(mods, key=order.index) + [key])


_MAC_SYMBOLS = {"ctrl": "⌃", "option": "⌥", "shift": "⇧", "cmd": "⌘"}
_KEY_LABELS = {"space": "Space", "return": "Return", "tab": "Tab", "escape": "Esc", "delete": "Delete",
               "left": "←", "right": "→", "up": "↑", "down": "↓", "home": "Home", "end": "End",
               "pageup": "Page Up", "pagedown": "Page Down"}


def label(spec: str, platform: str) -> str:
    """How Settings shows a shortcut: "⌃⌥V" on a Mac, "Ctrl+Shift+C" on Windows, "Off"."""
    v = normalize(spec, platform)
    if v in (None, OFF):
        return "Off"
    if v == "copilot":
        return "Copilot key"
    *mods, key = v.split("+")
    key = _KEY_LABELS.get(key, key.upper())
    if platform == MAC:
        return "".join(_MAC_SYMBOLS[m] for m in mods) + key
    return "+".join([m.capitalize() if m != "win" else "Win" for m in mods] + [key])


# Shortcuts the system or nearly every app already uses. Capy refuses them so a tool never steals copy and paste.
RESERVED = {
    MAC: {
        "cmd+space": "Spotlight", "ctrl+space": "switching input sources", "cmd+tab": "switching apps",
        "cmd+shift+3": "macOS screenshots", "cmd+shift+4": "macOS screenshots", "cmd+shift+5": "macOS screenshots",
        "ctrl+cmd+q": "Lock Screen", "option+cmd+escape": "Force Quit", "ctrl+cmd+space": "Emoji & Symbols",
        "ctrl+up": "Mission Control", "ctrl+down": "App Exposé", "ctrl+left": "switching Spaces",
        "ctrl+right": "switching Spaces", "cmd+`": "switching windows",
    },
    WIN: {
        "win+v": "Windows clipboard history", "win+shift+s": "Snipping Tool", "win+l": "locking the PC",
        "win+d": "Show desktop", "win+e": "File Explorer", "win+r": "Run", "win+tab": "Task View",
        "alt+tab": "switching apps", "alt+f4": "closing windows", "ctrl+alt+delete": "Windows security",
        "win+.": "the emoji panel", "win+i": "Windows Settings", "win+a": "Quick Settings",
        "win+left": "Windows Snap", "win+right": "Windows Snap", "win+up": "Windows Snap", "win+down": "Windows Snap",
    },
}
# One modifier plus one of these is an everyday app command (copy, paste, undo, save, find…).
_EVERYDAY = set("acvxzysfnopqwtr")


def reserved(spec: str, platform: str) -> str | None:
    """What already uses this shortcut system-wide, or None."""
    v = normalize(spec, platform)
    if v in (None, OFF, "copilot"):
        return None
    if v in RESERVED[platform]:
        return RESERVED[platform][v]
    *mods, key = v.split("+")
    everyday = "cmd" if platform == MAC else "ctrl"
    if mods in ([everyday], [everyday, "shift"]) and key in _EVERYDAY:
        return "an everyday app command"
    return None


# Core Capy shortcuts that aren't Toolbox tools, by platform: config key -> (name, default).
CORE = {
    MAC: {"mac_hotkey": ("Open Capy Space", "option+space"),
          # Off unless chosen (myrecall.MAC_HOTKEY_DEFAULTS): a new Mac install has three global shortcuts on.
          "mac_captions_hotkey": ("Live Captions", "off"), "mac_clicktodo_hotkey": ("Click to Do", "off")},
    WIN: {"hub_hotkey": ("Open Capy Space", "copilot"), "clicktodo_hotkey": ("Click to Do", "ctrl+alt+q"),
          "captions_hotkey": ("Live Captions", "ctrl+alt+l"), "files_hotkey": ("Files", "ctrl+alt+f")},
}


def default_hotkey(tool: Tool, platform: str) -> str:
    return tool.mac_hotkey if platform == MAC else tool.win_hotkey


def _saved(cfg: dict, tool_id: str) -> dict:
    box = cfg.get("toolbox")
    entry = box.get(tool_id) if isinstance(box, dict) else None
    return entry if isinstance(entry, dict) else {}


def _tool(tool: Tool | str) -> Tool | None:
    return get(tool) if isinstance(tool, str) else tool


def is_on(cfg: dict, which: Tool | str) -> bool:
    tool = _tool(which)
    if tool is None:
        return False
    key = tool.config_keys.get("on")
    if key and isinstance(cfg.get(key), bool):
        return cfg[key]
    on = _saved(cfg, tool.id).get("on")
    return on if isinstance(on, bool) else tool.enabled


def hotkey(cfg: dict, which: Tool | str, platform: str) -> str:
    """The tool's opening shortcut on a platform, canonical, or "off" (also when the tool is switched off)."""
    tool = _tool(which)
    if tool is None or platform not in tool.platforms or not is_on(cfg, tool):
        return OFF
    return _chosen_hotkey(cfg, tool, platform)


def _chosen_hotkey(cfg, tool, platform):
    key = tool.config_keys.get(platform)
    value = cfg.get(key) if key else _saved(cfg, tool.id).get(platform)
    chosen = normalize(value, platform) if value is not None else None
    return chosen or normalize(default_hotkey(tool, platform), platform) or OFF


def _chosen_shortcut(cfg, tool, shortcut, platform):
    keys = _saved(cfg, tool.id).get("keys")
    entry = keys.get(shortcut.id) if isinstance(keys, dict) else None
    value = entry.get(platform) if isinstance(entry, dict) else None
    chosen = normalize(value, platform) if value is not None else None
    return chosen or normalize(getattr(shortcut, platform), platform) or OFF


def shortcuts(cfg: dict, which: Tool | str, platform: str) -> dict[str, str]:
    """The tool's extra shortcuts on a platform: {shortcut id: spec}, all "off" when the tool is off."""
    tool = _tool(which)
    if tool is None:
        return {}
    on = platform in tool.platforms and is_on(cfg, tool)
    return {s.id: _chosen_shortcut(cfg, tool, s, platform) if on else OFF for s in tool.shortcuts}


def enabled(cfg: dict, platform: str | None = None) -> list[Tool]:
    return [t for t in tools(platform) if is_on(cfg, t)]


def commands(cfg: dict, platform: str | None = None) -> list[tuple[Tool, Command]]:
    """Every switched-on tool's launcher commands."""
    return [(t, c) for t in enabled(cfg, platform) for c in t.commands]


def _bindings(cfg: dict, platform: str, overrides: dict | None = None) -> list[tuple[str, str, str]]:
    """(owner id, owner name, spec) for every active shortcut on a platform: core Capy ones, then tools."""
    out = []
    for key, (name, default) in CORE[platform].items():
        value = normalize(cfg.get(key, default), platform)
        if value and value != OFF:
            out.append((key, name, value))
    for tool in tools(platform):
        state = (overrides or {}).get(tool.id)
        if state is None:
            on = is_on(cfg, tool)
            main = _chosen_hotkey(cfg, tool, platform)
            extra = {s.id: _chosen_shortcut(cfg, tool, s, platform) for s in tool.shortcuts}
        else:
            on, main, extra = state
        if not on:
            continue
        if main != OFF:
            out.append((tool.id, tool.name, main))
        for s in tool.shortcuts:
            if extra.get(s.id, OFF) != OFF:
                out.append((f"{tool.id}.{s.id}", f"{tool.name}: {s.title}", extra[s.id]))
    return out


def clashes(cfg: dict, platform: str, overrides: dict | None = None) -> list[dict]:
    """Every pair of active shortcuts that use the same keys, and every one the system already uses."""
    found: list[dict] = []
    seen: dict[str, tuple[str, str]] = {}
    for owner, name, spec in _bindings(cfg, platform, overrides):
        why = reserved(spec, platform)
        if why:
            found.append({"id": owner, "name": name, "keys": spec, "label": label(spec, platform), "with": why})
        if spec in seen:
            other = seen[spec]
            found.append({"id": owner, "name": name, "keys": spec, "label": label(spec, platform),
                          "with": other[1], "with_id": other[0]})
        else:
            seen[spec] = (owner, name)
    return found


def state(cfg: dict, platform: str) -> dict:
    """Everything Settings › Toolbox shows for one platform."""
    rows = []
    for tool in tools(platform):
        on = is_on(cfg, tool)
        main = _chosen_hotkey(cfg, tool, platform)
        rows.append({
            "id": tool.id, "name": tool.name, "summary": tool.summary, "on": on,
            "hotkey": main, "label": label(main, platform), "default": normalize(default_hotkey(tool, platform), platform),
            "managed": tool.managed, "page": tool.page, "native": tool.opener is None and not tool.page,
            "order": tool.order,
            "shortcuts": [{"id": s.id, "title": s.title, "hotkey": _chosen_shortcut(cfg, tool, s, platform),
                           "label": label(_chosen_shortcut(cfg, tool, s, platform), platform),
                           "default": normalize(getattr(s, platform), platform)} for s in tool.shortcuts],
            "commands": [{"id": c.id, "title": c.title, "keywords": list(c.keywords)} for c in tool.commands],
        })
    core = [{"id": k, "name": n, "hotkey": normalize(cfg.get(k, d), platform) or d,
             "label": label(cfg.get(k, d), platform)} for k, (n, d) in CORE[platform].items()]
    return {"platform": platform, "tools": rows, "core": core, "clashes": clashes(cfg, platform),
            "target_ms": 100}


def save(cfg: dict, body: dict, platform: str, persist: Callable[[dict, dict], None]) -> dict:
    """Apply Settings changes: {"tools": {id: {"on": bool, "hotkey": spec, "shortcuts": {sid: spec}}}}.

    Nothing is saved when any shortcut is invalid or would clash; the reply then carries "error" and "clashes".
    `persist(cfg, changes)` writes top-level config keys (myrecall._persist_prefs)."""
    changes = body.get("tools") if isinstance(body, dict) else None
    if not isinstance(changes, dict):
        return {**state(cfg, platform), "error": "Nothing to save."}
    box = {k: dict(v) for k, v in (cfg.get("toolbox") or {}).items() if isinstance(v, dict)}
    top: dict = {}
    overrides = {}
    for tool_id, change in changes.items():
        tool = get(tool_id)
        if tool is None or platform not in tool.platforms or not isinstance(change, dict):
            return {**state(cfg, platform), "error": f"Unknown tool {str(tool_id)[:40]}."}
        on = is_on(cfg, tool)
        main = _chosen_hotkey(cfg, tool, platform)
        extra = {s.id: _chosen_shortcut(cfg, tool, s, platform) for s in tool.shortcuts}
        entry = box.setdefault(tool.id, {})
        if "on" in change:
            if type(change["on"]) is not bool:
                return {**state(cfg, platform), "error": "Use a switch to turn a tool on or off."}
            on = change["on"]
            if tool.config_keys.get("on"):
                top[tool.config_keys["on"]] = on
            else:
                entry["on"] = on
        if "hotkey" in change:
            value = normalize(change["hotkey"], platform)
            if value is None:
                return {**state(cfg, platform), "error": _invalid(tool.name, platform)}
            main = value
            if tool.config_keys.get(platform):
                top[tool.config_keys[platform]] = value
            else:
                entry[platform] = value
        asked = change.get("shortcuts")
        if asked is not None:
            if not isinstance(asked, dict):
                return {**state(cfg, platform), "error": "Shortcuts must be a list of keys."}
            known = {s.id: s for s in tool.shortcuts}
            for sid, spec in asked.items():
                value = normalize(spec, platform)
                if sid not in known or value is None:
                    return {**state(cfg, platform), "error": _invalid(tool.name, platform)}
                extra[sid] = value
                entry.setdefault("keys", {}).setdefault(sid, {})[platform] = value
        overrides[tool.id] = (on, main, extra)
    problems = clashes(cfg, platform, overrides)
    new = [p for p in problems if p["id"].split(".")[0] in overrides]
    if new:
        p = new[0]
        return {**state(cfg, platform), "error": f"{p['label']} is already used by {p['with']}. Choose other keys.",
                "clashes": problems}
    top["toolbox"] = box
    persist(cfg, top)
    return state(cfg, platform)


def _invalid(name, platform):
    keys = "⌘, ⌃ or ⌥" if platform == MAC else "Ctrl, Alt or Win"
    return f"That shortcut can’t be used for {name}. Use {keys} with a letter, number, F-key or arrow."


def open_tool(cfg: dict, tool_id: str, action: str = "open") -> dict:
    """Open a tool (or run one of its launcher actions) from the hub. Native tools open in the app itself."""
    tool = get(tool_id)
    if tool is None:
        return {"ok": False, "error": "Unknown tool."}
    if not is_on(cfg, tool):
        return {"ok": False, "error": f"{tool.name} is off. Turn it on in Settings › Toolbox."}
    if tool.opener is not None:
        return tool.opener(cfg, action) or {"ok": True}
    if tool.page:
        return {"ok": True, "page": tool.page}
    return {"ok": True, "native": tool.id}


# --------------------------------------------------------------------------- native registration


def bindings(cfg: dict, platform: str) -> list[dict]:
    """The shortcuts the Mac app or the Windows key helper registers for tools that are on. A tool that registers its
    own opening shortcut (`managed=False`) still has its extra shortcuts registered here."""
    out = []
    for tool in enabled(cfg, platform):
        main = _chosen_hotkey(cfg, tool, platform)
        if main != OFF and tool.managed:
            out.append({"tool": tool.id, "shortcut": "", "keys": main, "page": tool.page})
        for sid, spec in shortcuts(cfg, tool, platform).items():
            if spec != OFF:
                out.append({"tool": tool.id, "shortcut": sid, "keys": spec, "page": tool.page})
    return out


def publish(cfg: dict, data_dir, platform: str) -> None:
    """Write data/toolbox-<platform>.json, which the native side reads synchronously when it registers shortcuts
    (at launch and when Settings saves), so pressing a tool's shortcut never waits on the server."""
    import json
    import os
    import secrets
    from pathlib import Path
    path = Path(data_dir) / f"toolbox-{platform}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".toolbox-{secrets.token_hex(6)}.tmp")
    try:
        tmp.write_text(json.dumps({"version": 1, "bindings": bindings(cfg, platform)}), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


_WIN_MODS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}
_WIN_KEYS = {"space": 0x20, "return": 0x0D, "tab": 0x09, "escape": 0x1B, "delete": 0x2E, "left": 0x25, "up": 0x26,
             "right": 0x27, "down": 0x28, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
             ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC,
             "]": 0xDD, "'": 0xDE}


def win_hotkey(spec: str) -> tuple[int, int] | None:
    """(modifiers, virtual key) for RegisterHotKey, with MOD_NOREPEAT; None for "off" or an unusable spec."""
    v = normalize(spec, WIN)
    if v in (None, OFF):
        return None
    if v == "copilot":
        return 0x4000 | 0x8 | 0x4, 0x86  # Win+Shift+F23
    *mods, key = v.split("+")
    if len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif _FKEY.fullmatch(key):
        vk = 0x6F + int(key[1:])
    else:
        vk = _WIN_KEYS[key]
    return 0x4000 | sum(_WIN_MODS[m] for m in mods), vk


def platform_name() -> str:
    import sys
    return MAC if sys.platform == "darwin" else WIN
