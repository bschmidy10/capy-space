"""The launcher behind the mini bar: type to open apps and files, do math, convert units and currencies, reach the
clipboard, your snippets, the words in your screenshots and every toolbox command, and fall through to Ask Capy for anything else.

Both mini bars ask GET /api/launcher?q=... as you type (app/minibar.py on Windows, MiniBarPanel.swift on the Mac) and
run the chosen item themselves, because opening an app or pasting has to happen in the user's session:

    {"items": [{"id": "app:/Applications/Safari.app", "kind": "app", "title": "Safari", "subtitle": "Application",
                "action": {"type": "open", "path": "/Applications/Safari.app"}}, ...],
     "pending": false}

Action types the clients know: open (path), copy (text), clip (id: paste a clipboard history item), snippet (trigger: put
that snippet in the app you were in), hub (view, or q to
ask in the full window), tool (tool + command: a toolbox command, run through POST /api/toolbox/<tool>/open) and ask
(q: stream the answer in the bar, as before). The last item is always "Ask Capy", so Enter never does nothing.

Typing a keyword first narrows the list: "clip invoice" searches the clipboard, "file budget" or "f budget" searches
files, "snip sig" searches snippets, "shot invoice" searches screenshots, "win" and any other toolbox tool id search that tool's commands, and "?" or "ask" goes straight to Capy.

Tools add their own commands through the Toolbox registry: each tool's file in app/toolbox_tools/ lists
toolbox.Command(id, title, keywords, action) entries, and the launcher shows those of every tool that is switched on.
Choosing one runs toolbox.open_tool(cfg, tool, action) (on the Mac, ToolboxHub.shared.open, so native tools need no
round trip).

Everything here is pure and fast: apps are scanned once in the background and cached, math and units never leave the
computer, and currency rates are fetched at most twice a day (never while Capy Shield is on).
"""
from __future__ import annotations

import ast
import json
import math
import operator
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from pathlib import Path

MAX_QUERY = 200
MAX_ITEMS = 9          # ⌘1-⌘9 / Ctrl+1-Ctrl+9 reach every row
MIN_SCORE = 0.3        # looser matches than this are noise
APP_TTL = 300.0        # rescan apps every five minutes at most
RATE_TTL = 12 * 3600.0
RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


# ---------------------------------------------------------------------------------------------------------- items
def item(kind: str, title: str, action: dict, *, subtitle: str = "", id: str | None = None, score: float = 0.0):
    return {"id": id or f"{kind}:{title}", "kind": kind, "title": title, "subtitle": subtitle, "action": action,
            "score": score}


# -------------------------------------------------------------------------------------------------------- ranking
def match_score(query: str, text: str) -> float:
    """0 for no match, up to 1 for an exact one. Prefix beats word start beats initials beats substring beats a
    loose in-order match, so "vsc" finds Visual Studio Code and "calc" finds Calculator first."""
    q, t = query.casefold().strip(), text.casefold()
    if not q or not t:
        return 0.0
    if t == q:
        return 1.0
    if t.startswith(q):
        return 0.9 + 0.05 * len(q) / len(t)
    words = re.findall(r"[a-z0-9]+|[^\sa-z0-9]+", t)
    if any(w.startswith(q) for w in words[1:]):
        return 0.8
    initials = "".join(w[0] for w in words if w)
    if len(q) >= 2 and initials.startswith(q):
        return 0.75
    if q in t:
        return 0.6
    # Every character in order, the closer together the better.
    pos, first, last = -1, None, 0
    for ch in q:
        if ch.isspace():
            continue
        pos = t.find(ch, pos + 1)
        if pos < 0:
            return 0.0
        first = pos if first is None else first
        last = pos
    span = last - (first or 0) + 1
    return 0.2 + 0.3 * min(1.0, len(q.replace(" ", "")) / span)


class Usage:
    """How often and how recently each item was chosen, so the things you open most float to the top."""

    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, list[float]] = {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
            self.data = {k: [float(v[0]), float(v[1])] for k, v in raw.items()
                         if isinstance(k, str) and isinstance(v, list) and len(v) == 2}
        except Exception:
            self.data = {}

    def boost(self, item_id: str, now: float | None = None) -> float:
        count, last = self.data.get(item_id, (0.0, 0.0))
        if not count:
            return 0.0
        days = max(0.0, ((now or time.time()) - last) / 86400)
        return min(0.25, 0.05 * math.log2(1 + count)) * (0.5 ** (days / 14))

    def record(self, item_id: str, now: float | None = None):
        if not isinstance(item_id, str) or not item_id or len(item_id) > 1024:
            return
        with self.lock:
            count = self.data.get(item_id, (0.0, 0.0))[0]
            self.data[item_id] = [count + 1, now or time.time()]
            if len(self.data) > 2000:  # keep the most recent
                self.data = dict(sorted(self.data.items(), key=lambda kv: kv[1][1])[-1500:])
            if self.path:
                try:
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(self.data), encoding="utf-8")
                    os.replace(tmp, self.path)
                except OSError:
                    pass


# ----------------------------------------------------------------------------------------------------------- math
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_NAMES = {"pi": math.pi, "π": math.pi, "e": math.e, "tau": math.tau}
_FUNCS = {"sqrt": math.sqrt, "abs": abs, "round": round, "floor": math.floor, "ceil": math.ceil, "exp": math.exp,
          "ln": math.log, "log": math.log10, "log2": math.log2, "sin": math.sin, "cos": math.cos, "tan": math.tan,
          "asin": math.asin, "acos": math.acos, "atan": math.atan, "min": min, "max": max}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or abs(left) > 1e100):
            raise ValueError("too big")
        return _BIN[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Name) and node.id in _NAMES:
        return _NAMES[node.id]
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS
            and not node.keywords and 0 < len(node.args) <= 4):
        return _FUNCS[node.func.id](*(_eval(a) for a in node.args))
    raise ValueError("unsupported")


def _number_text(value: float) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("not a number")
    if isinstance(value, int) or float(value).is_integer() and abs(value) < 1e15:
        return f"{int(value):,}"
    if abs(value) >= 1e15 or abs(value) < 1e-6:
        return f"{value:.6g}"
    return f"{round(value, 10):,.10f}".rstrip("0").rstrip(".")


def calculate(query: str) -> str | None:
    """The answer to an arithmetic expression as display text ("1,234.5"), or None if the query isn't math. A bare
    number isn't math: something has to be worked out."""
    q = query.strip().rstrip("=").strip()
    if not q or len(q) > MAX_QUERY or not re.search(r"\d|pi|π", q):
        return None
    q = q.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**").replace("π", "pi")
    q = re.sub(r"(?<=\d),(?=\d{3}\b)", "", q)  # 1,000 -> 1000
    q = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s+", r"(\1/100)*", q, flags=re.I)  # 15% of 80
    q = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", q)
    q = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "*", q)  # 3 x 4
    if not re.fullmatch(r"[\d\s.+\-*/%()a-z0-9_,]+", q, flags=re.I):
        return None
    try:
        tree = ast.parse(q, mode="eval")
    except SyntaxError:
        return None
    if isinstance(tree.body, ast.Constant):
        return None
    try:
        return _number_text(_eval(tree))
    except (ValueError, ZeroDivisionError, OverflowError, TypeError):
        return None


# ---------------------------------------------------------------------------------------------------------- units
# Each unit: dimension and factor to the dimension's base unit (metre, kilogram, litre, second, byte, m/s, m²).
_UNITS: dict[str, tuple[str, float]] = {}


def _units(dim: str, table: dict[float, tuple[str, ...]]):
    for factor, names in table.items():
        for name in names:
            _UNITS[name] = (dim, factor)


_units("length", {1e-3: ("mm", "millimeter", "millimeters", "millimetre", "millimetres"),
                  1e-2: ("cm", "centimeter", "centimeters", "centimetre", "centimetres"),
                  1.0: ("m", "meter", "meters", "metre", "metres"),
                  1e3: ("km", "kilometer", "kilometers", "kilometre", "kilometres"),
                  0.0254: ("in", "inch", "inches", '"'), 0.3048: ("ft", "foot", "feet", "'"),
                  0.9144: ("yd", "yard", "yards"), 1609.344: ("mi", "mile", "miles"),
                  1852.0: ("nmi", "nautical mile", "nautical miles")})
_units("mass", {1e-6: ("mg", "milligram", "milligrams"), 1e-3: ("g", "gram", "grams"),
                1.0: ("kg", "kilogram", "kilograms", "kilo", "kilos"), 1e3: ("t", "tonne", "tonnes"),
                0.028349523125: ("oz", "ounce", "ounces"), 0.45359237: ("lb", "lbs", "pound", "pounds"),
                6.35029318: ("st", "stone", "stones")})
_units("volume", {1e-3: ("ml", "milliliter", "milliliters", "millilitre", "millilitres"),
                  1.0: ("l", "liter", "liters", "litre", "litres"),
                  0.0295735295625: ("fl oz", "floz", "fluid ounce", "fluid ounces"),
                  0.2365882365: ("cup", "cups"), 0.473176473: ("pt", "pint", "pints"),
                  0.946352946: ("qt", "quart", "quarts"), 3.785411784: ("gal", "gallon", "gallons"),
                  0.00492892159375: ("tsp", "teaspoon", "teaspoons"), 0.01478676478125: ("tbsp", "tablespoon", "tablespoons")})
_units("time", {1e-3: ("ms", "millisecond", "milliseconds"), 1.0: ("s", "sec", "secs", "second", "seconds"),
                60.0: ("min", "mins", "minute", "minutes"), 3600.0: ("h", "hr", "hrs", "hour", "hours"),
                86400.0: ("d", "day", "days"), 604800.0: ("wk", "week", "weeks"),
                31557600.0: ("yr", "year", "years")})
_units("data", {1.0: ("b", "byte", "bytes"), 1e3: ("kb", "kilobyte", "kilobytes"), 1e6: ("mb", "megabyte", "megabytes"),
                1e9: ("gb", "gigabyte", "gigabytes"), 1e12: ("tb", "terabyte", "terabytes"),
                1024.0: ("kib",), 1024.0 ** 2: ("mib",), 1024.0 ** 3: ("gib",), 1024.0 ** 4: ("tib",)})
_units("speed", {1.0: ("m/s", "mps"), 1 / 3.6: ("km/h", "kmh", "kph"), 0.44704: ("mph",), 0.514444: ("kn", "knot", "knots")})
_units("area", {1.0: ("m2", "m²", "sq m"), 1e6: ("km2", "km²", "sq km"), 0.09290304: ("ft2", "ft²", "sq ft"),
                4046.8564224: ("acre", "acres"), 1e4: ("ha", "hectare", "hectares")})
_TEMPS = {"c": "c", "°c": "c", "celsius": "c", "f": "f", "°f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k"}
_TEMP_NAMES = {"c": "°C", "f": "°F", "k": "K"}

# Currencies: ISO codes plus the symbols and names people type.
_CURRENCY_WORDS = {"$": "USD", "dollar": "USD", "dollars": "USD", "€": "EUR", "euro": "EUR", "euros": "EUR",
                   "£": "GBP", "pound sterling": "GBP", "quid": "GBP", "¥": "JPY", "yen": "JPY", "₹": "INR",
                   "rupee": "INR", "rupees": "INR", "₩": "KRW", "won": "KRW", "franc": "CHF", "francs": "CHF",
                   "yuan": "CNY", "rmb": "CNY", "peso": "MXN", "pesos": "MXN", "c$": "CAD", "a$": "AUD"}

_CONVERT = re.compile(r"^\s*(?P<pre>[$€£¥₹₩]|[ac]\$)?\s*(?P<n>-?[\d,]*\.?\d+)\s*(?P<src>[^\d=]*?)\s+"
                      r"(?:to|in|into|as|->|→|=)\s+(?P<dst>[^\d]+?)\s*$", re.I)


def _unit(name: str):
    n = name.strip().casefold().rstrip(".")
    n = re.sub(r"\s+", " ", n).replace("square ", "sq ").replace("degrees ", "").replace("degree ", "")
    return _UNITS.get(n) or (_UNITS.get(n[:-1]) if n.endswith("s") else None)


def convert_units(query: str) -> tuple[str, str] | None:
    """("3.11 miles", "5 km = 3.11 miles") for "5 km to miles", or None."""
    m = _CONVERT.match(query)
    if not m or m["pre"]:
        return None
    try:
        amount = float(m["n"].replace(",", ""))
    except ValueError:
        return None
    src, dst = m["src"].strip().casefold(), m["dst"].strip().casefold()
    for word in ("degrees ", "degree "):
        src, dst = src.removeprefix(word), dst.removeprefix(word)
    if src in _TEMPS and dst in _TEMPS:
        a, b = _TEMPS[src], _TEMPS[dst]
        kelvin = {"c": amount + 273.15, "f": (amount - 32) * 5 / 9 + 273.15, "k": amount}[a]
        value = {"c": kelvin - 273.15, "f": (kelvin - 273.15) * 9 / 5 + 32, "k": kelvin}[b]
        value = round(value, 2)
        return f"{_number_text(value)} {_TEMP_NAMES[b]}", f"{_number_text(amount)} {_TEMP_NAMES[a]}"
    a, b = _unit(src), _unit(dst)
    if not a or not b or a[0] != b[0]:
        return None
    value = amount * a[1] / b[1]
    value = round(value, 4) if abs(value) >= 1 else float(f"{value:.4g}")
    return f"{_number_text(value)} {m['dst'].strip()}", f"{_number_text(amount)} {m['src'].strip()}"


def _currency(word: str | None) -> str | None:
    if not word:
        return None
    w = word.strip().casefold()
    if w.upper() in _KNOWN_CODES:
        return w.upper()
    return _CURRENCY_WORDS.get(w) or (_CURRENCY_WORDS.get(w[:-1]) if w.endswith("s") else None)


_KNOWN_CODES = {"EUR", "USD", "JPY", "BGN", "CZK", "DKK", "GBP", "HUF", "PLN", "RON", "SEK", "CHF", "ISK", "NOK", "TRY",
                "AUD", "BRL", "CAD", "CNY", "HKD", "IDR", "ILS", "INR", "KRW", "MXN", "MYR", "NZD", "PHP", "SGD", "THB",
                "ZAR"}


def parse_currency(query: str) -> tuple[float, str, str] | None:
    """(100.0, "USD", "EUR") for "100 usd in eur", "$100 to €" or "100 dollars to euros"."""
    m = _CONVERT.match(query)
    if not m:
        return None
    src = _currency(m["pre"]) if m["pre"] else _currency(m["src"])
    if m["pre"] and m["src"].strip():
        src = _currency(m["src"]) or src
    dst = _currency(m["dst"])
    if not src or not dst or src == dst:
        return None
    try:
        return float(m["n"].replace(",", "")), src, dst
    except ValueError:
        return None


class Rates:
    """Euro reference rates from the European Central Bank, cached on disk for twelve hours. Fetching happens in the
    background; until rates arrive, a currency query says so and the client asks again a moment later."""

    def __init__(self, path: Path | None, allowed=lambda: True, fetch=None):
        self.path, self.allowed = path, allowed
        self.fetch = fetch or self._fetch
        self.lock = threading.Lock()
        self.busy = False
        self.rates: dict[str, float] = {}
        self.at = 0.0
        try:
            saved = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
            self.rates = {k: float(v) for k, v in saved.get("rates", {}).items()}
            self.at = float(saved.get("at", 0))
        except Exception:
            pass

    @staticmethod
    def _fetch() -> dict[str, float]:
        import urllib.request
        with urllib.request.urlopen(RATES_URL, timeout=6) as r:
            xml = r.read(256 * 1024).decode("utf-8", "replace")
        return {code: float(rate) for code, rate in re.findall(r"currency=['\"]([A-Z]{3})['\"]\s+rate=['\"]([\d.]+)['\"]", xml)}

    def _refresh(self):
        try:
            got = self.fetch()
            if got:
                got["EUR"] = 1.0
                with self.lock:
                    self.rates, self.at = got, time.time()
                if self.path:
                    try:
                        self.path.write_text(json.dumps({"rates": got, "at": self.at}), encoding="utf-8")
                    except OSError:
                        pass
        except Exception:
            pass
        finally:
            self.busy = False

    def get(self, wait: bool = False) -> tuple[dict[str, float], bool]:
        """(rates, pending): pending is True while a fetch is under way and nothing usable is cached."""
        stale = time.time() - self.at > RATE_TTL
        if stale and not self.busy:
            try:
                allowed = bool(self.allowed())
            except Exception:
                allowed = False
            if allowed:
                self.busy = True
                worker = threading.Thread(target=self._refresh, daemon=True)
                worker.start()
                if wait:
                    worker.join(8)
        return self.rates, self.busy and not self.rates

    def convert(self, amount: float, src: str, dst: str) -> float | None:
        rates, _ = self.get()
        if src not in rates or dst not in rates:
            return None
        return amount / rates[src] * rates[dst]


def _money(value: float, code: str) -> str:
    places = 0 if code in ("JPY", "KRW", "ISK", "IDR", "HUF") else 2
    return f"{value:,.{places}f} {code}"


# ----------------------------------------------------------------------------------------------------------- apps
def _app_dirs() -> list[tuple[Path, int]]:
    """Folders to look for apps in, with how deep to look."""
    home = Path.home()
    if sys.platform == "darwin":
        return [(Path("/Applications"), 2), (Path("/System/Applications"), 2), (home / "Applications", 2),
                (Path("/System/Library/CoreServices/Applications"), 1)]
    if sys.platform == "win32":
        dirs = []
        for env in ("ProgramData", "APPDATA"):
            base = os.environ.get(env)
            if base:
                dirs.append((Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs", 4))
        return dirs
    return [(Path("/usr/share/applications"), 1), (home / ".local" / "share" / "applications", 1)]


_SKIP_APP = re.compile(r"\b(uninstall|uninstaller|readme|help|license|release notes|website)\b", re.I)


def scan_apps(dirs: list[tuple[Path, int]] | None = None) -> list[dict]:
    """Every installed app as {"name", "path"}: .app bundles on the Mac, Start menu shortcuts on Windows."""
    found: dict[str, dict] = {}
    exts = {".app"} if sys.platform == "darwin" else {".lnk", ".url", ".appref-ms"} if sys.platform == "win32" else {".desktop"}

    def walk(folder: Path, depth: int):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for e in entries:
            p = Path(e.path)
            if p.suffix.lower() in exts:
                name = p.stem
                if not _SKIP_APP.search(name) and name.casefold() not in found:
                    found[name.casefold()] = {"name": name, "path": str(p)}
            elif depth > 1 and e.is_dir(follow_symlinks=False) and not p.name.startswith("."):
                walk(p, depth - 1)

    for folder, depth in dirs if dirs is not None else _app_dirs():
        walk(folder, depth)
    return sorted(found.values(), key=lambda a: a["name"].casefold())


class Apps:
    def __init__(self, scan=scan_apps):
        self.scan = scan
        self.lock = threading.Lock()
        self.apps: list[dict] = []
        self.at = 0.0
        self.busy = False

    def _refresh(self):
        try:
            apps = self.scan()
            with self.lock:
                self.apps, self.at = apps, time.time()
        finally:
            self.busy = False

    def warm(self):
        """Scan in the background (the server calls this at start, so the first keystroke is already fast)."""
        if not self.busy and time.time() - self.at > APP_TTL:
            self.busy = True
            threading.Thread(target=self._refresh, daemon=True).start()

    def get(self) -> list[dict]:
        if not self.at:
            self.busy = True
            self._refresh()  # first use: a few milliseconds of directory listing
        else:
            self.warm()
        return self.apps


# -------------------------------------------------------------------------------------------------------- commands
# The launcher's own commands: always there, they open parts of Capy Space.
BUILTIN = (
    item("command", "Open Capy Space", {"type": "hub", "view": "home"}, subtitle="Capy Space", id="capy:home"),
    item("command", "Clipboard History", {"type": "hub", "view": "clipboard"}, subtitle="Capy Space", id="capy:clipboard"),
    item("command", "Capy Settings", {"type": "hub", "view": "prefs"}, subtitle="Capy Space", id="capy:settings"),
    item("command", "Tools", {"type": "hub", "view": "tools"}, subtitle="Every Capy tool, with its switch and shortcut",
         id="capy:tools"),
    item("command", "Screen History", {"type": "hub", "view": "timeline"}, subtitle="Capy Space", id="capy:timeline"),
    item("command", "Meeting Notes", {"type": "hub", "view": "meetings"}, subtitle="Capy Space", id="capy:meetings"),
)
_BUILTIN_WORDS = {"capy:home": "hub main window", "capy:clipboard": "clipboard paste copied",
                  "capy:settings": "preferences options", "capy:tools": "toolbox hotkeys shortcuts",
                  "capy:timeline": "recall rewind timeline screenshots", "capy:meetings": "meetings transcripts calls"}


def toolbox_commands(cfg: dict) -> list[tuple[str, str, Any]]:
    """(tool id, tool name, toolbox.Command) for every switched-on tool's launcher commands on this platform."""
    try:
        import toolbox
        return [(t.id, t.name, c) for t, c in toolbox.commands(cfg, toolbox.platform_name())]
    except Exception:
        return []


# -------------------------------------------------------------------------------------------------------- search
SCOPES = {"clip": "clipboard", "clipboard": "clipboard", "c": "clipboard", "file": "files", "files": "files",
          "f": "files", "app": "apps", "apps": "apps", "open": "apps", "?": "ask", "ask": "ask", "calc": "calc",
          "=": "calc", "shot": "shots", "shots": "shots", "screenshot": "shots", "screenshots": "shots"}


@dataclass
class Sources:
    """What a search can reach. The server fills these in; tests pass fakes."""
    cfg: dict = field(default_factory=dict)
    apps: Apps | None = None
    rates: Rates | None = None
    usage: Usage | None = None
    clips: Callable[[str, int], list] | None = None  # -> [{"id", "text", "kind", "app"}], None when locked
    files: Callable[[str, int], list] | None = None  # -> [{"name", "path", "kind"}], None when locked
    snippets: Callable[[], list] | None = None       # -> [{"id", "trigger", "name", "body", "typed", "uses"}], or None when locked
    shots: Callable[[str, int], list] | None = None  # -> [{"id", "name", "snippet", "mtime", "path"}], None when locked
    settings: Callable[[str], list] | None = None    # -> [{"id", "title", "uri"}]
    locked: bool = False


# Short words that reach a tool whatever id it registered under ("win save" for window layouts).
TOOL_SCOPES = {"win": ("window", "windows", "snap", "snapping"), "window": ("windows", "snap", "snapping", "win"),
               "snip": ("snippet", "snippets", "expand", "expander", "textexpand", "text-expansion", "expansion")}


def in_scope(word: str, tool_id: str) -> bool:
    return tool_id == word or tool_id in TOOL_SCOPES.get(word, ()) or tool_id.startswith(word)


def snippet_score(query: str, snippet: dict) -> float:
    """How well a snippet fits: its trigger and name rank like any title, the words inside it lower."""
    trigger = snippet["typed"]
    s = max(match_score(query, trigger), match_score(query, trigger.lstrip(";:/\\,.!#")), match_score(query, snippet["name"]))
    if s < 0.6:  # a loose letter-by-letter match is noise next to real text
        words = query.casefold().split()
        s = 0.55 if len(query) >= 3 and all(w in f"{snippet['name']} {snippet['body']}".casefold() for w in words) else 0.0
    return s


def split_scope(query: str, tool_ids=()) -> tuple[str | None, str]:
    q = query.lstrip()
    if q.startswith(("?", "=")):
        return SCOPES[q[0]], q[1:].strip()
    head, _, rest = q.partition(" ")
    key = head.casefold()
    if rest and key in SCOPES:
        return SCOPES[key], rest.strip()
    if rest and key in tool_ids:
        return "tool:" + key, rest.strip()
    return None, q


def search(query: str, src: Sources, limit: int = MAX_ITEMS) -> dict:
    query = (query or "").strip()[:MAX_QUERY]
    tools = toolbox_commands(src.cfg)
    tool_ids = {t for t, _, _ in tools} | set(TOOL_SCOPES)
    scope, q = split_scope(query, tool_ids)
    pending = False
    results: list[dict] = []
    top: list[dict] = []  # math and conversions: they answer the question, so they come first

    def want(name):
        return scope is None or scope == name

    if not query:
        # Empty bar: the things you open most, so Enter right away does the obvious.
        usage = src.usage
        if usage:
            ids = sorted(usage.data, key=lambda k: -usage.boost(k))[:6]
            known = {i["id"]: i for i in BUILTIN}
            for app in (src.apps.apps if src.apps else []):
                known["app:" + app["path"]] = _app_item(app, 0)
            results = [dict(known[i], score=1.0) for i in ids if i in known]
        return {"items": results[:limit], "pending": False}

    if scope == "ask":
        return {"items": [_ask(q)], "pending": False}

    if want("calc") and q:
        answer = calculate(q)
        if answer is not None:
            top.append(item("calc", answer, {"type": "copy", "text": answer.replace(",", "")},
                            subtitle=f"{q.strip()} · Enter to copy", id="calc:" + q, score=2.0))
        conv = convert_units(q)
        if conv:
            text, origin = conv
            top.append(item("calc", text, {"type": "copy", "text": text.split(" ")[0].replace(",", "")},
                            subtitle=f"{origin} · Enter to copy", id="unit:" + q, score=2.0))
        money = parse_currency(q) if not conv else None
        if money and src.rates:
            amount, a, b = money
            value = src.rates.convert(amount, a, b)
            if value is not None:
                text = _money(value, b)
                top.append(item("calc", text, {"type": "copy", "text": f"{value:.2f}"},
                                subtitle=f"{_money(amount, a)} · ECB rate · Enter to copy", id="fx:" + q, score=2.0))
            else:
                _, pending = src.rates.get()
                note = "Getting exchange rates…" if pending else "Exchange rates aren’t available offline or with Capy Shield on"
                top.append(item("calc", note, {"type": "none"}, subtitle=f"{amount:g} {a} → {b}", id="fx:" + q, score=2.0))

    if q and (want("apps")) and src.apps:
        for app in src.apps.get():
            s = match_score(q, app["name"])
            if s:
                results.append(_app_item(app, s))

    if q and scope is None:
        for b in BUILTIN:
            s = max(match_score(q, b["title"]), 0.7 * match_score(q, _BUILTIN_WORDS.get(b["id"], "")))
            if s:
                results.append(dict(b, score=s - 0.05))

    for tool_id, tool_name, c in tools:
        if scope is not None and not (scope.startswith("tool:") and in_scope(scope[5:], tool_id)):
            continue
        if scope is not None and not q:
            s = 0.5
        else:
            s = max([match_score(q, c.title)] + [0.85 * match_score(q, k) for k in c.keywords])
        if s:
            results.append(item("command", c.title, {"type": "tool", "tool": tool_id, "command": c.action or "open"},
                                subtitle=tool_name or tool_id, id="tool:" + c.id, score=s))

    if q and scope is None and src.settings and len(q) >= 3:
        try:
            for s_item in src.settings(q)[:2]:
                results.append(item("settings", s_item["title"], {"type": "open", "url": s_item["uri"]},
                                    subtitle="System Settings", id="settings:" + s_item["id"], score=0.45))
        except Exception:
            pass

    if want("clipboard") and src.clips and (scope == "clipboard" or len(q) >= 3):
        try:
            for clip in src.clips(q, 5 if scope else 3) or []:
                text = re.sub(r"\s+", " ", str(clip.get("text") or "")).strip()
                title = text[:90] or ("Image" if clip.get("kind") == "image" else "Clipboard item")
                results.append(item("clip", title, {"type": "clip", "id": clip["id"]},
                                    subtitle="Clipboard" + (f" · {clip['app']}" if clip.get("app") else ""),
                                    id=f"clip:{clip['id']}", score=0.55 if scope is None else 0.9))
        except Exception:
            pass

    snip_scope = bool(scope and scope.startswith("tool:") and in_scope(scope[5:], "snippets"))
    if q and src.snippets and (snip_scope or (scope is None and len(q) >= 2)):
        try:
            found = [(snippet_score(q, s), s) for s in src.snippets() or []]
            found = sorted((f for f in found if f[0]), key=lambda f: (-f[0], -f[1]["uses"]))
            for s, snip in found[:6 if snip_scope else 3]:
                body = re.sub(r"\s+", " ", snip["body"]).strip()
                named = snip["name"] and snip["name"] != snip["trigger"]
                results.append(item("snippet", (snip["name"] if named else body)[:90],
                                    {"type": "snippet", "trigger": snip["trigger"]},
                                    subtitle=f"Snippet {snip['typed']}" + (f" · {body[:60]}" if named else ""),
                                    id="snippet:" + snip["id"], score=s + (0.2 if snip_scope else 0)))
        except Exception:
            pass

    if q and want("shots") and src.shots and (scope == "shots" or len(q) >= 3):
        try:
            shots = src.shots(q, 6 if scope else 2) or []
            minutes = [int(shot["mtime"] // 60) for shot in shots]
            for shot, minute in zip(shots, minutes):
                words = re.sub(r"\[\[|\]\]", "", re.sub(r"\s+", " ", shot["snippet"] or "")).strip()
                # Shots of the same window have the same words, so the time tells them apart.
                taken = time.localtime(shot["mtime"])
                clock = "%I:%M:%S %p" if minutes.count(minute) > 1 else "%I:%M %p"
                when = (time.strftime("%b %d, %Y", taken) + " at " + time.strftime(clock, taken)).replace(" 0", " ")
                # With Capy Shield on, a screenshot opens only inside Capy, so the row asks Capy for this one by name.
                name = re.sub(r"[\"“”]", " ", os.path.splitext(shot["name"])[0]).strip()[:80]
                action = ({"type": "open", "path": shot["path"]} if shot["path"] else
                          {"type": "hub", "q": f'find the screenshot with "{name}"'})
                results.append(item("shot", words[:90] or shot["name"], action, subtitle=f"Screenshot · {when}",
                                    id=f"shot:{shot['id']}", score=0.9 if scope else 0.52))
        except Exception:
            pass

    if want("files") and src.files and len(q) >= 3:
        try:
            for f in src.files(q, 5 if scope else 4) or []:
                s = match_score(q, f["name"]) or 0.3
                results.append(item("file", f["name"], {"type": "open", "path": f["path"]},
                                    subtitle=_short_path(f["path"]), id="file:" + f["path"],
                                    score=(0.5 + 0.3 * s) if scope is None else 0.5 + 0.5 * s))
        except Exception:
            pass

    results = [r for r in results if r["score"] >= MIN_SCORE]
    if src.usage:
        for r in results:
            r["score"] += src.usage.boost(r["id"])
    results.sort(key=lambda r: -r["score"])
    seen, ranked = set(), []
    for r in top + results:
        if r["id"] not in seen:
            seen.add(r["id"])
            ranked.append(r)
    ranked = ranked[:limit - 1]
    if scope not in ("clipboard", "files", "apps", "shots") or not ranked:
        ranked.append(_ask(q))
    return {"items": ranked, "pending": pending}


def _app_item(app: dict, s: float) -> dict:
    return item("app", app["name"], {"type": "open", "path": app["path"]}, subtitle="Application",
                id="app:" + app["path"], score=s)


def _ask(q: str) -> dict:
    return item("ask", f"Ask Capy “{q}”" if q else "Ask Capy", {"type": "ask", "q": q},
                subtitle="Answer here · Enter", id="ask", score=0)


def _short_path(path: str) -> str:
    home = str(Path.home())
    parent = str(Path(path).parent)
    return "~" + parent[len(home):] if parent.startswith(home) else parent


# ----------------------------------------------------------------------------------------------------- the server
def mac_files(query: str, limit: int) -> list[dict]:
    """Spotlight's file-name search in your home folder: files with a word starting with each word you typed.

    kMDItemFSName with word prefixes answers from Spotlight's index in about 0.1 s. A display name with a leading
    wildcard took 0.7 to 2.7 s on a full home folder, past the timeout below, so common words found no files at all."""
    words = [w.replace("\\", "\\\\").replace('"', '\\"') for w in query.replace("*", " ").split()]
    if not words:
        return []
    predicate = " && ".join(f'kMDItemFSName == "{w}*"cdw' for w in words)
    try:
        out = subprocess.run(["mdfind", "-onlyin", str(Path.home()), predicate],
                             capture_output=True, text=True, timeout=0.8).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    files, home = [], Path.home()
    for line in out.splitlines():
        p = Path(line)
        hidden = p.is_relative_to(home) and any(part.startswith(".") or part == "Library"
                                                  for part in p.relative_to(home).parts[:-1])
        if hidden:
            continue
        files.append({"name": p.name, "path": line, "kind": "file"})
        if len(files) == limit:
            break
    return files


def settings_matches(query: str) -> list[dict]:
    """System settings pages whose name or description matches, without the model (settings_agent.search uses it)."""
    try:
        import settings_agent
    except Exception:
        return []
    pages = None
    if sys.platform == "darwin":
        try:
            import settings_mac
            pages = settings_mac.PAGES
        except Exception:
            return []
    scored = []
    for sid, title, uri, desc, _ in settings_agent.CATALOG:
        if pages is not None:
            if sid not in pages:
                continue
            uri, title = pages[sid][0], pages[sid][1] or title
        s = max(match_score(query, title), 0.7 * max((match_score(query, d.strip()) for d in desc.split(",")), default=0))
        if s >= 0.6:
            scored.append((s, {"id": sid, "title": title, "uri": uri}))
    scored.sort(key=lambda x: -x[0])
    return [x[1] for x in scored]


class Launcher:
    """One per server: caches apps, rates and usage between keystrokes."""

    def __init__(self, data: Path, shield_on=lambda: False):
        data.mkdir(parents=True, exist_ok=True)
        self.data = data
        self.apps = Apps()
        self.usage = Usage(data / "launcher_usage.json")
        self.shield_on = shield_on
        self.rates = Rates(data / "launcher_rates.json", allowed=self._online)
        self.cfg: dict = {}
        self.apps.warm()

    def _online(self) -> bool:
        return self.cfg.get("web_auto", True) is not False and not self.shield_on()

    def search(self, query: str, cfg: dict, unlocked: bool, clips=None, files=None, snippets=None, shots=None) -> dict:
        self.cfg = cfg
        return search(query, Sources(cfg=cfg, apps=self.apps, rates=self.rates, usage=self.usage,
                                     clips=clips if unlocked else None, files=files if unlocked else None,
                                     snippets=snippets if unlocked else None, shots=shots if unlocked else None,
                                     settings=settings_matches, locked=not unlocked))


def shield_enabled() -> bool:
    try:
        import shieldpolicy
        return bool(shieldpolicy.enabled())
    except Exception:
        return True  # if Shield can't say, stay offline


_instance: Launcher | None = None
_instance_lock = threading.Lock()


def instance(data: Path) -> Launcher:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Launcher(data, shield_on=shield_enabled)
        return _instance
