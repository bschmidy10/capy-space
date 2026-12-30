"""Let other AI apps (Claude Desktop, Cursor, any MCP client) search Capy's memory, one approved request at a time.

The pieces:
- capymcp.py is the MCP server the other app starts. It speaks MCP over stdio and forwards each tool call here, to
  /shield/mcp/v1/call on Capy's local service, with a dedicated key (never the hub's own token).
- This module holds that key (only its digest is saved), the requests waiting for an answer, and the access log.
- Each request waits until you press Allow or Deny in Capy Shield. Capy has to be unlocked to answer, and nothing is
  read before you allow it. No answer within APPROVAL_SECONDS counts as Deny.
- Every request is logged with the app's name, the tool, the search text and what you decided. The log is encrypted
  like the rest of your data; the privacy dashboard shows it without the search text.

Read-only by design: the tools search screen history, indexed files and meeting notes. Nothing can be changed,
deleted, recorded or sent by another app through this.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

BASE = "/shield/mcp/v1"
KEY_PREFIX = "capy-mcp-"
MAX_BODY = 16 * 1024
APPROVAL_SECONDS = 50       # MCP clients give up on a tool call after about 60 s
MAX_PENDING = 4             # more than this waiting at once is refused, so a runaway app can't flood the prompt
LOG_LIMIT = 200
SERVER_NAME = "capy-space"

TOOLS = {
    "search_screen_history": "Screen history",
    "search_files": "Files",
    "search_meetings": "Meeting notes",
}
DECISIONS = ("allowed", "denied", "expired", "busy", "locked", "failed")
_CLIENT = re.compile(r"[^\w .,'()+\-]")


def _clean_client(name) -> str:
    """The calling app's self-reported name, shown in the prompt. Plain text only, short."""
    name = _CLIENT.sub("", str(name or "")).strip()[:40]
    return name or "An AI app"


def parse_call(body) -> tuple[str, str, dict]:
    """Validate a forwarded tool call: (client, tool, arguments). Raises ValueError."""
    if not isinstance(body, dict) or set(body) - {"client", "tool", "arguments"}:
        raise ValueError("Expected client, tool and arguments.")
    tool = body.get("tool")
    if tool not in TOOLS:
        raise ValueError("Unknown tool.")
    args = body.get("arguments") or {}
    if not isinstance(args, dict) or set(args) - {"query", "limit", "days", "app"}:
        raise ValueError("Unsupported arguments.")
    query = args.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 300:
        raise ValueError("Give a search of 1 to 300 characters.")
    out: dict = {"query": " ".join(query.split())}
    limit = args.get("limit", 5)
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("limit must be a whole number from 1 to 10.")
    out["limit"] = limit
    if "days" in args and args["days"] is not None:
        if tool != "search_screen_history" or type(args["days"]) is not int or not 1 <= args["days"] <= 3650:
            raise ValueError("days must be a whole number from 1 to 3650, for screen history.")
        out["days"] = args["days"]
    if "app" in args and args["app"] is not None:
        if tool != "search_screen_history" or not isinstance(args["app"], str) or len(args["app"]) > 60:
            raise ValueError("app must be an app name of up to 60 characters, for screen history.")
        if args["app"].strip():
            out["app"] = args["app"].strip()
    return _clean_client(body.get("client")), tool, out


class Request:
    def __init__(self, client, tool, args):
        self.id = secrets.token_hex(6)
        self.client, self.tool, self.args = client, tool, args
        self.ts = time.time()
        self.event = threading.Event()
        self.decision = None   # "allowed" / "denied"
        self.grant = None      # the unlock grant that was live when you pressed Allow

    def public(self):
        return {"id": self.id, "client": self.client, "tool": self.tool, "what": TOOLS[self.tool],
                "query": self.args["query"], "days": self.args.get("days"), "app": self.args.get("app"),
                "ts": self.ts, "expires": self.ts + APPROVAL_SECONDS}


class Broker:
    """The key, the waiting requests and the log. One per Capy service."""

    def __init__(self, data: Path, encrypt=lambda b: b, decrypt=lambda b: b):
        self.data = Path(data)
        self.encrypt, self.decrypt = encrypt, decrypt
        self.lock = threading.Lock()
        self.pending: dict[str, Request] = {}
        self.digest = self._load_digest()
        self._log: list[dict] | None = None  # loaded on first use (needs the data key)

    # ------------------------------------------------------------------ the key
    @property
    def _key_path(self):
        return self.data / "aiaccess.json"

    @property
    def _log_path(self):
        return self.data / "aiaccess-log.bin"

    def _load_digest(self):
        try:
            value = json.loads(self._key_path.read_text("utf-8")).get("digest")
            return bytes.fromhex(value) if isinstance(value, str) and len(value) == 64 else None
        except (OSError, ValueError, AttributeError):
            return None

    def _save_digest(self):
        self.data.mkdir(parents=True, exist_ok=True)
        tmp = self._key_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"digest": self.digest.hex() if self.digest else None}), "utf-8")
        os.replace(tmp, self._key_path)

    def enabled(self) -> bool:
        with self.lock:
            return self.digest is not None

    def new_key(self) -> str:
        """A new key replaces the old one: apps set up with the old key stop working."""
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self.lock:
            self.digest = hashlib.sha256(key.encode()).digest()
            self._save_digest()
        return key

    def turn_off(self):
        with self.lock:
            self.digest = None
            self._save_digest()
            waiting = list(self.pending.values())
        for request in waiting:
            self.decide(request.id, False, None)

    def authorized(self, header: str) -> bool:
        if not header.startswith("Bearer " + KEY_PREFIX) or len(header) > 120:
            return False
        trial = hashlib.sha256(header[7:].encode()).digest()
        with self.lock:
            return self.digest is not None and hmac.compare_digest(self.digest, trial)

    # ------------------------------------------------------------------ requests
    def submit(self, client, tool, args) -> Request | None:
        with self.lock:
            if len(self.pending) >= MAX_PENDING:
                return None
            request = Request(client, tool, args)
            self.pending[request.id] = request
            return request

    def wait(self, request: Request, timeout=None, stop=None) -> str:
        deadline = time.monotonic() + (APPROVAL_SECONDS if timeout is None else timeout)
        while not request.event.wait(min(1.0, max(0.0, deadline - time.monotonic()))):
            if time.monotonic() >= deadline or (stop is not None and stop.is_set()):
                break
        with self.lock:
            self.pending.pop(request.id, None)
            if request.decision is None:
                request.decision = "expired"
        return request.decision

    def decide(self, request_id: str, allow: bool, grant) -> bool:
        with self.lock:
            request = self.pending.get(request_id)
            if request is None or request.decision is not None:
                return False
            request.decision = "allowed" if allow and grant is not None else "denied"
            request.grant = grant if allow else None
        request.event.set()
        return True

    def waiting(self) -> list[dict]:
        with self.lock:
            return [r.public() for r in sorted(self.pending.values(), key=lambda r: r.ts) if r.decision is None]

    # ------------------------------------------------------------------ the log
    def _entries(self) -> list[dict]:
        if self._log is None:
            loaded: list[dict] = []
            try:
                data = json.loads(self.decrypt(self._log_path.read_bytes()))
                if isinstance(data, list):
                    loaded = data
            except Exception:
                pass  # missing, or unreadable (another account's key, damaged): start a new log
            self._log = loaded
        return self._log

    def record(self, client, tool, args, decision, results=0):
        entry = {"ts": round(time.time(), 1), "client": client, "tool": tool, "what": TOOLS.get(tool, tool),
                 "query": (args or {}).get("query", "")[:300], "decision": decision, "results": int(results)}
        with self.lock:
            entries = self._entries()
            entries.append(entry)
            del entries[:-LOG_LIMIT]
            try:
                self.data.mkdir(parents=True, exist_ok=True)
                tmp = self._log_path.with_suffix(".tmp")
                tmp.write_bytes(self.encrypt(json.dumps(entries).encode()))
                os.replace(tmp, self._log_path)
            except Exception:
                pass  # keep the in-memory log; the next write tries again
        return entry

    def log(self, *, with_queries=True) -> list[dict]:
        with self.lock:
            rows = [dict(e) for e in reversed(self._entries())]
        if not with_queries:
            for row in rows:
                row.pop("query", None)
        return rows

    def clear_log(self):
        with self.lock:
            self._log = []
            try:
                self._log_path.unlink()
            except FileNotFoundError:
                pass

    def summary(self) -> dict:
        """For the privacy dashboard (which doesn't need unlocking): who asked, for what, and the answer. No search text."""
        try:
            rows = self.log(with_queries=False)[:50]
        except Exception:
            rows = []
        return {"enabled": self.enabled(), "requests": rows}


BROKER: Broker | None = None


def configure(data, encrypt=lambda b: b, decrypt=lambda b: b) -> Broker:
    global BROKER
    BROKER = Broker(data, encrypt, decrypt)
    return BROKER


# ---------------------------------------------------------------------- redaction of what leaves


_OWN_FIELDS = frozenset({"time", "modified", "page", "app"})  # Capy's own facts, not text it read somewhere


def hide_personal(results: list[dict], query: str, names=(), *, protected=True) -> list[dict]:
    """Swap personal details for labels: the app that asked usually passes results on to a cloud model.

    With Shield off, only card numbers, IBANs, ID numbers, keys, passwords and your Always hide list are covered. A person named in the search stays visible: the app already has that name, and hiding it would hide the answer.
    """
    import redact
    import shieldlabels
    import shieldredaction
    asked = {word.casefold() for word in re.findall(r"[^\W_]{3,}", query)}
    labeler = shieldlabels.Labeler(json.dumps(results, ensure_ascii=False), (
        name for name in names if not asked & {word.casefold() for word in re.findall(r"[^\W_]+", name)}))

    def clean(value, field=None):
        if isinstance(value, str) and field not in _OWN_FIELDS:
            value = unicodedata.normalize("NFC", value)
            if protected:
                return shieldredaction.hide(value, labeler, app_name=False)[0]
            secrets_found = [span for span in redact.find(value) if span[2] != "app name"]
            return labeler.mask(value, secrets_found + shieldlabels.always_hide_spans(value))[0]
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {key: clean(item, key) for key, item in value.items()}
        return value
    return clean(results)


# ---------------------------------------------------------------------- the local HTTP endpoint


def handle(handler, method, ctx):
    """/shield/mcp/v1/* on Capy's local service. ctx: show_prompt(), grant_id(), run(tool, args, grant), protected(),
    known_names(), stop."""
    broker = BROKER

    def fail(code, message):
        if raw is None:
            handler.close_connection = True  # an unread body follows: don't reuse this connection
        return handler._json({"error": message}, code)

    # Read a small body before any answer. Winsock resets a connection closed with request bytes unread, and the
    # app would see that instead of the reason (myrecall's _deny_post does the same for the hub's routes).
    raw = None
    try:
        length = int(handler.headers.get("Content-Length", 0))
    except ValueError:
        length = -1
    if method == "POST" and 0 < length <= MAX_BODY and not handler.headers.get("Transfer-Encoding"):
        try:
            raw = handler.rfile.read(length)
        except OSError:
            return None
    if (broker is None or handler.client_address[0] != "127.0.0.1"
            or handler.headers.get("Host", "").partition(":")[0] not in ("127.0.0.1", "localhost")
            or handler.headers.get("Origin") or handler.headers.get("Cookie")
            or not broker.authorized(handler.headers.get("Authorization", ""))):
        return fail(401, "AI app access is off, or this app's key was replaced. Set it up again in Capy Shield.")
    path = urlsplit(handler.path)
    if path.query:
        return fail(400, "Query parameters are not supported.")
    if method == "GET" and path.path == BASE + "/status":
        return handler._json({"ok": True, "tools": list(TOOLS)})
    if method != "POST" or path.path != BASE + "/call":
        return fail(404, "Unknown endpoint.")
    if raw is None or len(raw) != length:
        return fail(413, "Send a small JSON request.")
    if handler.headers.get_content_type() != "application/json":
        return fail(415, "Use application/json.")
    try:
        client, tool, args = parse_call(json.loads(raw))
    except (ValueError, TypeError, UnicodeError, RecursionError) as e:
        return fail(400, str(e) if isinstance(e, ValueError) and not isinstance(e, json.JSONDecodeError) else "Invalid request.")
    request = broker.submit(client, tool, args)
    if request is None:
        broker.record(client, tool, args, "busy")
        return fail(429, "Other requests are already waiting for the user's answer in Capy. Try again shortly.")
    try:
        ctx["show_prompt"]()
    except Exception:
        pass
    decision = broker.wait(request, stop=ctx.get("stop"))
    if decision != "allowed":
        broker.record(client, tool, args, decision)
        if decision == "expired":
            return fail(403, "The user didn't answer in Capy within %d seconds, so nothing was shared." % APPROVAL_SECONDS)
        return fail(403, "The user declined this request in Capy. Nothing was shared.")
    grant = request.grant
    if grant is None or ctx["grant_id"]() != grant:
        broker.record(client, tool, args, "locked")
        return fail(423, "Capy locked before the search ran. Nothing was shared.")
    try:
        results = ctx["run"](tool, args, grant)
        protected = ctx["protected"]()
        results = hide_personal(results, args["query"], ctx["known_names"]() if protected else (), protected=protected)
    except PermissionError:
        broker.record(client, tool, args, "locked")
        return fail(423, "Capy locked during the search. Nothing was shared.")
    except Exception:
        broker.record(client, tool, args, "failed")
        return fail(500, "Capy couldn't run this search.")
    if ctx["grant_id"]() != grant:
        broker.record(client, tool, args, "locked")
        return fail(423, "Capy locked during the search. Nothing was shared.")
    broker.record(client, tool, args, "allowed", len(results))
    return handler._json({"tool": tool, "results": results})


# ---------------------------------------------------------------------- the Capy Shield panel


def manage(action, body, ctx):
    """capyToolRequest("shield", "ai-…"): runs only while Capy is unlocked (capyutilities checks)."""
    broker = BROKER
    if broker is None:
        raise LookupError("AI app access is unavailable.")
    if action == "ai-status":
        _no_params(body)
        return {"enabled": broker.enabled(), "pending": broker.waiting(), "log": broker.log(),
                "claude_desktop": claude_desktop_status(), "approval_seconds": APPROVAL_SECONDS}
    if action == "ai-decide":
        if set(body) != {"id", "allow"} or not isinstance(body["id"], str) or type(body["allow"]) is not bool:
            raise ValueError("Choose Allow or Deny.")
        grant = ctx["grant_id"]() if body["allow"] else None
        if body["allow"] and grant is None:
            raise PermissionError("Unlock Capy to allow this request.")
        if not broker.decide(body["id"], body["allow"], grant):
            raise LookupError("This request already ended.")
        return {"ok": True, "pending": broker.waiting()}
    if action == "ai-connect":
        _no_params(body)
        key = broker.new_key()
        return {"enabled": True, "config": client_config(key, ctx), "claude_desktop": claude_desktop_status()}
    if action == "ai-connect-claude":
        _no_params(body)
        key = broker.new_key()
        path = install_claude_desktop(key, ctx)
        return {"enabled": True, "path": str(path), "claude_desktop": claude_desktop_status()}
    if action == "ai-off":
        _no_params(body)
        broker.turn_off()
        removed = remove_claude_desktop()
        return {"enabled": False, "removed_from_claude": removed, "claude_desktop": claude_desktop_status()}
    if action == "ai-clear-log":
        _no_params(body)
        broker.clear_log()
        return {"ok": True, "log": []}
    raise LookupError("Unknown AI access action.")


def _no_params(body):
    if body:
        raise ValueError("This action takes no parameters.")


# ---------------------------------------------------------------------- setting up the other app


def bridge_command(ctx) -> tuple[str, list[str]]:
    """How another app starts capymcp.py: this Python (a console one on Windows) and the script's full path."""
    python = Path(ctx.get("python") or sys.executable)
    if python.name.lower() == "pythonw.exe":
        console = python.with_name("python.exe")
        if console.exists():
            python = console
    return str(python), [str(Path(__file__).with_name("capymcp.py"))]


def client_config(key: str, ctx) -> dict:
    command, args = bridge_command(ctx)
    return {"mcpServers": {SERVER_NAME: {"command": command, "args": args,
                                         "env": {"CAPY_MCP_KEY": key, "CAPY_PORT": str(ctx["port"])}}}}


def claude_desktop_config_path() -> Path | None:
    """Claude Desktop's config file, where the app keeps it on this computer. None when Claude isn't installed."""
    if sys.platform == "darwin":
        candidates = [Path.home() / "Library" / "Application Support" / "Claude"]
    elif os.name == "nt":
        candidates = []
        local = os.environ.get("LOCALAPPDATA")
        if local:  # the Microsoft Store version keeps its files in its package folder
            candidates += sorted((Path(local) / "Packages").glob("Claude_*/LocalCache/Roaming/Claude"))
        if os.environ.get("APPDATA"):
            candidates.append(Path(os.environ["APPDATA"]) / "Claude")
    else:
        candidates = [Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Claude"]
    for folder in candidates:
        if folder.is_dir():
            return folder / "claude_desktop_config.json"
    return None


def _read_config(path: Path) -> dict:
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError:
        return {}
    if not text.strip():
        return {}
    data = json.loads(text)  # a broken file raises: never overwrite what we can't read
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise ValueError("Claude Desktop's settings file has an unexpected shape.")
    return data


def _write_config(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".capy-backup"))
    tmp = path.with_name(path.name + ".capy-tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    os.replace(tmp, path)


def install_claude_desktop(key: str, ctx) -> Path:
    path = claude_desktop_config_path()
    if path is None:
        raise LookupError("Claude Desktop isn't installed on this computer. Copy the settings for another app instead.")
    try:
        data = _read_config(path)
    except (ValueError, UnicodeError):
        raise ValueError("Claude Desktop's settings file couldn't be read, so Capy left it unchanged.")
    data.setdefault("mcpServers", {})[SERVER_NAME] = client_config(key, ctx)["mcpServers"][SERVER_NAME]
    _write_config(path, data)
    return path


def remove_claude_desktop() -> bool:
    path = claude_desktop_config_path()
    if path is None:
        return False
    try:
        data = _read_config(path)
    except (ValueError, UnicodeError, OSError):
        return False
    if SERVER_NAME not in data.get("mcpServers", {}):
        return False
    del data["mcpServers"][SERVER_NAME]
    _write_config(path, data)
    return True


def claude_desktop_status() -> dict:
    path = claude_desktop_config_path()
    if path is None:
        return {"installed": False, "connected": False}
    try:
        connected = SERVER_NAME in _read_config(path).get("mcpServers", {})
    except (ValueError, UnicodeError, OSError):
        connected = False
    return {"installed": True, "connected": connected}
