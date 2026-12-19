"""Move your Toolbox setup between a Mac and a PC: export it to one file, import it on the other computer.

The file holds three parts, and an import can take any of them:

* Shortcuts: each Toolbox tool's switch and shortcuts, and Capy's own shortcuts. A shortcut set on the other kind of
  computer is translated, the way Capy's own defaults pair up: ⌃ stays Ctrl, ⌥ becomes Alt and ⌘ becomes Win
  (⌃⌥V on a Mac is Ctrl+Alt+V on a PC). A shortcut that this computer, another tool or Capy already uses is skipped
  and named, never forced, and a tool this computer doesn't have is left out.
* Snippets: every snippet, matched by trigger. An imported snippet replaces one here with the same trigger.
* Window layouts: frames are kept as fractions of a display's usable area, so they fit any screen. Apps are matched
  across systems (Chrome is com.google.Chrome on a Mac and chrome.exe on Windows) through APPS; windows of an app
  with no match are left out. A layout replaces the one saved here for the same displays. One from another computer
  has its own displays, so it isn't restored on its own when displays change: choose it in the saved list, and
  windows on a display this computer lacks go to the main one.

Nothing in the file is a secret: it is the same settings the Toolbox already keeps in config.json, snippets.json
and window-layouts.json. The Mac app writes window-layouts.json in Swift's Codable shape (CapyCore/WindowLayouts.swift),
the Windows app in windowlayouts.py's, so this module reads and writes both.

    doc = export(cfg, DATA, "mac")
    preview(cfg, DATA, "win", doc)                    # what an import would do, changing nothing
    apply(cfg, DATA, "win", doc, persist)             # do it; persist(cfg, changes) writes config.json
"""
from __future__ import annotations

import copy
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import snippets
import toolbox
import windowlayouts

FORMAT = "capy-toolbox-setup"
VERSION = 1
PARTS = ("shortcuts", "snippets", "layouts")
LAYOUTS_FILE = "window-layouts.json"
MAX_LAYOUT_WINDOWS = 200

# The same app's id on each system: a Mac bundle id and a Windows program name. Finder and File Explorer, and
# Terminal and Windows Terminal, are paired because each is that system's own app for the job.
APPS: tuple[tuple[str, str], ...] = (
    ("com.google.Chrome", "chrome.exe"),
    ("com.microsoft.edgemac", "msedge.exe"),
    ("org.mozilla.firefox", "firefox.exe"),
    ("com.brave.Browser", "brave.exe"),
    ("company.thebrowser.Browser", "arc.exe"),
    ("com.operasoftware.Opera", "opera.exe"),
    ("com.vivaldi.Vivaldi", "vivaldi.exe"),
    ("com.tinyspeck.slackmacgap", "slack.exe"),
    ("com.microsoft.teams2", "ms-teams.exe"),
    ("com.microsoft.teams", "teams.exe"),
    ("us.zoom.xos", "zoom.exe"),
    ("com.hnc.Discord", "discord.exe"),
    ("net.whatsapp.WhatsApp", "whatsapp.exe"),
    ("ru.keepcoder.Telegram", "telegram.exe"),
    ("com.microsoft.VSCode", "code.exe"),
    ("com.todesktop.230313mzl4w4u92", "cursor.exe"),
    ("com.sublimetext.4", "sublime_text.exe"),
    ("com.jetbrains.intellij", "idea64.exe"),
    ("com.jetbrains.pycharm", "pycharm64.exe"),
    ("com.microsoft.Word", "winword.exe"),
    ("com.microsoft.Excel", "excel.exe"),
    ("com.microsoft.Powerpoint", "powerpnt.exe"),
    ("com.microsoft.Outlook", "outlook.exe"),
    ("com.microsoft.onenote.mac", "onenote.exe"),
    ("notion.id", "notion.exe"),
    ("md.obsidian", "obsidian.exe"),
    ("com.figma.Desktop", "figma.exe"),
    ("com.spotify.client", "spotify.exe"),
    ("com.1password.1password", "1password.exe"),
    ("com.postmanlabs.mac", "postman.exe"),
    ("com.docker.docker", "docker desktop.exe"),
    ("com.apple.finder", "explorer.exe"),
    ("com.apple.Terminal", "windowsterminal.exe"),
)
_TO_WIN = {mac.lower(): win for mac, win in APPS}
_TO_MAC = {win: mac for mac, win in APPS}
_MOD_TO_WIN = {"ctrl": "ctrl", "option": "alt", "cmd": "win", "shift": "shift"}
_MOD_TO_MAC = {v: k for k, v in _MOD_TO_WIN.items()}


class SetupError(ValueError):
    """The file isn't a Toolbox setup Capy can read. The message is shown as is."""


# --------------------------------------------------------------------------- shortcuts


def translate(spec, source: str, target: str) -> str | None:
    """A shortcut from one system in the other's spelling ("ctrl+option+v" -> "ctrl+alt+v"), "off", or None when
    it can't be used there (the Copilot key has no Mac twin)."""
    value = toolbox.normalize(spec, source)
    if value is None or value == toolbox.OFF or source == target:
        return value
    if value == "copilot":
        return None
    *mods, key = value.split("+")
    table = _MOD_TO_WIN if target == toolbox.WIN else _MOD_TO_MAC
    return toolbox.normalize("+".join([table[m] for m in mods] + [key]), target)


def _custom(value, default: str, platform: str) -> str | None:
    """A chosen shortcut in canonical spelling, or None when it is the default (nothing to carry over)."""
    if value is None:
        return None
    chosen = toolbox.normalize(value, platform)
    return chosen if chosen is not None and chosen != toolbox.normalize(default, platform) else None


def _export_shortcuts(cfg: dict, platform: str) -> dict:
    tools = {}
    for tool in toolbox.tools():
        saved = toolbox._saved(cfg, tool.id)
        # A switch only means something on a computer that has the tool.
        entry: dict = {"on": toolbox.is_on(cfg, tool)} if platform in tool.platforms else {}
        for p in toolbox.PLATFORMS:
            if p not in tool.platforms:
                continue
            key = tool.config_keys.get(p)
            spec = _custom(cfg.get(key) if key else saved.get(p), toolbox.default_hotkey(tool, p), p)
            if spec is not None:
                entry[p] = spec
        keys = _dict(saved.get("keys"))
        extra = {}
        for s in tool.shortcuts:
            chosen = _dict(keys.get(s.id))
            specs = {p: v for p in toolbox.PLATFORMS if p in tool.platforms
                     and (v := _custom(chosen.get(p), getattr(s, p), p)) is not None}
            if specs:
                extra[s.id] = specs
        if extra:
            entry["shortcuts"] = extra
        if entry:
            tools[tool.id] = entry
    core = {}
    for platform, table in toolbox.CORE.items():
        specs = {k: v for k, (_name, default) in table.items() if (v := _custom(cfg.get(k), default, platform)) is not None}
        if specs:
            core[platform] = specs
    return {"tools": tools, "core": core}


_CORE_KEY = re.compile(r"[a-z0-9]|f\d{1,2}|space")


def _core_ok(spec: str, platform: str) -> bool:
    """Capy's own shortcuts are registered by the app and its helpers, which take a letter, number, F-key or Space
    with modifiers, and can't be turned off (myrecall.save_prefs and save_mac_prefs)."""
    if spec in (toolbox.OFF, "copilot"):
        return spec == "copilot" and platform == toolbox.WIN
    *mods, key = spec.split("+")
    return bool(_CORE_KEY.fullmatch(key)) and (platform == toolbox.MAC or len(mods) <= 3)


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _other(platform: str) -> str:
    return toolbox.WIN if platform == toolbox.MAC else toolbox.MAC


def _pick(specs, platform: str) -> tuple[str | None, bool]:
    """The value an import uses on `platform` from {"mac": spec, "win": spec}: this system's own, else the other's
    translated. (spec or None, whether it was translated)."""
    if not isinstance(specs, dict):
        return None, False
    if platform in specs:
        return toolbox.normalize(specs[platform], platform), False
    other = _other(platform)
    if other in specs:
        return translate(specs[other], other, platform), True
    return None, False


def _set_tool(trial: dict, tool: toolbox.Tool, field: str, value) -> None:
    """Write one tool setting into a config the way toolbox.save does (its own config key when it has one)."""
    key = tool.config_keys.get(field)
    if key:
        trial[key] = value
        return
    box = trial.setdefault("toolbox", {})
    entry = box.setdefault(tool.id, {})
    entry[field] = value


def _set_extra(trial: dict, tool: toolbox.Tool, sid: str, platform: str, value: str) -> None:
    box = trial.setdefault("toolbox", {})
    box.setdefault(tool.id, {}).setdefault("keys", {}).setdefault(sid, {})[platform] = value


def _clash_keys(cfg: dict, platform: str) -> set:
    return {frozenset((c["id"], c.get("with_id") or c["with"])) for c in toolbox.clashes(cfg, platform)}


def _plan_shortcuts(cfg: dict, platform: str, part: dict) -> tuple[dict, list[dict], list[dict]]:
    """Apply the file's shortcuts to a copy of `cfg`. Returns (the config keys that change, what changed, what was
    skipped and why). Each change is tried on its own; one that adds a clash is skipped."""
    if not isinstance(part, dict):
        return {}, [], []
    trial = copy.deepcopy(cfg)
    box = trial.get("toolbox")
    trial["toolbox"] = {k: dict(v) for k, v in box.items() if isinstance(v, dict)} if isinstance(box, dict) else {}
    changed: list[dict] = []
    skipped: list[dict] = []

    def attempt(owner: str, name: str, spec: str, write: Callable[[dict], None]) -> None:
        before = _clash_keys(trial, platform)
        test = copy.deepcopy(trial)
        write(test)
        added = _clash_keys(test, platform) - before
        if added:
            clash = next(c for c in toolbox.clashes(test, platform)
                         if frozenset((c["id"], c.get("with_id") or c["with"])) in added)
            skipped.append({"id": owner, "name": name, "keys": spec, "label": toolbox.label(spec, platform),
                            "reason": f"already used by {clash['with'] if clash['id'] == owner else clash['name']}"})
            return
        write(trial)
        changed.append({"id": owner, "name": name, "keys": spec, "label": toolbox.label(spec, platform)})

    tools = _dict(part.get("tools"))
    # Switches first, so a tool that is off here and on in the file has its shortcuts checked as active.
    for tool_id, entry in tools.items():
        tool = toolbox.get(str(tool_id))
        if tool is None or not isinstance(entry, dict) or type(entry.get("on")) is not bool:
            continue
        if platform in tool.platforms and toolbox.is_on(trial, tool) != entry["on"]:
            _set_tool(trial, tool, "on", entry["on"])
            changed.append({"id": tool.id, "name": tool.name, "on": entry["on"]})
    for tool_id, entry in tools.items():
        tool = toolbox.get(str(tool_id))
        if not isinstance(entry, dict):
            continue
        if tool is None:
            if any(k in entry for k in toolbox.PLATFORMS) or entry.get("shortcuts"):
                skipped.append({"id": str(tool_id)[:40], "name": str(tool_id)[:40], "reason": "not in this version of Capy"})
            continue
        if platform not in tool.platforms:
            if any(k in entry for k in toolbox.PLATFORMS) or entry.get("shortcuts"):
                skipped.append({"id": tool.id, "name": tool.name, "reason": "not available on this computer"})
            continue
        # The other system's own choice is kept as written, so exporting from here carries it back unchanged.
        other = _other(platform)
        if other in tool.platforms and other in entry and (value := toolbox.normalize(entry[other], other)) is not None:
            _set_tool(trial, tool, other, value)
        spec, translated = _pick({k: entry[k] for k in toolbox.PLATFORMS if k in entry}, platform)
        if spec is None and (platform in entry or other in entry):
            skipped.append({"id": tool.id, "name": tool.name, "reason": "has no matching keys here"})
        elif spec is not None and spec != toolbox._chosen_hotkey(trial, tool, platform):
            attempt(tool.id, tool.name, spec, lambda c: _set_tool(c, tool, platform, spec))
        known = {s.id: s for s in tool.shortcuts}
        extra = _dict(entry.get("shortcuts"))
        for sid, specs in extra.items():
            shortcut = known.get(sid)
            if shortcut is None or not isinstance(specs, dict):
                continue
            owner, name = f"{tool.id}.{sid}", f"{tool.name}: {shortcut.title}"
            if other in specs and (value := toolbox.normalize(specs[other], other)) is not None:
                _set_extra(trial, tool, sid, other, value)
            spec, _ = _pick(specs, platform)
            if spec is None:
                skipped.append({"id": owner, "name": name, "reason": "has no matching keys here"})
            elif spec != toolbox._chosen_shortcut(trial, tool, shortcut, platform):
                keys: str = spec
                attempt(owner, name, keys, lambda c: _set_extra(c, tool, sid, platform, keys))
    core = _dict(part.get("core"))
    for key, (name, default) in toolbox.CORE[platform].items():
        specs = {p: v.get(key) for p, v in core.items() if isinstance(v, dict) and key in v}
        # Capy's own shortcuts have different config keys on each system: pair them by name.
        if not specs:
            twin = next((k for k, (n, _d) in toolbox.CORE[_other(platform)].items() if n == name), None)
            mine = _dict(core.get(_other(platform)))
            if twin and twin in mine:
                specs = {_other(platform): mine[twin]}
        spec, _ = _pick(specs, platform)
        if spec is None or spec == toolbox.normalize(trial.get(key, default), platform):
            continue
        if not _core_ok(spec, platform):
            skipped.append({"id": key, "name": name, "keys": spec, "label": toolbox.label(spec, platform),
                            "reason": "can’t open Capy’s own features here"})
            continue
        attempt(key, name, spec, lambda c: c.__setitem__(key, spec))
    changes = {k: v for k, v in trial.items() if k == "toolbox" or cfg.get(k) != v}
    if changes.get("toolbox") == (cfg.get("toolbox") or {}):
        changes.pop("toolbox")
    return changes, changed, skipped


# --------------------------------------------------------------------------- snippets


def _export_snippets(data: Path) -> dict:
    state = snippets.Store(data).load()
    keep = ("trigger", "name", "kind", "body", "enabled")
    return {"enabled": state["enabled"], "items": [{k: s[k] for k in keep if k in s} for s in state["snippets"]]}


def _plan_snippets(data: Path, part) -> dict:
    """{"items": [checked snippets], "added", "replaced", "same", "invalid"}."""
    if not isinstance(part, dict) or not isinstance(part.get("items"), list):
        return {"items": [], "added": 0, "replaced": 0, "same": 0, "invalid": 0}
    current = {s["trigger"]: s for s in snippets.Store(data).load()["snippets"]}
    items, seen = [], set()
    added = replaced = same = invalid = 0
    for raw in part["items"][:snippets.MAX_SNIPPETS]:
        try:
            clean = snippets.check({k: v for k, v in raw.items() if k != "id"} if isinstance(raw, dict) else raw)
        except snippets.SnippetError:
            invalid += 1
            continue
        if clean["trigger"] in seen:
            continue
        seen.add(clean["trigger"])
        mine = current.get(clean["trigger"])
        if mine is None:
            added += 1
        elif all(mine.get(k) == clean[k] for k in ("name", "kind", "body", "enabled")):
            same += 1
            continue
        else:
            replaced += 1
        items.append(clean)
    return {"items": items, "added": added, "replaced": replaced, "same": same, "invalid": invalid}


# --------------------------------------------------------------------------- window layouts


def map_app(app: str, source: str, target: str) -> str | None:
    """The same app's id on `target`, or None when Capy doesn't know it there."""
    if source == target:
        return app
    if target == toolbox.WIN:
        return _TO_WIN.get(app.lower())
    return _TO_MAC.get(app.lower())


def _number(v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > 1e6:
        raise ValueError("bad number")
    return float(v)


def _frame(raw) -> list[float]:
    """[x, y, w, h] from either shape: a flat list (Windows) or [[x, y], [w, h]] (Swift's CGRect)."""
    if isinstance(raw, list) and len(raw) == 2 and all(isinstance(p, list) and len(p) == 2 for p in raw):
        raw = [*raw[0], *raw[1]]
    if not isinstance(raw, list) or len(raw) != 4:
        raise ValueError("bad frame")
    return [_number(v) for v in raw]


def _text(v, limit: int = 300) -> str:
    return v[:limit] if isinstance(v, str) else ""


def _saved_at(v) -> str:
    try:
        when = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        when = datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _neutral(layout) -> dict | None:
    """A layout in the file's shape from either app's file, or None when it can't be read."""
    if not isinstance(layout, dict) or not isinstance(layout.get("displays"), list):
        return None
    windows = []
    for w in layout.get("windows") or []:
        if not isinstance(w, dict) or not _text(w.get("app")):
            continue
        try:
            frame = _frame(w.get("frame"))
        except ValueError:
            continue
        maximized = w.get("maximized")
        if not isinstance(maximized, bool):
            maximized = all(abs(a - b) < 0.01 for a, b in zip(frame, (0, 0, 1, 1)))
        windows.append({"app": _text(w["app"]), "app_name": _text(w.get("app_name") or w.get("appName")) or _text(w["app"]),
                        "title": _text(w.get("title"), 1000), "display": _text(w.get("display")), "frame": frame,
                        "maximized": maximized})
    displays = sorted(d for d in (_text(x) for x in layout["displays"]) if d)
    if not displays:
        return None
    return {"id": _text(layout.get("id"), 64) or uuid.uuid4().hex, "name": _text(layout.get("name"), 120) or "Layout",
            "displays": displays, "windows": windows[:MAX_LAYOUT_WINDOWS], "saved": _saved_at(layout.get("saved"))}


def _read_layouts(data: Path) -> list[dict]:
    try:
        raw = json.loads((Path(data) / LAYOUTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = raw.get("layouts") if isinstance(raw, dict) else None
    return [x for x in map(_neutral, found if isinstance(found, list) else []) if x]


def _native(layout: dict, platform: str) -> dict:
    """A layout in the shape this system's app reads (Swift's Codable on a Mac)."""
    if platform == toolbox.WIN:
        return layout
    return {"id": layout["id"], "name": layout["name"], "displays": layout["displays"], "saved": layout["saved"],
            "windows": [{"app": w["app"], "appName": w["app_name"], "title": w["title"], "display": w["display"],
                         "frame": [w["frame"][:2], w["frame"][2:]]} for w in layout["windows"]]}


def _write_layouts(data: Path, layouts: list[dict], platform: str) -> None:
    path = Path(data) / LAYOUTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(layouts, key=lambda x: x["saved"], reverse=True)[:windowlayouts.LIMIT]
    out = {"layouts": [_native(x, platform) for x in ordered]}
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        tmp.write_text(json.dumps(out, indent=2, sort_keys=platform == toolbox.MAC), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _plan_layouts(data: Path, part, source: str, platform: str) -> dict:
    """{"layouts": [ready to save], "added", "replaced", "windows", "dropped", "apps_missing": [names]}."""
    out: dict = {"layouts": [], "added": 0, "replaced": 0, "windows": 0, "dropped": 0, "apps_missing": []}
    if not isinstance(part, list):
        return out
    mine = {tuple(x["displays"]) for x in _read_layouts(data)}
    missing: dict[str, None] = {}
    for raw in part[:windowlayouts.LIMIT]:
        layout = _neutral(raw)
        if not layout:
            continue
        kept = []
        for w in layout["windows"]:
            app = map_app(w["app"], source, platform)
            if app is None:
                missing[w["app_name"]] = None
                out["dropped"] += 1
                continue
            kept.append({**w, "app": app})
        if not kept:
            continue
        layout["windows"] = kept
        out["windows"] += len(kept)
        out["replaced" if tuple(layout["displays"]) in mine else "added"] += 1
        out["layouts"].append(layout)
    out["apps_missing"] = list(missing)[:20]
    return out


# --------------------------------------------------------------------------- the file


def export(cfg: dict, data: Path, platform: str, now: datetime | None = None) -> dict:
    """Everything an import needs, as one JSON-ready dict."""
    now = now or datetime.now(timezone.utc)
    return {"format": FORMAT, "version": VERSION, "from": platform,
            "exported": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "shortcuts": _export_shortcuts(cfg, platform), "snippets": _export_snippets(Path(data)),
            "layouts": _read_layouts(Path(data))}


def filename(now: datetime | None = None) -> str:
    return f"capy-toolbox-{(now or datetime.now()).strftime('%Y-%m-%d')}.json"


def _check(doc) -> str:
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise SetupError("That file isn’t a Capy Toolbox setup. Export one from Settings › Toolbox.")
    version = doc.get("version")
    if not isinstance(version, int) or version < 1:
        raise SetupError("That Toolbox setup file is damaged.")
    if version > VERSION:
        raise SetupError("That setup comes from a newer Capy. Update Capy on this computer, then import it again.")
    source = doc.get("from")
    if source not in toolbox.PLATFORMS:
        raise SetupError("That Toolbox setup file doesn’t say which computer it came from.")
    return str(source)


def _plan(cfg: dict, data: Path, platform: str, doc) -> dict:
    source = _check(doc)
    changes, changed, skipped = _plan_shortcuts(cfg, platform, doc.get("shortcuts"))
    return {"source": source, "config": changes, "changed": changed, "skipped": skipped,
            "snippets": _plan_snippets(Path(data), doc.get("snippets")),
            "snippets_enabled": (doc.get("snippets") or {}).get("enabled") if isinstance(doc.get("snippets"), dict) else None,
            "layouts": _plan_layouts(Path(data), doc.get("layouts"), source, platform)}


def _report(plan: dict, platform: str, parts) -> dict:
    s, lay = plan["snippets"], plan["layouts"]
    return {
        "from": plan["source"], "to": platform, "cross": plan["source"] != platform, "parts": list(parts),
        "shortcuts": {"changed": plan["changed"], "skipped": plan["skipped"]},
        "snippets": {k: s[k] for k in ("added", "replaced", "same", "invalid")},
        "layouts": {k: lay[k] for k in ("added", "replaced", "windows", "dropped", "apps_missing")},
    }


def preview(cfg: dict, data: Path, platform: str, doc) -> dict:
    """What `apply` would change, changing nothing."""
    return _report(_plan(cfg, data, platform, doc), platform, PARTS)


def apply(cfg: dict, data: Path, platform: str, doc, persist: Callable[[dict, dict], None],
          parts=PARTS) -> dict:
    """Import the chosen parts. `persist(cfg, changes)` writes top-level config keys (myrecall._persist_prefs)."""
    parts = [p for p in PARTS if p in parts]
    plan = _plan(cfg, data, platform, doc)
    if "shortcuts" in parts and plan["config"]:
        persist(cfg, plan["config"])
    if "snippets" in parts and plan["snippets"]["items"]:
        store = snippets.Store(Path(data))
        store.merge(plan["snippets"]["items"])
        if isinstance(plan["snippets_enabled"], bool):
            store.set_enabled(plan["snippets_enabled"])
    if "layouts" in parts and plan["layouts"]["layouts"]:
        incoming = plan["layouts"]["layouts"]
        keys = {tuple(x["displays"]) for x in incoming}
        kept = [x for x in _read_layouts(Path(data)) if tuple(x["displays"]) not in keys]
        lock = getattr(windowlayouts.instance(), "store", None)
        if lock is not None and platform == toolbox.WIN:
            with lock.lock:
                _write_layouts(Path(data), incoming + kept, platform)
        else:
            _write_layouts(Path(data), incoming + kept, platform)
    report = _report(plan, platform, parts)
    report["message"] = summary(report)
    return report


def summary(report: dict) -> str:
    """One plain sentence for Settings, naming what came over."""
    bits = []
    if "shortcuts" in report["parts"]:
        n = len([c for c in report["shortcuts"]["changed"] if "keys" in c])
        if n:
            bits.append(f"{n} shortcut{'s' * (n != 1)}")
    if "snippets" in report["parts"]:
        n = report["snippets"]["added"] + report["snippets"]["replaced"]
        if n:
            bits.append(f"{n} snippet{'s' * (n != 1)}")
    if "layouts" in report["parts"]:
        n = report["layouts"]["added"] + report["layouts"]["replaced"]
        if n:
            bits.append(f"{n} window layout{'s' * (n != 1)}")
    text = "Imported " + (", ".join(bits[:-1]) + " and " + bits[-1] if len(bits) > 1 else bits[0]) + "." if bits \
        else "Everything in that file already matches this computer."
    skipped = report["shortcuts"]["skipped"] if "shortcuts" in report["parts"] else []
    if skipped:
        text += f" Skipped {len(skipped)} shortcut{'s' * (len(skipped) != 1)}: " + "; ".join(
            f"{s['name']} ({s.get('label', '')} {s['reason']})".replace("( ", "(") for s in skipped[:3]) + "."
    return text
