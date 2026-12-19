"""Web pages sent from the Capy browser extension (browser-extension/), so you can ask about the page you're reading.

The extension sends the page's text and address, not a screenshot, and only when you press "Ask about this page"
(the toolbar button or the right-click menu). Here:
- /browser/v1/page takes the page. The extension proves itself with a dedicated key you copy from Settings > Answers
  & memory > Browser extension. Only the key's digest is saved, never the hub's own token. Web pages can't call this:
  a request that carries a web page's Origin or a cookie is refused.
- The page waits in memory only, for LIFETIME seconds, bound to the unlock that received it (like a macOS Services
  selection, macselection.py). Nothing is written to disk. Locking Capy drops every page.
- Capy then opens with the page attached ("nav": "page" in the hub inbox). Questions go through attachments.ask with
  {"kind": "page"}: the trusted local model answers from the page alone, which it treats as untrusted data.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

BASE = "/browser/v1"
KEY_PREFIX = "capy-browser-"
MAX_BODY = 2 * 1024 * 1024     # bytes of JSON from the extension
MAX_TEXT = 400_000             # characters of page text kept (the model reads the passages that fit its budget)
MAX_SELECTION = 16_000
MAX_QUESTION = 1_800
LIFETIME = 600                 # seconds a page waits for questions
MAX_PAGES = 8
PREVIEW = 600
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
_EXTENSION_ORIGIN = re.compile(r"(?:chrome-extension|safari-web-extension|moz-extension)://[\w.\-]{1,128}\Z")
_WORD = re.compile(r"[^\W_]{3,}")
_STOP = frozenset("the and for are was were with that this what which who whom whose when where why how does did "
                  "about from into your you page site article tell say says said can could would should will there "
                  "their them they its it's have has had been being than then also just only some any all".split())


class Pages:
    """The extension's key and the pages waiting for questions. One per Capy service."""

    def __init__(self, data):
        self.data = Path(data)
        self._lock = threading.Lock()
        self._pages: dict[str, tuple] = {}
        self.digest = self._load_digest()

    # ------------------------------------------------------------------ the key
    @property
    def _key_path(self) -> Path:
        return self.data / "browser-extension.json"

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
        with self._lock:
            return self.digest is not None

    def new_key(self) -> str:
        """A new key replaces the old one: browsers set up with the old key stop working."""
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            self.digest = hashlib.sha256(key.encode()).digest()
            self._save_digest()
        return key

    def turn_off(self):
        with self._lock:
            self.digest = None
            self._pages.clear()
            self._save_digest()

    def authorized(self, header: str) -> bool:
        scheme, _, key = (header or "").partition(" ")
        if scheme.lower() != "bearer" or not key.startswith(KEY_PREFIX) or not key.isascii() or len(key) > 100:
            return False
        with self._lock:
            digest = self.digest
        return digest is not None and hmac.compare_digest(hashlib.sha256(key.encode()).digest(), digest)

    # ------------------------------------------------------------------ the pages
    def add(self, page: dict, grant) -> dict:
        if not grant:
            raise PermissionError("Unlock Capy, then send the page again.")
        token = secrets.token_hex(16)
        with self._lock:
            now = time.monotonic()
            self._pages = {key: item for key, item in self._pages.items() if item[1] > now}
            while len(self._pages) >= MAX_PAGES:
                self._pages.pop(next(iter(self._pages)))
            self._pages[token] = (grant, now + LIFETIME, page)
        return receipt(token, page)

    def open(self, token, grant_id):
        grant = grant_id()
        with self._lock:
            item = self._pages.get(token)
            if item and item[1] <= time.monotonic():
                self._pages.pop(token)
                item = None
            if not item or not grant or item[0] != grant:
                return None
            return item[2]

    def discard(self, token=None):
        with self._lock:
            if token is None:
                self._pages.clear()
            else:
                self._pages.pop(token, None)


PAGES: Pages | None = None


def configure(data) -> Pages:
    global PAGES
    PAGES = Pages(data)
    return PAGES


# ---------------------------------------------------------------------- what the extension sends


def _clean_text(value, limit, what) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"The {what} must be text.")
    value = _CONTROL.sub(" ", value.replace("\r\n", "\n").replace("\r", "\n"))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t\u00a0]+", " ", value)).strip()[:limit]


def parse_page(body) -> tuple[dict, str]:
    """Validate the extension's request: (page, question). Raises ValueError with a message for the extension."""
    allowed = {"url", "title", "text", "selection", "question", "lang"}
    if not isinstance(body, dict) or not {"url", "text"} <= set(body) or set(body) - allowed:
        raise ValueError("Send the page's url and text.")
    url = body["url"]
    if not isinstance(url, str) or len(url) > 4096 or _CONTROL.search(url):
        raise ValueError("The page address is invalid.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Capy can read web pages (http and https) only.")
    # The address is shown and given to the model, never opened. Drop a password and the fragment.
    netloc = parts.hostname + (f":{parts.port}" if parts.port else "")
    url = parts._replace(netloc=netloc, fragment="").geturl()
    text = _clean_text(body["text"], MAX_TEXT, "page text")
    selection = _clean_text(body.get("selection"), MAX_SELECTION, "selection")
    if not text and not selection:
        raise ValueError("This page has no readable text.")
    title = " ".join(_clean_text(body.get("title"), 300, "title").split()) or parts.hostname
    question = " ".join(_clean_text(body.get("question"), MAX_QUESTION + 1, "question").split())
    if len(question) > MAX_QUESTION:
        raise ValueError("Shorten the question to 1,800 characters.")
    page = {"url": url, "host": parts.hostname, "title": title, "text": text, "selection": selection}
    return page, question


def receipt(token: str, page: dict) -> dict:
    """What the hub shows: never the full text."""
    start = page["selection"] or page["text"]
    return {"id": token, "label": f"{page['title']} · {page['host']}"[:140], "url": page["url"][:500],
            "preview": start[:PREVIEW - 1] + "…" if len(start) > PREVIEW else start,
            "selection": bool(page["selection"])}


def passages(text: str, question: str, budget: int) -> tuple[str, bool]:
    """The page text that fits the model's budget: the whole page, or its start plus the paragraphs that share the
    most words with the question, in page order. Returns (text, is_excerpt)."""
    if len(text) <= budget:
        return text, False
    words = {w for w in _WORD.findall(question.lower()) if w not in _STOP}
    blocks = [b for b in re.split(r"\n+", text) if b.strip()]
    lead = min(budget // 4, 3000)
    keep: set[int] = set()
    used = 0
    for i, block in enumerate(blocks):  # the start: title, summary, lede
        if used + len(block) > lead:
            break
        keep.add(i)
        used += len(block) + 1
    if words:
        def score(i):
            found = _WORD.findall(blocks[i].lower())
            hits = sum(1 for w in found if w in words)
            return (len(words & set(found)), hits / (len(found) + 5))
        for i in sorted((i for i in range(len(blocks)) if i not in keep), key=score, reverse=True):
            if score(i)[0] == 0:
                break
            if used + len(blocks[i]) + 2 > budget:
                continue
            keep.add(i)
            used += len(blocks[i]) + 2
    for i in range(len(blocks)):  # room left: carry on from the start
        if i not in keep and used + len(blocks[i]) + 2 <= budget:
            keep.add(i)
            used += len(blocks[i]) + 2
    out, last = [], -1
    for i in sorted(keep):
        if last >= 0 and i != last + 1:
            out.append("…")
        out.append(blocks[i])
        last = i
    if not out:  # one block longer than the budget
        return text[:budget], True
    return "\n".join(out)[:budget], True


# ---------------------------------------------------------------------- the local HTTP endpoint


def _extension_origin(handler) -> str | None:
    origin = handler.headers.get("Origin")
    return origin if origin and _EXTENSION_ORIGIN.fullmatch(origin) else None


def _cors(handler) -> dict:
    origin = _extension_origin(handler)
    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"} if origin else {}


def preflight(handler):
    """Safari asks first for a request with a key. Answer extensions only."""
    origin = _extension_origin(handler)
    if not origin or not handler.path.startswith(BASE + "/"):
        return handler._send(403, b"", "text/plain", {"Connection": "close"})
    return handler._send(204, b"", "text/plain", {
        "Access-Control-Allow-Origin": origin, "Vary": "Origin", "Access-Control-Max-Age": "600",
        "Access-Control-Allow-Methods": "GET, POST", "Access-Control-Allow-Headers": "Authorization, Content-Type"})


def handle(handler, method, ctx):
    """/browser/v1/* on Capy's local service. ctx: grant_id(), deliver(receipt, question)."""
    pages = PAGES
    extra = _cors(handler)
    raw = None

    def reply(obj, code=200):
        if raw is None and method == "POST":
            handler.close_connection = True  # an unread body follows: don't reuse this connection
        return handler._send(code, json.dumps(obj).encode(), "application/json", extra)

    try:
        length = int(handler.headers.get("Content-Length", 0))
    except ValueError:
        length = -1
    if method == "POST" and 0 < length <= MAX_BODY and not handler.headers.get("Transfer-Encoding"):
        try:
            raw = handler.rfile.read(length)
        except OSError:
            return None
    origin = handler.headers.get("Origin")
    if (pages is None or handler.client_address[0] != "127.0.0.1"
            or handler.headers.get("Host", "").partition(":")[0] not in ("127.0.0.1", "localhost")
            or (origin is not None and not _extension_origin(handler)) or handler.headers.get("Cookie")):
        return reply({"error": "Only the Capy browser extension can use this."}, 403)
    if not pages.authorized(handler.headers.get("Authorization", "")):
        return reply({"error": "Connect the extension again: copy a new key from Capy's Settings.",
                      "reason": "key"}, 401)
    path = urlsplit(handler.path)
    if path.query:
        return reply({"error": "Query parameters are not supported."}, 400)
    if method == "GET" and path.path == BASE + "/status":
        return reply({"ok": True, "locked": not ctx["grant_id"]()})
    if method != "POST" or path.path != BASE + "/page":
        return reply({"error": "Unknown endpoint."}, 404)
    if raw is None or len(raw) != length:
        return reply({"error": "This page is too large to send."}, 413)
    if handler.headers.get_content_type() != "application/json":
        return reply({"error": "Use application/json."}, 415)
    grant = ctx["grant_id"]()
    if not grant:
        return reply({"error": "Unlock Capy, then send the page again.", "reason": "locked"}, 423)
    try:
        page, question = parse_page(json.loads(raw))
    except ValueError as e:
        message = str(e) if not isinstance(e, json.JSONDecodeError) else "Invalid request."
        return reply({"error": message}, 400)
    except (TypeError, UnicodeError, RecursionError):
        return reply({"error": "Invalid request."}, 400)
    sent = pages.add(page, grant)
    if ctx["grant_id"]() != grant:
        pages.discard(sent["id"])
        return reply({"error": "Unlock Capy, then send the page again.", "reason": "locked"}, 423)
    try:
        ctx["deliver"](sent, question)
    except Exception:
        pages.discard(sent["id"])
        return reply({"error": "Capy couldn't open. Open it, then try again."}, 503)
    return reply({"ok": True, "title": page["title"]})


def manage(action: str, ctx) -> dict:
    """Settings > Browser extension: status, connect (a new key) and off. Runs only while Capy is unlocked."""
    pages = PAGES
    if pages is None:
        raise LookupError("The browser extension is unavailable.")
    port = ctx.get("port", 18200)
    if action == "status":
        return {"enabled": pages.enabled(), "port": port}
    if action == "connect":
        return {"enabled": True, "key": pages.new_key(), "port": port}
    if action == "off":
        pages.turn_off()
        return {"enabled": False, "port": port}
    raise LookupError("Unknown browser extension action.")
