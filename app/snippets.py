"""Text snippets: type a short trigger such as ;sig anywhere and Capy replaces it with the saved text.

This module is the platform-neutral half. It keeps the snippet list, checks edits, matches triggers against the
characters typed so far and renders a snippet body into the text to insert. The keyboard watchers live elsewhere:
snippets_win.py (a low-level keyboard hook in this process) and SnippetExpander.swift in the Mac app, which asks
this process to render through /api/snippets/expand.

Privacy: typed characters only ever sit in a short in-memory buffer (MAX_TRIGGER characters) inside the watcher.
They are never logged, stored or sent anywhere. Only a matched trigger reaches this module. Watchers never expand
in a password field or while the system's secure keyboard entry is on.

Body syntax (everything else is inserted as written):
    {date}  {date:YYYY-MM-DD}  {date+3d:ddd MMM D}   today, or offset by d (days), w (weeks), m (months), y (years)
    {time}  {time:HH:mm}                             the current time
    {clipboard}                                      the clipboard's text
    {cursor}                                         where the caret ends up after the text goes in
    {field:Name}  {field:Name=default}               asked for before the text goes in; the same name is asked once
    {choice:Name=one|two|three}                      a pick list, asked the same way
    {{ and }}                                        literal braces
An AI snippet treats its rendered body as an instruction for the local model and rewrites the clipboard's text
(";fix" fixes spelling and grammar of whatever you copied). The model runs on this computer.
"""
from __future__ import annotations

import base64
import calendar
import html
import datetime as dt
import json
import os
import re
import sys
import threading
import unicodedata
import uuid
from pathlib import Path

MAX_TRIGGER = 32
MAX_BODY = 20_000
MAX_SNIPPETS = 2_000
MAX_NAME = 80
MAX_FIELD_VALUE = 4_000
MAX_AI_INPUT = 12_000
FILE = "snippets.json"

# What the Tools page shows for Snippets. Settings › Toolbox lists the tool from app/toolbox_tools/snippets.py.
TOOLBOX_ENTRY = {
    "id": "snippets",
    "name": "Text snippets",
    "summary": "Type a short trigger like ;sig and Capy types the rest",
    "page": "snippets",
    "mac_hotkey": "off",  # Expansion follows what you type; no shortcut opens it.
    "win_hotkey": "off",
    "keywords": ("textexpander", "text expansion", "abbreviation", "autotext", "signature"),
}


def toolbox_on(cfg: dict | None) -> bool:
    """Settings › Toolbox's switch for Snippets (on unless switched off), read through the Toolbox registry."""
    cfg = cfg or {}
    try:
        import toolbox
        if toolbox.get("snippets") is not None:
            return toolbox.is_on(cfg, "snippets")
    except ImportError:
        pass
    box = cfg.get("toolbox")
    entry = box.get("snippets") if isinstance(box, dict) else None
    return not (isinstance(entry, dict) and entry.get("on") is False)


DEFAULTS = [
    {"trigger": ";sig", "name": "Email signature", "kind": "text", "body": "Best,\nYour Name"},
    {"trigger": ";date", "name": "Today's date", "kind": "text", "body": "{date}"},
    {"trigger": ";iso", "name": "Date and time (ISO)", "kind": "text", "body": "{date:YYYY-MM-DD} {time:HH:mm}"},
    {"trigger": ";shrug", "name": "Shrug", "kind": "text", "body": "¯\\_(ツ)_/¯"},
    {"trigger": ";mtg", "name": "Meeting follow-up", "kind": "text",
     "body": "Hi {field:Name},\n\nThanks for meeting {choice:When=today|yesterday|this week}. {cursor}\n\nBest,"},
    {"trigger": ";fix", "name": "Fix spelling and grammar (AI)", "kind": "ai",
     "body": "Fix the spelling, grammar and punctuation. Keep the meaning, tone and language."},
    {"trigger": ";short", "name": "Make it shorter (AI)", "kind": "ai",
     "body": "Rewrite this to be about half as long. Keep the meaning and tone."},
]

_TRIGGER = re.compile(r"[^\s{}]{2,%d}" % MAX_TRIGGER)
_TOKEN = re.compile(r"\{\{|\}\}|\{([a-z]+)([^{}]*)\}")
_OFFSET = re.compile(r"([+-])(\d{1,4})([bdwmyh])")
_FIELD_NAME = re.compile(r"[^{}=|:\n]{1,40}")
_DATE_PARTS = re.compile(r"YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd|HH|H|hh|h|mm|ss|A|a|\[[^\]]*\]")
_lock = threading.RLock()


class SnippetError(ValueError):
    pass


# --------------------------------------------------------------------------- storage


def check_group(raw, trigger):
    if not isinstance(raw, dict):
        raise SnippetError("Choose a snippet group.")
    name, prefix, mode = raw.get("name"), raw.get("prefix", ""), raw.get("mode", "all")
    apps, delimiters = raw.get("apps", []), raw.get("delimiters", "")
    if not isinstance(name, str) or not name.strip() or len(name) > 48 or not name.isprintable():
        raise SnippetError("Group names must be 1 to 48 characters.")
    if (not isinstance(prefix, str) or len(prefix) > 8 or not prefix.isprintable() or re.search(r"[\s{}]", prefix)
            or unicodedata.normalize("NFC", prefix) != prefix):
        raise SnippetError("Use up to 8 prefix characters without spaces or braces.")
    if (not isinstance(delimiters, str) or len(delimiters) > 20
            or any(c not in " .,;:!?/-_()[]'\"" for c in delimiters)):
        raise SnippetError("Use spaces or punctuation as delimiters.")
    if len(prefix + trigger) + bool(delimiters) > MAX_TRIGGER:
        raise SnippetError("Shorten the group prefix or trigger to fit 32 characters including the delimiter.")
    if (mode not in ("all", "only", "except") or not isinstance(apps, list) or len(apps) > 64
            or any(not isinstance(a, str) or len(a) > 140 or not a.isprintable() or not a.strip() for a in apps)
            or (mode != "all" and not apps)):
        raise SnippetError("Add at least one app name for an app-specific group.")
    return {"name": name.strip(), "prefix": prefix, "mode": mode, "apps": list(dict.fromkeys(a.strip() for a in apps)),
            "delimiters": "".join(dict.fromkeys(delimiters)), "keep": raw.get("keep", True) is not False,
            "enabled": raw.get("enabled", True) is not False}


def permitted(item, apps):
    rule = item.get("group", {})
    if not rule.get("enabled", True):
        return False
    if rule.get("mode", "all") == "all":
        return True
    names = {a.casefold() for a in apps if isinstance(a, str) and a}
    if not names:
        return False
    matched = any(a.casefold() in names for a in rule["apps"])
    return matched if rule["mode"] == "only" else not matched


def typed_keys(item):
    group = item.get("group", {})
    stem = group.get("prefix", "") + item["trigger"]
    return [stem + char for char in group.get("delimiters", "")] or [stem]


def trigger_map(items):
    live = {}
    for s in items:
        if s["enabled"] and s.get("group", {}).get("enabled", True):
            for key in typed_keys(s):
                if key in live:
                    raise SnippetError("Two snippets would use the same shortcut. Change a group prefix or trigger.")
                live[key] = s
    return live


def expansion_target(store, typed, cfg, apps, picker=False):
    if not isinstance(typed, str) or not isinstance(apps, list) or len(apps) > 4:
        return None, ""
    state = store.load()
    if not state["enabled"] or not toolbox_on(cfg):
        return None, ""
    item = store.find(typed, cfg) if picker else trigger_map(state["snippets"]).get(typed)
    if not item or not permitted(item, apps):
        return None, ""
    rule = item.get("group", {})
    suffix = typed[-1:] if not picker and rule.get("delimiters") and rule["keep"] else ""
    return item["trigger"], suffix


def retain_delimiter(result, suffix):
    if not suffix or result.get("status") != "ok":
        return
    result["text"] += suffix
    if result.get("cursor_back"):
        result["cursor_back"] += 1
    if result.get("steps"):
        result["steps"][-1]["text"] += suffix
    if result.get("html"):
        result["html"] += html.escape(suffix)


class Store:
    """The snippet list in DATA/snippets.json. `version` changes on every save so watchers know to refresh."""

    def __init__(self, data: Path):
        self.path = Path(data) / FILE
        self._usage_path = self.path.with_name("snippet-counts.json")
        self._cache: dict | None = None
        self._mtime: int | None = None

    def load(self) -> dict:
        with _lock:
            try:
                mtime = self.path.stat().st_mtime_ns
            except FileNotFoundError:
                if self._cache is None:
                    self._cache = _fresh()
                return self._cache
            if self._cache is not None and mtime == self._mtime:
                return self._cache
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                state = _clean_state(raw)
            except (OSError, ValueError, TypeError):
                state = self._cache or _fresh()
            self._cache, self._mtime = state, mtime
            return state

    def _write(self, state: dict):
        trigger_map(state["snippets"])
        state["version"] = uuid.uuid4().hex[:12]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
        self._cache, self._mtime = state, self.path.stat().st_mtime_ns

    def _usage(self, state):
        try:
            counts = json.loads(self._usage_path.read_bytes())
        except (OSError, ValueError, RecursionError):
            counts = state.get("usage", {})
        ids = {s["id"] for s in state["snippets"]}
        if not isinstance(counts, dict):
            return {}
        return {k: v for k, v in counts.items() if k in ids and isinstance(v, list) and len(v) == 2
                and all(type(n) is int and n >= 0 for n in v)}

    def listing(self, cfg: dict | None = None) -> dict:
        state = self.load()
        allow: dict[str, str] = {}
        if sys.platform == "darwin":
            import platform_macos
            allow = {"app_control": platform_macos.app_control_name()}
        return {**allow, "enabled": state["enabled"], "toolbox_on": toolbox_on(cfg), "version": state["version"],
                "snippets": state["snippets"], "usage": self._usage(state), "versions": state.get("versions", []), "tool": {k: v for k, v in TOOLBOX_ENTRY.items() if k != "keywords"}}

    def triggers(self, cfg: dict | None = None) -> dict:
        """What a watcher needs, and nothing more: the bodies stay here."""
        state = self.load()
        on = state["enabled"] and toolbox_on(cfg)
        live = sorted(trigger_map(state["snippets"])) if on else []
        return {"enabled": on, "version": state["version"], "triggers": live}

    def searchable(self, cfg: dict | None = None) -> list[dict]:
        """The snippets the launcher can offer in any app: switched on, and not kept to certain apps. Bodies read as typed: { for {{."""
        state = self.load()
        if not (state["enabled"] and toolbox_on(cfg)):
            return []
        usage = self._usage(state)
        return [{"id": s["id"], "trigger": s["trigger"], "name": s.get("name", ""),
                 "body": s["body"].replace("{{", "{").replace("}}", "}"),
                 "typed": s.get("group", {}).get("prefix", "") + s["trigger"], "uses": usage.get(s["id"], [0])[0]}
                for s in state["snippets"] if s["enabled"] and permitted(s, ())]

    def find(self, trigger: str, cfg: dict | None = None) -> dict | None:
        state = self.load()
        if not (state["enabled"] and toolbox_on(cfg)):
            return None
        return next((s for s in state["snippets"] if s["enabled"] and s["trigger"] == trigger), None)

    def note_use(self, trigger, characters):
        with _lock:
            state = self.load()
            item = next((s for s in state["snippets"] if s["trigger"] == trigger), None)
            if not item:
                return
            usage = self._usage(state)
            counts = usage.setdefault(item["id"], [0, 0])
            counts[0] += 1
            counts[1] += max(0, characters - len(trigger))
            # Usage cannot invalidate the trigger list or block a successful expansion.
            try:
                import backup
                self.path.parent.mkdir(parents=True, exist_ok=True)
                backup._write_config(self._usage_path, json.dumps(usage).encode())
            except OSError:
                pass

    @staticmethod
    def archive(state, item):
        versions = state.setdefault("versions", [])
        versions.insert(0, dict(item, saved=dt.datetime.now().isoformat(timespec="seconds")))
        del versions[40:]

    def save(self, snippet: dict) -> dict:
        with _lock:
            state = json.loads(json.dumps(self.load()))
            clean = check(snippet)
            items = state["snippets"]
            clash = next((s for s in items if s["trigger"] == clean["trigger"] and s["id"] != clean.get("id")), None)
            if clash:
                raise SnippetError(f"{clean['trigger']} is already used by “{clash['name']}”.")
            if clean.get("id"):
                for i, s in enumerate(items):
                    if s["id"] == clean["id"]:
                        self.archive(state, s)
                        items[i] = clean
                        break
                else:
                    raise LookupError("That snippet no longer exists.")
            else:
                if len(items) >= MAX_SNIPPETS:
                    raise SnippetError(f"You can keep up to {MAX_SNIPPETS} snippets.")
                clean["id"] = uuid.uuid4().hex[:12]
                items.append(clean)
            if "group" in clean:
                group = clean["group"]
                for i, other in enumerate(items):
                    if (other["id"] != clean["id"] and other.get("group", {}).get("name", "").casefold() == group["name"].casefold()
                            and other["group"] != group):
                        self.archive(state, other)
                        items[i] = check(dict(other, group=group))
            trigger_map(items)
            self._write(state)
            return clean

    def quick(self, text: str) -> tuple[dict, bool]:
        """Keep some text as a snippet with a trigger Capy picks. (the snippet, True when it is new)."""
        text = text.replace("\r\n", "\n").strip()
        if not text:
            raise SnippetError("There’s no text to save.")
        body = text.replace("{", "{{").replace("}", "}}")  # the person's braces, not placeholders
        with _lock:
            items = self.load()["snippets"]
            same = next((s for s in items if s["body"].strip() == body), None)
            if same:
                return same, False
            trigger = suggest_trigger(text, items)
            if not trigger:
                raise SnippetError("Capy couldn’t think of a trigger. Add this one on the Snippets page.")
            return self.save({"trigger": trigger, "name": " ".join(text.split())[:40], "body": body}), True

    def delete(self, snippet_id: str):
        with _lock:
            state = json.loads(json.dumps(self.load()))
            kept = [s for s in state["snippets"] if s["id"] != snippet_id]
            if len(kept) == len(state["snippets"]):
                raise LookupError("That snippet no longer exists.")
            self.archive(state, next(s for s in state["snippets"] if s["id"] == snippet_id))
            state.get("usage", {}).pop(snippet_id, None)
            state["snippets"] = kept
            self._write(state)

    def merge(self, incoming: list[dict]) -> int:
        """Add snippets from another computer (Settings › Toolbox › Import). One with a trigger already here replaces
        it and keeps its id; snippets past MAX_SNIPPETS are left out. Returns how many were added or replaced."""
        with _lock:
            state = json.loads(json.dumps(self.load()))
            items = state["snippets"]
            where = {s["trigger"]: i for i, s in enumerate(items)}
            done = 0
            for raw in incoming:
                clean = check({k: v for k, v in raw.items() if k != "id"})
                if clean["trigger"] in where:
                    i = where[clean["trigger"]]
                    self.archive(state, items[i])
                    items[i] = {**clean, "id": items[i]["id"]}
                elif len(items) < MAX_SNIPPETS:
                    clean["id"] = uuid.uuid4().hex[:12]
                    where[clean["trigger"]] = len(items)
                    items.append(clean)
                else:
                    continue
                done += 1
            if done:
                self._write(state)
            return done

    def set_enabled(self, enabled: bool):
        with _lock:
            state = json.loads(json.dumps(self.load()))
            state["enabled"] = bool(enabled)
            self._write(state)


def _fresh() -> dict:
    return {"enabled": True, "version": "defaults",
            "snippets": [{**check(s), "id": f"default-{i}"} for i, s in enumerate(DEFAULTS)]}


def _clean_state(raw) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("snippets"), list):
        raise ValueError("bad snippets file")
    seen, items = set(), []
    for s in raw["snippets"][:MAX_SNIPPETS]:
        try:
            clean = check(s)
        except (SnippetError, TypeError):
            continue
        if clean["trigger"] in seen:
            continue
        seen.add(clean["trigger"])
        clean["id"] = str(s.get("id") or uuid.uuid4().hex[:12])[:40]
        items.append(clean)
    return {"enabled": raw.get("enabled", True) is not False, "version": str(raw.get("version") or "1")[:40],
            "snippets": items, "usage": raw.get("usage", {}), "versions": raw.get("versions", [])[:40]}


def check(snippet) -> dict:
    """Validate one snippet from the editor (or the file). Raises SnippetError with a message to show."""
    if not isinstance(snippet, dict):
        raise SnippetError("Expected a snippet.")
    trigger = snippet.get("trigger")
    if not isinstance(trigger, str) or not _TRIGGER.fullmatch(trigger):
        raise SnippetError(f"A trigger is 2 to {MAX_TRIGGER} characters with no spaces or braces, like ;sig.")
    if unicodedata.normalize("NFC", trigger) != trigger or any(unicodedata.category(c)[0] == "C" for c in trigger):
        raise SnippetError("Use plain typed characters in the trigger.")
    body = snippet.get("body")
    if not isinstance(body, str) or not body.strip():
        raise SnippetError("Write the text the trigger should type.")
    if len(body) > MAX_BODY:
        raise SnippetError(f"Keep a snippet under {MAX_BODY:,} characters.")
    kind = snippet.get("kind", "text")
    if kind not in ("text", "ai"):
        raise SnippetError("A snippet is plain text or AI.")
    name = snippet.get("name") or trigger
    if not isinstance(name, str):
        raise SnippetError("The name must be text.")
    fields(body)  # validate syntax and the native form limit
    out = {"trigger": trigger, "name": name.strip()[:MAX_NAME] or trigger, "kind": kind,
           "body": body.replace("\r\n", "\n"), "enabled": snippet.get("enabled", True) is not False}
    if snippet.get("formatted") is True and kind == "text":
        out["formatted"] = True
        logo = snippet.get("logo")
        if logo:
            if not isinstance(logo, str) or len(logo) > 90000 or not re.fullmatch(r"[a-zA-Z0-9+/]+=*", logo):
                raise SnippetError("Choose a smaller PNG.")
            try:
                png = base64.b64decode(logo, validate=True)
                if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) < 24 or any(
                        not 0 < int.from_bytes(png[i:i+4], "big") <= 600 for i in (16, 20)):
                    raise ValueError
            except ValueError:
                raise SnippetError("Use a PNG no larger than 600 pixels per side.")
            out["logo"] = logo
    if snippet.get("group") is not None:
        out["group"] = check_group(snippet["group"], trigger)
    if snippet.get("id"):
        out["id"] = str(snippet["id"])[:40]
    return out


# --------------------------------------------------------------------------- body templates


def parse(body: str) -> list:
    """Split a body into literal strings and (kind, argument) placeholders."""
    parts: list = []
    pos = 0
    for m in _TOKEN.finditer(body):
        if m.start() > pos:
            parts.append(_literal(body[pos:m.start()]))
        pos = m.end()
        if m.group(0) in ("{{", "}}"):
            parts.append(m.group(0)[0])
            continue
        kind, arg = m.group(1), m.group(2)
        if kind in ("date", "time"):
            offset, _, fmt = arg.partition(":")
            if offset and not _OFFSET.fullmatch(offset):
                raise SnippetError(f"Write a date offset like {{date+3d}} (d, w, m or y), not {m.group(0)}.")
            parts.append((kind, (offset, fmt)))
        elif kind == "include" and arg.startswith(":") and _TRIGGER.fullmatch(arg[1:]):
            parts.append((kind, arg[1:]))
        elif kind == "if" and arg.startswith(":") and "=" in arg and _FIELD_NAME.fullmatch(arg[1:].split("=", 1)[0]):
            parts.append((kind, arg[1:].split("=", 1)))
        elif kind in ("end", "tab", "return") and not arg:
            parts.append((kind, None))
        elif kind == "delay" and re.fullmatch(r":\d{1,4}", arg) and int(arg[1:]) <= 3000:
            parts.append((kind, int(arg[1:])))
        elif kind == "script" and arg in (":javascript", ":applescript", ":shell"):
            parts.append((kind, arg[1:]))
        elif kind in ("clipboard", "cursor") and not arg:
            if kind == "cursor" and ("cursor", None) in parts:
                raise SnippetError("Use {cursor} once.")
            parts.append((kind, None))
        elif kind in ("field", "choice", "multiline", "pickdate", "optional") and arg.startswith(":"):
            name, _, default = arg[1:].partition("=")
            name = name.strip()
            if not _FIELD_NAME.fullmatch(name):
                raise SnippetError(f"Give {m.group(0)} a short name, like {{field:Name}}.")
            options = [o.strip() for o in default.split("|") if o.strip()]
            if kind == "choice" and len(options) < 2:
                raise SnippetError(f"List two or more choices, like {{choice:{name}=yes|no}}.")
            if kind == "optional":
                if default not in ("", "no", "yes"):
                    raise SnippetError("Optional sections default to yes or no.")
                default = default or "no"
            if kind == "pickdate" and default:
                valid_date(default)
            parts.append((kind, (name, options if kind == "choice" else default)))
        else:
            raise SnippetError(f"Capy doesn’t know {m.group(0)}. Write {{{{ and }}}} for literal braces.")
    if pos < len(body):
        parts.append(_literal(body[pos:]))
    level = 0
    for part in parts:
        if isinstance(part, tuple):
            level += (part[0] in ("if", "optional")) - (part[0] == "end")
            if not 0 <= level <= 8:
                raise SnippetError("Check conditional sections. Nest up to eight.")
    if level:
        raise SnippetError("Close each conditional section with {end}.")
    return parts


def _literal(text: str) -> str:
    if "{" in text or "}" in text:
        raise SnippetError("Close every { with }, or write {{ and }} for literal braces.")
    return text


def resolve(store, body, cfg, chain=(), budget=None, apps=None):
    if budget is None:
        budget = [64]

    def insert(match):
        trigger = match[1]
        budget[0] -= 1
        s = store.find(trigger, cfg)
        if not s or s["kind"] != "text" or (apps is not None and not permitted(s, apps)):
            raise SnippetError("Choose an enabled text snippet to include.")
        if trigger in chain or len(chain) >= 8 or budget[0] < 0:
            raise SnippetError("Circular or excessive snippet nesting.")
        return resolve(store, s["body"], cfg, (*chain, trigger), budget, apps)

    result = re.sub(r"(?<!\{)\{include:([^\s{}]{2,32})\}", insert, body)
    if len(result) > MAX_BODY:
        raise SnippetError("The combined snippet is too long.")
    return result


def formatted_html(text, logo=""):
    safe = html.escape(text)
    safe = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", safe)
    safe = re.sub(r"\[([^\]\n]+)\]\((https://[^\s<>()]+)\)", r'<a href="\2">\1</a>', safe)
    if logo:
        safe += '<br><img alt="Logo" src="data:image/png;base64,' + logo + '">'
    return "<div>" + safe.replace("\n", "<br>") + "</div>"


def valid_date(value):
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return dt.date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        raise SnippetError("Use a valid date in YYYY-MM-DD format.")


def fields(body: str, now=None) -> list[dict]:
    """The fill-ins a body asks for, in order, each name once: [{"name", "default"} or {"name", "options"}]."""
    out: list[dict] = []
    seen: dict[str, str] = {}
    for p in parse(body):
        if not isinstance(p, tuple) or p[0] not in ("field", "choice", "multiline", "pickdate", "optional"):
            continue
        kind, (name, default) = p
        if name in seen:
            if seen[name] != kind and {kind, seen[name]} - {"choice", "field"}:
                raise SnippetError("Use a different name for each type of fill-in.")
            continue
        if len(seen) >= 12:
            raise SnippetError("Use up to 12 distinct fill-ins per snippet.")
        seen[name] = kind
        if kind == "pickdate" and not default:
            default = (now or dt.datetime.now()).date().isoformat()
        field = {"name": name, "options" if kind == "choice" else "default": default}
        if kind not in ("field", "choice"):
            field["kind"] = kind
        out.append(field)
    return out


def needs_clipboard(snippet: dict) -> bool:
    """Plain snippets read the clipboard for {clipboard}. An AI snippet rewrites the clipboard's text, unless it
    asks fill-ins and never mentions {clipboard}: then it writes from the fill-ins alone."""
    parts = parse(snippet["body"])
    if ("clipboard", None) in parts:
        return True
    return snippet["kind"] == "ai" and not fields(snippet["body"])


def render(body: str, values: dict | None = None, *, clipboard: str = "", now: dt.datetime | None = None) -> dict:
    """Turn a body into {"text", "cursor_back"}: the text to insert and how many characters to step back after it."""
    values = values or {}
    now = now or dt.datetime.now()
    # A name used twice is asked once, so its first default counts everywhere.
    prompts = fields(body, now)
    defaults = {f["name"]: f["default"] for f in prompts if "default" in f}
    out: list[str] = []
    cursor_at = None
    conditions = [True]
    steps: list[dict] = []
    start = 0
    defaults.update({f["name"]: f["options"][0] for f in prompts if "options" in f})
    for p in parse(body):
        if isinstance(p, tuple) and p[0] in ("if", "optional"):
            key, expected = p[1]
            if p[0] == "optional":
                expected = "yes"
            conditions.append(conditions[-1] and values.get(key, defaults.get(key)) == expected)
            continue
        if isinstance(p, tuple) and p[0] == "end":
            conditions.pop()
            continue
        if not conditions[-1]:
            continue
        if isinstance(p, tuple) and p[0] in ("tab", "return", "delay", "script"):
            steps.append({"text": "".join(out[start:]), "action": p[0], "arg": p[1]})
            start = len(out)
            if len(steps) > 12 or sum(x["arg"] for x in steps if x["action"] == "delay") > 5000:
                raise SnippetError("Use at most 12 actions and 5 seconds of delays.")
            continue
        if isinstance(p, str):
            out.append(p)
            continue
        kind, arg = p
        if kind in ("date", "time"):
            offset, fmt = arg
            when = shift(now, offset) if offset else now
            out.append(format_date(when, fmt or ("MMMM D, YYYY" if kind == "date" else "h:mm A")))
        elif kind == "clipboard":
            out.append(clipboard or "")
        elif kind == "cursor":
            cursor_at = sum(len(s) for s in out)
        elif kind == "pickdate":
            out.append(valid_date(values.get(arg[0], defaults[arg[0]])))
        elif kind in ("field", "multiline"):
            value = values.get(arg[0], defaults.get(arg[0], arg[1]))
            out.append(str(value)[:MAX_FIELD_VALUE])
        elif kind == "choice":
            value = values.get(arg[0], arg[1][0])
            out.append(str(value) if str(value) in arg[1] else arg[1][0])
    text = "".join(out)
    back = 0 if cursor_at is None else caret_steps(text[cursor_at:])
    if len(text) > 200000:
        raise SnippetError("The expanded snippet is too large.")
    if steps:
        if cursor_at is not None:
            raise SnippetError("Cursor placement is unavailable with actions.")
        steps.append({"text": "".join(out[start:]), "action": "finish"})
        return {"text": text, "cursor_back": 0, "steps": steps}
    return {"text": text, "cursor_back": back}


def caret_steps(text: str) -> int:
    """How many Left-arrow presses cross `text`: one per character a person sees (accents, emoji parts and the
    \\r of a Windows line break don't take a step of their own)."""
    steps, joined = 0, False
    for ch in text:
        if ch == "\u200d":
            joined = True
            continue
        if joined or unicodedata.combining(ch) or "\ufe00" <= ch <= "\ufe0f" or "\U0001f3fb" <= ch <= "\U0001f3ff":
            joined = False
            continue
        steps += 1
    return steps


def shift(when: dt.datetime, offset: str) -> dt.datetime:
    match = _OFFSET.fullmatch(offset)
    if match is None:
        raise SnippetError(f"Write a date offset like +3d, not {offset}.")
    sign, amount, unit = match.groups()
    n = int(amount) * (-1 if sign == "-" else 1)
    if unit == "h":
        return when + dt.timedelta(hours=n)
    if unit == "b":
        remaining = abs(n)
        while remaining:
            when += dt.timedelta(days=1 if n > 0 else -1)
            if when.weekday() < 5:
                remaining -= 1
        return when
    if unit == "d":
        return when + dt.timedelta(days=n)
    if unit == "w":
        return when + dt.timedelta(weeks=n)
    months = n if unit == "m" else 12 * n
    total = when.year * 12 + when.month - 1 + months
    year, month = divmod(total, 12)
    year = min(max(year, 1), 9999)
    day = min(when.day, calendar.monthrange(year, month + 1)[1])
    return when.replace(year=year, month=month + 1, day=day)


def format_date(when: dt.datetime, fmt: str) -> str:
    """Moment.js-style tokens (YYYY MM DD dddd HH mm A …) so a format reads the same on Mac and Windows.
    Text in [brackets] is kept as written."""
    hour12 = when.hour % 12 or 12

    def token(m):
        t = m.group(0)
        if t.startswith("["):
            return t[1:-1]
        return {
            "YYYY": f"{when.year:04d}", "YY": f"{when.year % 100:02d}",
            "MMMM": calendar.month_name[when.month], "MMM": calendar.month_abbr[when.month],
            "MM": f"{when.month:02d}", "M": str(when.month), "DD": f"{when.day:02d}", "D": str(when.day),
            "dddd": calendar.day_name[when.weekday()], "ddd": calendar.day_abbr[when.weekday()],
            "HH": f"{when.hour:02d}", "H": str(when.hour), "hh": f"{hour12:02d}", "h": str(hour12),
            "mm": f"{when.minute:02d}", "ss": f"{when.second:02d}",
            "A": "AM" if when.hour < 12 else "PM", "a": "am" if when.hour < 12 else "pm",
        }[t]
    return _DATE_PARTS.sub(token, fmt)


# --------------------------------------------------------------------------- matching typed text


def _wordy(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


class TriggerMatcher:
    """Watches typed characters for a trigger. Feed it one character at a time; it returns the trigger the moment
    the text typed so far ends with one. A trigger that starts with a letter or digit only fires at the start of a
    word, so "btw" doesn't fire inside "abtw". Mirrors CapyCore/SnippetMatcher.swift."""

    def __init__(self, triggers=()):
        self.buffer = ""
        self.set_triggers(triggers)

    def set_triggers(self, triggers):
        self.triggers = frozenset(t for t in triggers if isinstance(t, str) and 2 <= len(t) <= MAX_TRIGGER)
        self._last = frozenset(t[-1] for t in self.triggers)
        self.reset()

    def reset(self):
        self.buffer = ""

    def backspace(self):
        self.buffer = self.buffer[:-1]

    def feed(self, ch: str) -> str | None:
        if not ch or not self.triggers:
            return None
        if any(unicodedata.category(c)[0] == "C" for c in ch):  # Return, Tab, Escape…: a new start
            self.reset()
            return None
        self.buffer = (self.buffer + ch)[-MAX_TRIGGER - 1:]
        if ch[-1] not in self._last:
            return None
        for size in range(min(len(self.buffer), MAX_TRIGGER), 1, -1):
            candidate = self.buffer[-size:]
            if candidate in self.triggers:
                before = self.buffer[-size - 1] if len(self.buffer) > size else ""
                if _wordy(candidate[0]) and before and _wordy(before):
                    continue
                self.reset()
                return candidate
        return None


_SKIP = frozenset("a an the my our your to for of and hi hello hey dear i we you".split())


def suggest_trigger(text: str, items: list) -> str:
    """A short trigger worth remembering: "Home address…" gives ;home. "" when every idea clashes with a snippet
    already here. Mirrors suggestTrigger in web/snippets.js."""
    plain = text.strip()
    if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", plain):
        words = ["email"]
    elif re.fullmatch(r"(https?://|www\.)\S+", plain, re.I):
        words = ["link"]
    elif re.fullmatch(r"\+?[\d\s().-]{7,20}", plain):
        words = ["phone"]
    else:
        found = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", plain[:400]).lower())
        words = [w for w in found if w not in _SKIP] or found
    if not words:
        return ""
    short, more = words[0][:6], len(words) > 1
    tries = [short] + (["".join(w[0] for w in words[:4]), short + words[1][0]] if more else [])
    tries += [f"{n}{short}" for n in range(2, 40)]  # the number leads: ;home would fire inside ;home2
    taken = {key for s in items for key in typed_keys(s)} | {s["trigger"] for s in items}
    for trigger in (";" + word for word in tries):
        if trigger in taken or not _TRIGGER.fullmatch(trigger):
            continue
        matcher = TriggerMatcher(taken | {trigger})
        if all(_fires_whole(matcher, key) for key in {trigger} | {k for k in taken if trigger in k}):
            return trigger
    return ""


def _fires_whole(matcher, key: str) -> bool:
    """Typing `key` sets off `key` itself, not a shorter trigger inside it."""
    matcher.reset()
    return next((hit for hit in map(matcher.feed, key) if hit), None) == key


# --------------------------------------------------------------------------- expansion


AI_SYSTEM = ("You rewrite text for the user. Follow the instruction exactly and reply with only the rewritten "
             "text: no preamble, no quotes, no Markdown, no explanation.")


def ai_messages(instruction: str, text: str) -> list[dict]:
    return [{"role": "system", "content": AI_SYSTEM},
            {"role": "user", "content": f"Instruction: {instruction.strip()}\n\nText:\n{text[:MAX_AI_INPUT]}"}]


def clean_ai_reply(reply: str) -> str:
    text = reply.strip()
    if text.startswith("```") and text.endswith("```") and len(text) > 6:
        inner = text[3:-3]
        text = (inner.split("\n", 1)[1] if "\n" in inner else inner).strip()
    if len(text) >= 2 and (text[0], text[-1]) in (('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’")):
        text = text[1:-1].strip()
    return text


def expand(store: Store, trigger: str, values: dict | None = None, *, clipboard=None, ai=None,
           now: dt.datetime | None = None, cfg: dict | None = None, apps=()) -> dict:
    """Render a matched trigger. Returns one of:
        {"status": "fields", "fields": [...], "name"}     ask these, then call again with values
        {"status": "ok", "text", "cursor_back"}           type this
        {"status": "none"} / {"status": "error", "error"}
    `clipboard` is a callable returning the clipboard's text (read only when the snippet uses it); `ai(messages)`
    returns the local model's reply."""
    snippet = store.find(trigger, cfg) if isinstance(trigger, str) else None
    if snippet is None or not permitted(snippet, apps):
        return {"status": "none"}
    snippet = dict(snippet, body=resolve(store, snippet["body"], cfg, (trigger,), apps=apps))
    asks = fields(snippet["body"], now)
    if asks and values is None:
        return {"status": "fields", "fields": asks, "name": snippet["name"], "trigger": trigger}
    values = {k: v for k, v in (values or {}).items() if isinstance(k, str) and isinstance(v, str)}
    clip = ""
    if needs_clipboard(snippet) and clipboard is not None:
        try:
            clip = clipboard() or ""
        except Exception:
            clip = ""
    result = render(snippet["body"], values, clipboard=clip, now=now)
    if snippet["kind"] == "text":
        if snippet.get("formatted"):
            if "steps" in result:
                raise SnippetError("Use plain text for keyboard and script actions.")
            result["html"] = formatted_html(result["text"], snippet.get("logo", ""))
        return {"status": "ok", **result}
    rewrites = needs_clipboard(snippet)
    if rewrites and not clip.strip():
        return {"status": "error", "error": f"Copy some text first, then type {trigger}."}
    inline = ("clipboard", None) in parse(snippet["body"])
    messages = (ai_messages(result["text"], clip) if rewrites and not inline else
                [{"role": "system", "content": AI_SYSTEM}, {"role": "user", "content": result["text"]}])
    if ai is None:
        return {"status": "error", "error": "The local model isn’t available."}
    try:
        reply = ai(messages)
    except Exception:
        return {"status": "error", "error": "The local model couldn’t finish this snippet."}
    text = clean_ai_reply(reply or "")
    if not text:
        return {"status": "error", "error": "The local model gave an empty reply."}
    return {"status": "ok", "text": text, "cursor_back": 0}
