"""Capy Space Web: a tiny local search service for live answers (scores, news, weather, markets, facts, the web).

* Fan-out, in parallel, to sources made for apps: ESPN (scores, schedules), Open-Meteo (weather), Google News RSS
  (headlines), Yahoo Finance / CoinGecko / Frankfurter (markets), Wikipedia (facts) - and Bing's results page for
  everything else. Result pages are fetched here and boiled down to their main text, then only the passages that
  match the question go to the model (Gemma reads ~1,300 tokens/s on the NPU, so less text = a faster first word).
* Everything fetched is kept locally: a memory cache for live data (seconds to minutes) and data\\web.db (SQLite,
  full-text indexed) for pages, team lists and places, so repeats and related questions don't wait on the network.
  Followed teams and news topics are refreshed in the background, so "did the Lakers win?" is answered from disk.
* Privacy: only what's needed leaves the PC - scores fetch league-wide feeds (your team never leaves), weather sends a
  city, markets a ticker, news a topic, web search the question. Never history, files, screen or chat. A question
  that contains anything that looks like a secret (card number, key, password...) is never sent anywhere.

This file holds the local store, fetch and the privacy guard. The sources and routing are in websports, webweather,
webfacts, webpages and webroute, which run as parts of this module: callers and tests still use and patch
websearch.<name> for everything (see moduleparts).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from osenv import profile_root
from urllib.parse import urlparse

import moduleparts
import publicweb
import requests
import shieldpolicy

log = logging.getLogger("web")
ROOT = profile_root()
DB_PATH = ROOT / "data" / "web.db"
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; ARM64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9"}
BOT = {"User-Agent": "MyRecallAssistant/1.0 (personal desktop assistant; low volume)"}
POOL = publicweb.SearchPool(16, thread_name_prefix="web")
class _SearchSession(requests.Session):
    def send(self, request, **kwargs):
        with shieldpolicy.unprotected_operation():
            return super().send(request, **kwargs)


_S = _SearchSession()
_S.mount("https://", requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32))


class PrivacyError(ValueError):
    pass


# --------------------------------------------------------------------------- local store

class Store:
    def __init__(self):
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, t REAL, v TEXT)")
        self.c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(url UNINDEXED, title, body, site UNINDEXED, t UNINDEXED)")
        self.lock = threading.Lock()
        self.mem: dict[str, tuple[float, object]] = {}

    @staticmethod
    def key(*parts) -> str:  # hashed: the cache never stores your questions in plain text
        return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:32]

    def get(self, k: str, ttl: float, disk: bool = False):
        hit = self.mem.get(k)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        if disk:
            with self.lock:
                r = self.c.execute("SELECT t, v FROM kv WHERE k=?", (k,)).fetchone()
            if r and time.time() - r[0] < ttl:
                v = json.loads(r[1])
                self.mem[k] = (r[0], v)
                return v
        return None

    def put(self, k: str, v, disk: bool = False):
        self.mem[k] = (time.time(), v)
        if len(self.mem) > 800:
            for old in sorted(self.mem, key=lambda x: self.mem[x][0])[:200]:
                self.mem.pop(old, None)
        if disk:
            with self.lock:
                self.c.execute("INSERT OR REPLACE INTO kv VALUES(?,?,?)", (k, time.time(), json.dumps(v)))

    def page(self, url: str, max_age: float):
        with self.lock:
            r = self.c.execute("SELECT title, body, t FROM pages WHERE url=?", (url,)).fetchone()
        return {"url": url, "title": r[0], "text": r[1]} if r and time.time() - float(r[2]) < max_age else None

    def add_page(self, url: str, title: str, body: str):
        with self.lock:
            self.c.execute("DELETE FROM pages WHERE url=?", (url,))
            self.c.execute("INSERT INTO pages VALUES(?,?,?,?,?)", (url, title, body, urlparse(url).netloc, time.time()))

    def find_pages(self, q: str, max_age: float, limit: int = 3) -> list[dict]:
        terms = [w for w in _words(q) if w not in STOP and len(w) > 2][:8]
        if not terms:
            return []
        expr = " OR ".join(f'"{w}"' for w in terms)
        try:
            with self.lock:
                rows = self.c.execute("SELECT url, title, body, t FROM pages WHERE pages MATCH ? ORDER BY bm25(pages) LIMIT 12",
                                      (expr,)).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for url, title, body, t in rows:
            if time.time() - float(t) < max_age and sum(w in (title + " " + body[:4000]).lower() for w in terms) >= max(2, len(terms) // 2):
                out.append({"url": url, "title": title, "text": body})
        return out[:limit]

    def clear(self):
        self.mem.clear()
        with self.lock:
            self.c.execute("DELETE FROM kv")
            self.c.execute("DELETE FROM pages")
            self.c.execute("VACUUM")

    def prune(self):
        with self.lock:
            self.c.execute("DELETE FROM pages WHERE CAST(t AS REAL) < ?", (time.time() - 14 * 86400,))
            self.c.execute("DELETE FROM kv WHERE t < ?", (time.time() - 30 * 86400,))


STORE = Store()


def spec() -> dict:
    """The tunable harness (intents, answer modes, prompt rules, cache times, budgets, routes) - improved by SIM (sim.py)."""
    try:
        import sim
        return sim.harness()
    except Exception:
        log.exception("harness spec")
        return {}


def _ttl(key: str, default: float) -> float:
    try:
        return float((spec().get("ttl") or {}).get(key, default))
    except (TypeError, ValueError):
        return default


def _budget(key: str, default: float) -> float:
    try:
        return float((spec().get("budget") or {}).get(key, default))
    except (TypeError, ValueError):
        return default


def fetch(url: str, params: dict | None = None, ttl: float = 0, as_json: bool = True, headers: dict | None = None,
          timeout: float = 4.0, disk: bool = False):
    if publicweb.active():
        return publicweb.fetch(url, params, as_json, timeout)
    shieldpolicy.require_unprotected()
    k = Store.key(url, params)
    if ttl:
        hit = STORE.get(k, ttl, disk)
        if hit is not None:
            return hit
    r = _S.get(url, params=params, headers=headers or BOT, timeout=timeout)
    r.raise_for_status()
    v = r.json() if as_json else r.text
    if ttl:
        STORE.put(k, v, disk)
    return v


def guard(q: str):
    import redact
    if redact.find(q):
        raise PrivacyError("That question contains something that looks private (a card number, key or password), "
                           "so I didn't send it to the web.")


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9'.+-]*", s.lower())


STOP = set("""a an the and or but of to in on at for from by with about as is are was were be been being do does did
what whats what's when where which who whom whose why how can could should would will shall may might must
i me my we our you your he she it its they them their this that these those there here then than so if
please tell show give find get look up search web online google latest news today now current currently right
just any some much many more most also into over under after before again very really""".split())


def _ago(dt: datetime) -> str:
    s = (datetime.now(timezone.utc) - dt).total_seconds()
    if s < 3600:
        return f"{max(1, int(s // 60))} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return f"{int(s // 86400)} d ago"


def _local(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()


def _when(iso: str) -> str:
    d = _local(iso)
    today = datetime.now().astimezone().date()
    day = "Today" if d.date() == today else "Tomorrow" if d.date() == today + timedelta(days=1) else \
        "Yesterday" if d.date() == today - timedelta(days=1) else d.strftime("%a %b %d").replace(" 0", " ")
    return f"{day} {d.strftime('%I:%M %p').lstrip('0')}"


# --------------------------------------------------------------------------- the rest of websearch, one file per source

moduleparts.load(__name__, ("websports", "webweather", "webfacts", "webpages", "webroute"))
