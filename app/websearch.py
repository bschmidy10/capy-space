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
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import hashlib
import html as htmllib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
import shieldpolicy

log = logging.getLogger("web")
ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
DB_PATH = ROOT / "data" / "web.db"
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; ARM64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9"}
BOT = {"User-Agent": "MyRecallAssistant/1.0 (personal desktop assistant; low volume)"}
POOL = cf.ThreadPoolExecutor(16, thread_name_prefix="web")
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


# --------------------------------------------------------------------------- sports (ESPN's public JSON feeds)

ESPN = "https://site.api.espn.com/apis/site/v2/sports"
LEAGUES = {
    "nfl": ("football", "nfl", "NFL"), "nba": ("basketball", "nba", "NBA"), "wnba": ("basketball", "wnba", "WNBA"),
    "mlb": ("baseball", "mlb", "MLB"), "nhl": ("hockey", "nhl", "NHL"),
    "ncaaf": ("football", "college-football", "College football"), "ncaab": ("basketball", "mens-college-basketball", "College basketball"),
    "mls": ("soccer", "usa.1", "MLS"), "epl": ("soccer", "eng.1", "Premier League"), "laliga": ("soccer", "esp.1", "La Liga"),
    "ucl": ("soccer", "uefa.champions", "Champions League"), "bundesliga": ("soccer", "ger.1", "Bundesliga"),
    "seriea": ("soccer", "ita.1", "Serie A"), "ligue1": ("soccer", "fra.1", "Ligue 1"),
}
LEAGUE_WORDS = [
    (r"\b(college football|ncaaf|cfb)\b", "ncaaf"), (r"\b(college basketball|march madness|ncaab|ncaa tournament)\b", "ncaab"),
    (r"\bwnba\b", "wnba"), (r"\bnba\b", "nba"), (r"\b(nfl|super bowl)\b", "nfl"), (r"\b(mlb|world series)\b", "mlb"),
    (r"\b(nhl|stanley cup)\b", "nhl"), (r"\bmls\b", "mls"), (r"\b(premier league|epl)\b", "epl"), (r"\bla ?liga\b", "laliga"),
    (r"\b(champions league|ucl)\b", "ucl"), (r"\bbundesliga\b", "bundesliga"), (r"\bserie a\b", "seriea"), (r"\bligue 1\b", "ligue1"),
    (r"\bfootball\b", "nfl"), (r"\bbasketball\b", "nba"), (r"\bbaseball\b", "mlb"), (r"\bhockey\b", "nhl"), (r"\bsoccer\b", "epl"),
]
TEAM_LEAGUES = ("nfl", "nba", "mlb", "nhl", "wnba", "mls", "epl", "laliga")
SPORTY = re.compile(r"\b(win|wins|won|winning|lose|loses|lost|losing|beat|beats|score|scores|scored|game|games|play|plays|playing|"
                    r"played|match|matches|vs\.?|versus|against|tonight|standings|record|schedule|season|playoffs?|final score|"
                    r"halftime|quarter|inning|period|kick-?off|tip-?off|lineup|injur\w*|traded?|draft|next game|last game|do last night|doing|"
                    r"led|leaders?|top scorer|points|yards|passing|rushing|receiving|rebounds|assists|goals|touchdowns|stats)\b")
SCORES_WORDS = re.compile(r"\b(scores?|games?|results?|schedule|fixtures|matchups?|slate|tonight|today|yesterday|tomorrow|this week|playing)\b")
_teams_lock = threading.Lock()


def team_index() -> dict[str, list[dict]]:
    """alias -> [{league, id, name}] for the big leagues; ESPN team lists, refreshed weekly (kept in web.db)."""
    k = Store.key("team-index-v2")
    idx = STORE.get(k, 7 * 86400, disk=True)
    if idx:
        return idx
    with _teams_lock:
        idx = STORE.get(k, 7 * 86400, disk=True)
        if idx:
            return idx

        def one(lg):
            sport, league, _ = LEAGUES[lg]
            try:
                j = fetch(f"{ESPN}/{sport}/{league}/teams", timeout=6)
                return lg, [t["team"] for t in j["sports"][0]["leagues"][0]["teams"]]
            except Exception as e:
                log.warning("teams %s: %s", lg, e)
                return lg, []
        idx = {}
        for lg, teams in POOL.map(one, TEAM_LEAGUES):
            for t in teams:
                entry = {"league": lg, "id": t["id"], "name": t.get("displayName"), "short": t.get("shortDisplayName"),
                         "abbr": t.get("abbreviation"), "city": t.get("location")}
                names = {t.get("displayName"), t.get("shortDisplayName"), t.get("name"),
                         f"{t.get('location', '')} {t.get('name', '')}".strip()}
                if t.get("location"):
                    names.add(t["location"])
                for n in names:
                    if n and len(n) > 2:
                        idx.setdefault(n.lower(), []).append(entry)
        for alias, full in {"man utd": "manchester united", "man united": "manchester united", "man city": "manchester city",
                            "niners": "san francisco 49ers", "sixers": "philadelphia 76ers", "habs": "montreal canadiens",
                            "cavs": "cleveland cavaliers", "mavs": "dallas mavericks", "wolves": "minnesota timberwolves",
                            "barca": "barcelona", "spurs fc": "tottenham hotspur"}.items():
            if full in idx:
                idx[alias] = idx[full]
        if idx:
            STORE.put(k, idx, disk=True)
        return idx


def kind_words(kind: str) -> list[str]:
    """Extra words SIM learned for a kind of question (harness spec: kind_words)."""
    return list((spec().get("kind_words") or {}).get(kind, [])) + (spec().get("sports_context", []) if kind == "sports" else [])


_PH = re.compile(r"\{([a-z_]+(?:\.[a-z_]+)?)\}")


def render(tpl: str, facts: dict) -> str:
    """SIM-written answer templates: {fact} placeholders; [optional parts] vanish when a fact inside is missing;
    the whole template yields '' when a required fact is missing (then the next template or the model answers)."""
    def seg(text):
        miss = []

        def rep(m):
            v = facts.get(m.group(1))
            if v is None or v == "":
                miss.append(m.group(1))
                return ""
            return str(v)
        out = _PH.sub(rep, text)
        return None if miss else out
    body = re.sub(r"\[([^\[\]]*)\]", lambda m: seg(m.group(1)) or "", tpl)
    out = seg(body)
    out = re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s{2,}", " ", out or "")).strip()
    return out[:1].upper() + out[1:] if out else ""


def templated(kind: str, intent: str, facts: dict) -> str:
    for tpl in ((spec().get("answer_templates") or {}).get(kind) or {}).get(intent, []):
        out = render(tpl, facts)
        if out:
            return out
    return ""


WEATHER_INTENTS = [
    {"name": "advice", "mode": "llm", "pattern": r"\b(should|need|wear|umbrella|jacket|coat|good (day|time)|can i|ok to|safe|walk|run|bike|golf|beach|plan)\b"},
    {"name": "tomorrow", "mode": "template", "pattern": r"\btomorrow\b"},
    {"name": "weekend", "mode": "template", "pattern": r"\b(weekend|saturday|sunday)\b"},
    {"name": "week", "mode": "template", "pattern": r"\b(week|next few days|forecast)\b"},
]


def weather_intent(q: str) -> dict:
    s = q.lower()
    for it in spec().get("weather_intents") or WEATHER_INTENTS:
        if _safe_search(it.get("pattern", "(?!)"), s):
            return it
    return {"name": "now", "mode": "template"}


def _safe_search(p: str, s: str) -> bool:
    try:
        return bool(re.search(p, s))
    except re.error:
        return False


def find_teams(q: str) -> list[list[dict]]:
    """Teams named in the question (each a list of candidates, e.g. 'Giants' = NFL and MLB), longest names first."""
    s = " " + re.sub(r"[^a-z0-9& ]+", " ", q.lower()) + " "
    idx = team_index()
    found, used = [], []
    for alias in sorted(idx, key=len, reverse=True):
        i = s.find(f" {alias} ")
        if i < 0 or any(a <= i < b for a, b in used):
            continue
        multi = " " in alias
        sporty = SPORTY.search(s) or re.search(r"\bhow (did|are|is|were)\b.*\b(do|doing|play|look)\b", s) or \
            any(_safe_search(p, s) for p in kind_words("sports"))  # words SIM learned mean "sports"
        if not multi and not sporty and not any(re.search(p, s) for p, _ in LEAGUE_WORDS):
            continue  # "heat", "magic", "thunder" ... only count as teams in a sports question
        if not sporty and all(alias == str(t.get("city") or "").lower() for t in idx[alias]):
            continue
        used.append((i, i + len(alias) + 1))
        found.append(idx[alias])
    return found


def _game(ev: dict, league: str) -> dict:
    comp = ev["competitions"][0]
    st = (comp.get("status") or ev.get("status") or {}).get("type", {})
    sides = {}
    for x in comp.get("competitors", []):
        sc = x.get("score")
        sc = sc.get("displayValue") if isinstance(sc, dict) else sc
        t = x.get("team", {})
        rec = x.get("records") or x.get("record") or []
        rec = next((r.get("summary") for r in rec if isinstance(r, dict) and
                    (r.get("type") == "total" or str(r.get("name")).lower() in ("overall", "total"))), None) if isinstance(rec, list) else None
        logo = t.get("logo") or ((t.get("logos") or [{}])[0].get("href"))
        sides[x.get("homeAway", "home")] = {"id": t.get("id"), "name": t.get("shortDisplayName") or t.get("displayName"),
                                            "full": t.get("displayName"), "abbr": t.get("abbreviation"), "logo": logo,
                                            "score": sc, "record": rec, "winner": x.get("winner")}
    tv = []
    for b in comp.get("broadcasts", []) or []:
        tv += b.get("names") or ([b["media"]["shortName"]] if isinstance(b.get("media"), dict) and b["media"].get("shortName") else [])
    return {"id": ev.get("id"), "league": league, "label": LEAGUES[league][2], "date": ev.get("date"),
            "state": st.get("state", "pre"), "detail": st.get("shortDetail") or st.get("detail") or "",
            "completed": bool(st.get("completed")), "home": sides.get("home"), "away": sides.get("away"),
            "tv": ", ".join(list(dict.fromkeys(tv))[:2])}  # national channel first; skip the long list of local networks


def game_line(g: dict) -> str:
    a, h = g["away"] or {}, g["home"] or {}
    if g["state"] == "post":
        win = a if a.get("winner") else h if h.get("winner") else None
        res = f" - {win['full']} won" if win else ""
        day = _when(g["date"]).rsplit(" ", 2)[0]
        return f"Final ({day}): {a.get('full')} {a.get('score')}, {h.get('full')} {h.get('score')}{res}"
    if g["state"] == "in":
        return f"LIVE now ({g['detail']}): {a.get('full')} {a.get('score')}, {h.get('full')} {h.get('score')}"
    return f"Upcoming {_when(g['date'])}: {a.get('full')} at {h.get('full')}" + (f" (TV: {g['tv']})" if g["tv"] else "")


def scoreboard(league: str, day: datetime | None = None) -> list[dict]:
    sport, lg, _ = LEAGUES[league]
    params = {"dates": day.strftime("%Y%m%d")} if day else None
    j = fetch(f"{ESPN}/{sport}/{lg}/scoreboard", params, ttl=_ttl("scoreboard", 20), timeout=4)
    return [_game(e, league) for e in j.get("events", [])]


def dated_score_evidence(query, teams, date):
    """Fetch a dated scoreboard only for a uniquely resolved pair of teams."""
    shieldpolicy.require_unprotected()
    guard(query)
    day = datetime.strptime(date, "%Y-%m-%d")
    index = team_index()
    left, right = (index.get(name.casefold(), []) for name in teams)
    pairs = {(a["league"], str(a["id"]), str(b["id"])) for a in left for b in right
             if a["league"] == b["league"] and a["id"] != b["id"]}
    if len(pairs) != 1:
        return {"cards": []}
    league, first, second = pairs.pop()
    games = []
    for game in scoreboard(league, day):
        sides = [game.get("away") or {}, game.get("home") or {}]
        if {str(side.get("id")) for side in sides} != {first, second}:
            continue
        # The verifier checks both the user's aliases and the scoreboard identities.
        enriched = dict(game)
        for key, side in zip(("away", "home"), sides):
            enriched[key] = dict(side, requested_alias=teams[0] if str(side["id"]) == first else teams[1])
        games.append(enriched)
    return {"cards": [{"games": games}]}


def team_games(team: dict) -> dict:
    """{'live'|'last'|'next': game} for one team: its season schedule plus today's live scoreboard."""
    sport, lg, _ = LEAGUES[team["league"]]
    url = f"{ESPN}/{sport}/{lg}/teams/{team['id']}/schedule"
    ttl = _ttl("schedule", 300)
    futs = [POOL.submit(fetch, url, None, ttl, True, None, 4), POOL.submit(scoreboard, team["league"])]
    if sport == "soccer":
        futs.append(POOL.submit(fetch, url, {"fixture": "true"}, ttl, True, None, 4))
    events = []
    for f in futs[:1] + futs[2:]:
        try:
            events += [_game(e, team["league"]) for e in f.result().get("events", [])]
        except Exception as e:
            log.info("schedule: %s", e)
    try:
        today = [g for g in futs[1].result() if team["id"] in ((g["home"] or {}).get("id"), (g["away"] or {}).get("id"))]
    except Exception:
        today = []
    by_id = {g["id"]: g for g in events}
    for g in today:
        old = by_id.get(g["id"])
        if old and old.get("completed") and g.get("completed"):
            # A newer fetch time alone does not resolve two incompatible final reports.
            for side in ("home", "away"):
                a, b = old.get(side) or {}, g.get(side) or {}
                if any(a.get(k) is not None and b.get(k) is not None and a[k] != b[k]
                       for k in ("id", "score", "winner", "record")):
                    g = dict(g, conflict=True)
                    break
        by_id[g["id"]] = g
    games = sorted(by_id.values(), key=lambda g: g["date"] or "")
    out = {}
    live = [g for g in games if g["state"] == "in"]
    done = [g for g in games if g["state"] == "post"]
    nxt = [g for g in games if g["state"] == "pre" and _local(g["date"]) > datetime.now().astimezone() - timedelta(hours=4)]
    if live:
        out["live"] = live[0]
    if done:
        out["last"] = done[-1]
    if nxt:
        out["next"] = nxt[0]
    home = [g for g in nxt if (g["home"] or {}).get("id") == team["id"]]
    if home and home[0]["id"] != out.get("next", {}).get("id"):
        out["next_home"] = home[0]  # data for "when's the next home game" (how to answer it is the harness's call)
    return out


def _closest(cands: list[dict], league_hint: str | None) -> dict:
    if league_hint:
        for c in cands:
            if c["league"] == league_hint:
                return c
    if len(cands) == 1:
        return cands[0]
    best, gap = cands[0], 1e18  # "Giants": the team whose season is on right now

    def score(c):
        g = team_games(c)
        times = [abs((_local(x["date"]) - datetime.now().astimezone()).total_seconds()) for x in g.values() if x.get("date")]
        return min(times) if times else 1e17
    for c, s in zip(cands, POOL.map(score, cands)):
        if s < gap:
            best, gap = c, s
    return best


def _day_phrase(iso: str) -> str:
    d = _local(iso)
    days = (datetime.now().astimezone().date() - d.date()).days
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"on {d:%A}" if 0 < days < 7 else f"on {d:%b} {d.day}"


def _sides(g: dict, tid: str):
    home, away = g["home"] or {}, g["away"] or {}
    return (home, away) if home.get("id") == tid else (away, home)


SOCCER = ("epl", "laliga", "mls", "ucl", "bundesliga", "seriea", "ligue1")
STAT_WORDS = re.compile(r"\b(points?|pts|rebounds?|assists?|yards?|touchdowns?|tds?|goals?|saves?|hits?|home runs?|strikeouts?|"
                        r"stats|statline|stat line|box ?score|scored|score)\b")


def sports_intent(q: str) -> dict:
    """Which detail the question is about. The ordered list lives in the harness spec, so SIM can refine it."""
    s = q.lower()
    for it in spec().get("sports_intents", []):
        try:
            if re.search(it["pattern"], s):
                return it
        except re.error:
            continue
    return {"name": "summary", "mode": "template"}


def team_info(team: dict) -> dict:
    """Season record and standing ('12-6', '2nd in Pacific Division')."""
    sport, lg, _ = LEAGUES[team["league"]]
    try:
        j = fetch(f"{ESPN}/{sport}/{lg}/teams/{team['id']}", ttl=_ttl("team", 600), timeout=4)["team"]
    except Exception:
        return {}
    items = (j.get("record") or {}).get("items") or []
    if str(j.get("id")) != str(team["id"]):
        return {}
    rec = next((i.get("summary") for i in items if i.get("type") == "total"), None)
    return {"record": rec, "standing": j.get("standingSummary") or ""}


def game_box(league: str, game: dict) -> dict:
    """Leaders and every player's line for one game (ESPN game summary)."""
    sport, lg, _ = LEAGUES[league]
    ttl = _ttl("summary_live", 30) if game["state"] == "in" else _ttl("summary_final", 3600)
    try:
        j = fetch(f"{ESPN}/{sport}/{lg}/summary", {"event": game["id"]}, ttl=ttl, timeout=5)
    except Exception:
        return {}
    leaders = {}
    for t in j.get("leaders") or []:
        tid = str((t.get("team") or {}).get("id"))
        leaders[tid] = [(c.get("displayName") or c.get("name"), (c.get("leaders") or [{}])[0].get("athlete", {}).get("displayName"),
                         (c.get("leaders") or [{}])[0].get("displayValue")) for c in t.get("leaders", [])[:4] if c.get("leaders")]
    players = {}
    for t in (j.get("boxscore") or {}).get("players", []):
        tid = str((t.get("team") or {}).get("id"))
        for grp in t.get("statistics", []):
            labels = grp.get("labels") or grp.get("names") or []
            for a in grp.get("athletes", []):
                nm = (a.get("athlete") or {}).get("displayName")
                if not nm or not a.get("stats"):
                    continue
                p = players.setdefault(nm, {"team": tid, "lines": []})
                p["lines"].append((grp.get("name") or grp.get("text") or "", list(zip(labels, a["stats"]))))
    return {"leaders": leaders, "players": players}


def _player_in(q: str, players: dict) -> str | None:
    s = " " + re.sub(r"[^a-z0-9 ]+", " ", q.lower()) + " "
    for nm in sorted(players, key=len, reverse=True):
        parts = re.sub(r"[^a-z0-9 ]+", " ", nm.lower()).split()
        if f" {' '.join(parts)} " in s or (len(parts[-1]) >= 4 and f" {parts[-1]} " in s):
            return nm
    return None


def player_search(q: str) -> dict | None:
    """'how many points did lebron score' -> LeBron James and his current team (ESPN's player search)."""
    s = re.sub(r"[^a-z0-9 ]+", " ", q.lower())
    drop = STOP | {"many", "points", "point", "rebounds", "assists", "yards", "touchdowns", "goals", "score", "scored", "stats",
                   "game", "games", "night", "last", "tonight", "yesterday", "have", "has", "had", "put", "up", "against", "vs",
                   "season", "average", "averaging", "throw", "threw", "run", "ran", "catch", "caught", "box", "line", "statline"}
    name = " ".join(w for w in s.split() if w not in drop and not w.isdigit())
    if len(name) < 3:
        return None
    try:
        j = fetch("https://site.web.api.espn.com/apis/common/v3/search", {"query": name, "limit": 3, "type": "player"},
                  ttl=86400, timeout=4, disk=True)
    except Exception:
        return None
    for it in j.get("items") or []:
        team = ((it.get("teamRelationships") or [{}])[0]).get("displayName")
        if team and it.get("league") in LEAGUES:
            return {"name": it.get("displayName"), "team": team, "league": it["league"]}
    return None


def _vs(t: dict, them: dict) -> str:
    the = "" if t["league"] in SOCCER else "the "
    return f"{the}{them.get('name')}"


def _nm(t: dict) -> str:
    return ("" if t["league"] in SOCCER else "the ") + (t.get("short") or t["name"])


def _when_phrase(iso: str) -> str:
    when = _when(iso).replace("Today", "today at").replace("Tomorrow", "tomorrow at")
    if not when.startswith(("today", "tomorrow")):
        when = when.rsplit(" ", 2)[0] + " at " + " ".join(when.rsplit(" ", 2)[1:])
    return when


def _result_line(t: dict, x: dict, asks_win: bool) -> str:
    us, them = _sides(x, t["id"])
    a, b = us.get("score"), them.get("score")
    tie = us.get("winner") is None and them.get("winner") is None and a == b
    verb = "tied" if tie else "beat" if us.get("winner") else "lost to"
    lead = ("" if tie else "Yes, " if us.get("winner") else "No, ") if asks_win else ""
    return f"{lead}{_nm(t)} {verb} {_vs(t, them)} {a}–{b} {_day_phrase(x['date'])}."


def _live_line(t: dict, x: dict) -> str:
    us, them = _sides(x, t["id"])
    a, b = us.get("score") or "0", them.get("score") or "0"
    fa, fb = float(a or 0), float(b or 0)
    state = "leading" if fa > fb else "trailing" if fa < fb else "tied with"
    return f"{_nm(t)} are {state} {_vs(t, them)} {a}–{b} right now ({x['detail']})."


def _next_line(t: dict, x: dict, lead: str = "Next: ") -> str:
    us, them = _sides(x, t["id"])
    where = "vs" if (x["home"] or {}).get("id") == t["id"] else "at"
    return f"{lead}{_nm(t)} {'host' if where == 'vs' else 'play at'} {_vs(t, them)} {_when_phrase(x['date'])}" + (
        f" on {x['tv']}" if x.get("tv") else "") + "."


def _player_line(name: str, p: dict, game_desc: str) -> str:
    parts = []
    for grp, stats in p["lines"][:3]:
        keep = [(k, v) for k, v in stats if k not in ("+/-", "PF", "OREB", "DREB", "TO", "AVG", "QBR", "RTG", "LONG")][:7]
        parts.append((f"{grp}: " if grp and len(p["lines"]) > 1 else "") + ", ".join(f"{v} {k}" for k, v in keep))
    return f"{name}: " + "; ".join(parts) + f" {game_desc}."


def sports_answer(q: str, intent: dict, results: list, focus: dict | None, info: dict, box: dict, player: str | None) -> str:
    """A ready-made sentence that answers exactly the detail asked; '' when only the model can answer it."""
    text = _sports_answer(q, intent, results, focus, info, box, player)
    return text[:1].upper() + text[1:] if text else ""


def _sports_answer(q: str, intent: dict, results: list, focus: dict | None, info: dict, box: dict, player: str | None) -> str:
    name = intent.get("name")
    if intent.get("mode") == "llm" or not spec().get("instant", {}).get("sports", True):
        return ""
    t, g = results[0]
    # yes/no only for "did they win?", not "who won?"
    asks_win = bool(re.search(r"^\s*(did|do|have|has|are|were|was|is)\b.*\b(win|won|beat|lose|lost)\b", q.lower()))
    game = focus or g.get("live") or g.get("last")
    desc = ""
    if game:
        us, them = _sides(game, t["id"])
        desc = (f"in the {us.get('score')}–{them.get('score')} {'win over' if us.get('winner') else 'loss to'} {_vs(t, them)} "
                f"{_day_phrase(game['date'])}" if game["state"] == "post" else f"in the game vs {_vs(t, them)} ({game['detail']})")
    if player and box.get("players", {}).get(player):
        return _player_line(player, box["players"][player], desc)
    if name == "player":  # asked about a player who isn't in that box score
        return ""
    if focus and len(results) > 1:  # "who won the Lakers Spurs game"
        if focus["state"] == "pre":
            them = _sides(focus, t["id"])[1]
            return (f"That game hasn't been played yet: {_nm(t)} and {_vs(t, them)} meet {_when_phrase(focus['date'])}"
                    + (f" on {focus['tv']}" if focus.get("tv") else "") + ".")
        if focus["state"] == "in":
            return _live_line(t, focus)
        return _result_line(t, focus, asks_win)
    if name == "record":
        if not info.get("record"):
            return ""
        return f"{_nm(t)[0:1].upper()}{_nm(t)[1:]} are {info['record']}" + (f" ({info['standing']})" if info.get("standing") else "") + "."
    if name == "tv":
        x = g.get("live") or g.get("next")
        if not x:
            return ""
        us, them = _sides(x, t["id"])
        when = "right now" if x["state"] == "in" else _when_phrase(x["date"])
        return (f"{_nm(t)} vs {_vs(t, them)} ({when}) is on {x['tv']}." if x.get("tv") else
                f"ESPN doesn't list a TV channel for {_nm(t)} vs {_vs(t, them)} ({when}); it's probably on a local or team network.")
    if name == "leaders":
        if not game or not box.get("leaders", {}).get(str(t["id"])):
            return ""
        ls = box["leaders"][str(t["id"])]
        asked = [x for x in ls if any(w in q.lower() for w in re.findall(r"[a-z]{4,}", (x[0] or "").lower()) if w not in ("yards", "leader"))]
        pick = asked or ls[:3]  # "who led them in rushing" -> just rushing
        return f"For {_nm(t)} {desc}: " + "; ".join(f"{who} led in {cat.lower()} ({val})" for cat, who, val in pick) + "."
    if name == "live":
        if "live" in g:
            return _live_line(t, g["live"])
        if "next" in g and _local(g["next"]["date"]).date() == datetime.now().astimezone().date():
            nx = _next_line(t, g["next"], "")
            return f"{_nm(t)[0:1].upper()}{_nm(t)[1:]} haven't started yet. {nx[:1].upper()}{nx[1:]}"
        return (f"{_nm(t)[0:1].upper()}{_nm(t)[1:]} aren't playing right now. " + (_result_line(t, g["last"], False) if "last" in g else "")).strip()
    if name == "next":
        return _next_line(t, g["next"], "") if "next" in g else ""
    if name in ("score", "result"):
        if "live" in g:
            return _live_line(t, g["live"])
        today = datetime.now().astimezone().date()
        about_now = name == "score" and not re.search(r"\b(last|yesterday|last night|previous|final|won|win|beat|lost|lose)\b", q.lower())
        if about_now and "next" in g and _local(g["next"]["date"]).date() == today:  # "what's the score" before tonight's game
            nx = _next_line(t, g["next"], "")
            return f"{_nm(t)[0:1].upper()}{_nm(t)[1:]} haven't started yet. {nx[:1].upper()}{nx[1:]}"
        if about_now and "last" in g and _local(g["last"]["date"]).date() != today:  # no game today: say so, then the last one
            return (f"No {t.get('short') or t['name']} game today. Last game: " + _result_line(t, g["last"], False)
                    + (" " + _next_line(t, g["next"]) if "next" in g else ""))
        return _result_line(t, g["last"], asks_win) if "last" in g else ""
    # no particular detail: what happened last, and what's next
    out = []
    if "live" in g:
        out.append(_live_line(t, g["live"]))
    elif "last" in g:
        out.append(_result_line(t, g["last"], asks_win))
    if "next" in g and "live" not in g:
        out.append(_next_line(t, g["next"]))
    text = " ".join(out)
    return text[:1].upper() + text[1:] if text else ""


def game_facts(prefix: str, t: dict, x: dict) -> dict:
    us, them = _sides(x, t["id"])
    home = (x["home"] or {}).get("id") == t["id"]
    f = {f"{prefix}.opponent": _vs(t, them), f"{prefix}.opponent_name": them.get("name"), f"{prefix}.where": "vs" if home else "at",
         f"{prefix}.home_away": "home" if home else "away", f"{prefix}.tv": x.get("tv") or None, f"{prefix}.detail": x.get("detail"),
         f"{prefix}.status": {"pre": "upcoming", "in": "live", "post": "final"}.get(x["state"], x["state"]),
         f"{prefix}.when": _day_phrase(x["date"]) if x["state"] == "post" else _when_phrase(x["date"])}
    if x["state"] != "pre":
        a, b = us.get("score"), them.get("score")
        f.update({f"{prefix}.us": a, f"{prefix}.them": b})
        try:
            fa, fb = float(a or 0), float(b or 0)
        except ValueError:
            fa = fb = 0
        if x["state"] == "post":
            tie = us.get("winner") is None and them.get("winner") is None and a == b
            f.update({f"{prefix}.result": "tied" if tie else "beat" if us.get("winner") else "lost to",
                      f"{prefix}.won": "" if tie else "Yes" if us.get("winner") else "No"})
        else:
            f[f"{prefix}.state"] = "leading" if fa > fb else "trailing" if fa < fb else "tied with"
    return f


def sports_facts(t: dict, g: dict, focus: dict | None, info: dict, box: dict, player: str | None) -> dict:
    """Everything a template (or a 👎-test) may refer to, flattened: team, record, last.*, live.*, next.*, next_home.*, ..."""
    f = {"team": t["name"], "team_short": t.get("short") or t["name"], "the_team": _nm(t), "league": LEAGUES[t["league"]][2],
         "record": info.get("record"), "standing": info.get("standing") or None}
    for k in ("last", "live", "next", "next_home"):
        if k in g:
            f.update(game_facts(k, t, g[k]))
    if focus:
        f.update(game_facts("focus", t, focus))
    ls = box.get("leaders", {}).get(str(t["id"])) if box else None
    if ls:
        f["leaders.summary"] = "; ".join(f"{who} led in {cat.lower()} ({val})" for cat, who, val in ls[:3])
    if player and box.get("players", {}).get(player):
        f["player.name"], f["player.line"] = player, _player_line(player, box["players"][player], "").rstrip(" .")
    return f


def verified_score(game, team):
    if not game or not team or game.get("conflict") or game.get("league") != team["league"] or not game.get("id") or not game.get("date"):
        return False
    try:
        started = _local(game["date"])
        home, away = game["home"], game["away"]
        scores = [int(side["score"]) for side in (home, away)]
        if not home["id"] or not away["id"] or home["id"] == away["id"] or min(scores) < 0:
            return False
        if team["id"] not in (home["id"], away["id"]) or started > datetime.now().astimezone():
            return False
        if game["state"] == "in":
            return True
        return (game["state"] == "post" and game.get("completed") and
                all(bool(side.get("winner")) == (a > b) for side, a, b in
                    ((home, *scores), (away, *reversed(scores)))))
    except (TypeError, ValueError, KeyError, OverflowError):
        return False


def sports(q: str) -> dict | None:
    s = q.lower()
    hint = next((lg for p, lg in LEAGUE_WORDS if re.search(p, s)), None)
    teams = find_teams(q)
    player_hit = None
    if not teams and STAT_WORDS.search(s):  # "how many points did LeBron score" - find the player's team
        player_hit = player_search(q)
        if player_hit:
            teams = find_teams(f"{player_hit['team']} game")
            hint = hint or player_hit["league"]
    if teams:
        intent = sports_intent(q)
        picked = []
        for candidates in teams[:2]:
            choices = {(t["league"], t["id"]): t for t in candidates if not hint or t["league"] == hint}
            if len(choices) != 1:
                names = ", ".join(t["name"] for t in list(choices.values())[:5])
                return {"need": "Which team did you mean" + (f" ({names})?" if names else "?"),
                        "reason": "ambiguous_identity"}
            picked.append(next(iter(choices.values())))
        if _RECORD.search(q) and _PAST.search(q):
            return {"need": "Which final game and date should I check for the record?", "reason": "absent_evidence"}
        if len(picked) == 1 and intent.get("name") == "record" and _RECORD.search(q):
            current = _record_answer(GroundedRequest("their current record?", detail="record", time="current", prior={"team": picked[0]}))
            return dict(current, text=current["answer"], facts={"team": picked[0]["name"], "record": current.get("record")})
        results = list(zip(picked, POOL.map(team_games, picked)))
        t, g = results[0]
        focus = None
        if len(picked) == 2:  # a matchup: the game between these two teams
            other = str(picked[1]["id"])
            for k in ("live", "last", "next"):
                x = g.get(k)
                if x and other in (str((x["home"] or {}).get("id")), str((x["away"] or {}).get("id"))):
                    focus = x if not focus or k == "live" or (k == "next" and re.search(r"\b(next|tonight|today|when|upcoming)\b", s)) else focus
            if focus is None:
                try:  # look through the season schedule for the most recent / next meeting
                    sport, lg, _ = LEAGUES[t["league"]]
                    ev = fetch(f"{ESPN}/{sport}/{lg}/teams/{t['id']}/schedule", None, _ttl("schedule", 300), True, None, 4)
                    meet = [_game(e, t["league"]) for e in ev.get("events", [])]
                    meet = [x for x in meet if other in (str((x["home"] or {}).get("id")), str((x["away"] or {}).get("id")))]
                    past = [x for x in meet if x["state"] == "post"]
                    fut = [x for x in meet if x["state"] != "post"]
                    focus = (fut[0] if fut and re.search(r"\b(next|tonight|today|when|upcoming|will)\b", s) else past[-1] if past else fut[0] if fut else None)
                except Exception:
                    focus = None
        if len(picked) == 2 and not focus:
            return {"need": "I couldn't verify a game between those teams.", "reason": "absent_evidence"}
        info = team_info(t)  # record + standing: cached 10 min, and every template / 👎-test may need them
        game = focus or g.get("live") or g.get("last")
        if game and game.get("conflict"):
            return {"need": "The final game reports disagree. I can't confirm the result.", "reason": "conflicting_evidence"}
        if intent.get("name") in ("result", "score") and game:
            day = re.search(r"\b(yesterday|last night|today|tonight|\d{4}-\d{2}-\d{2})\b", s)
            if day:
                today = datetime.now().astimezone().date()
                target = (today - timedelta(days=1)).isoformat() if day[1] in ("yesterday", "last night") else (
                    today.isoformat() if day[1] in ("today", "tonight") else day[1])
                if not game.get("date") or _local(game["date"]).date().isoformat() != target:
                    return {"need": "I couldn't verify a game on that date.", "reason": "absent_evidence"}
        if intent.get("name") in ("result", "score") and not verified_score(game, t):
            return {"need": "I couldn't verify that team's score for the game.", "reason": "failed_verifier"}
        need_box = game and game["state"] != "pre" and (intent.get("name") in ("leaders", "player", "score") or player_hit or STAT_WORDS.search(s))
        box = game_box(t["league"], game) if need_box else {}
        player = _player_in(q, box.get("players", {})) if box else None
        if player_hit and not player and box:
            player = player_hit["name"] if player_hit["name"] in box.get("players", {}) else None
        lines = []
        for tt, gg in results:
            show = [gg[k] for k in ("live", "last", "next") if k in gg]
            lines.append(f"{tt['name']} ({LEAGUES[tt['league']][2]}):\n" + "\n".join("- " + game_line(x) for x in show) +
                         (f"\n- Next HOME game: {game_line(gg['next_home'])}" if "next_home" in gg else
                          "\n- The next game listed is also their next home game." if "next" in gg and (gg["next"]["home"] or {}).get("id") == tt["id"] else ""))
        if info.get("record"):
            lines.append(f"{t['name']} season record: {info['record']}" + (f", {info['standing']}" if info.get("standing") else ""))
        if focus:
            lines.append(f"The game between {picked[0]['name']} and {picked[1]['name']} that the question is about: {game_line(focus)}")
        if box.get("leaders"):
            for tid, ls in box["leaders"].items():
                who = next((tt["name"] for tt, _ in results if str(tt["id"]) == tid), None) or next(
                    ((x.get("full")) for x in (game["home"], game["away"]) if x and str(x.get("id")) == tid), tid)
                lines.append(f"Leaders for {who} in that game: " + "; ".join(f"{cat}: {nm} ({val})" for cat, nm, val in ls))
        if player:
            lines.append("Player line: " + _player_line(player, box["players"][player], ""))
        elif player_hit:
            lines.append(f"{player_hit['name']} plays for {player_hit['team']}" + ("" if box else "; no box score for their latest game was found."))
        lines.append(f"The question asks about: {intent.get('name')}.")
        facts = sports_facts(t, g, focus, info, box, player)
        cards = []
        for tt, gg in results:
            cards += [gg[k] for k in ("live", "last", "next") if k in gg][:2]
        if focus:
            cards.insert(0, focus)
        uniq = list({x["id"]: x for x in cards}.values())
        if not uniq:
            return None
        live = [x for x in uniq if x["state"] == "in" or (x["state"] == "pre" and _local(x["date"]) < datetime.now().astimezone() + timedelta(minutes=45))]
        return {"cards": [{"type": "scores", "title": " · ".join(tt["name"] for tt in picked), "games": uniq,
                           "live": {"league": uniq[0]["league"], "ids": [x["id"] for x in live]} if live else None}],
                "text": "Live sports data (ESPN, fetched just now):\n" + "\n".join(lines),
                "answer": "" if intent.get("mode") == "llm" or not spec().get("instant", {}).get("sports", True) else
                (templated("sports", intent.get("name"), facts) or sports_answer(q, intent, results, focus, info, box, player)),
                "team": t if len(picked) == 1 else None,
                "event": game if intent.get("name") in ("score", "result", "live") else None,
                "intent": intent.get("name"), "facts": facts}
    if hint and SCORES_WORDS.search(s):
        now = datetime.now()
        day = now - timedelta(days=1) if "yesterday" in s or "last night" in s else now + timedelta(days=1) if "tomorrow" in s else None
        games = scoreboard(hint, day)
        if not games:
            return {"cards": [], "text": f"ESPN shows no {LEAGUES[hint][2]} games {'on that day' if day else 'today'}."}
        live = [g for g in games if g["state"] == "in"]
        return {"cards": [{"type": "scores", "title": f"{LEAGUES[hint][2]} · {(day or now):%a %b %d}".replace(" 0", " "),
                           "games": games[:16], "live": {"league": hint, "ids": [g["id"] for g in live]} if live else None}],
                "text": f"{LEAGUES[hint][2]} games (ESPN, just now):\n" + "\n".join("- " + game_line(g) for g in games[:16])}
    return None


def live_games(league: str, ids: list[str]) -> list[dict]:
    if league not in LEAGUES:
        return []
    return [g for g in scoreboard(league) if g["id"] in set(map(str, ids))]


# --------------------------------------------------------------------------- weather (Open-Meteo, no key)

WMO = {0: ("Clear", "☀️"), 1: ("Mostly clear", "🌤️"), 2: ("Partly cloudy", "⛅"), 3: ("Cloudy", "☁️"), 45: ("Fog", "🌫️"),
       48: ("Freezing fog", "🌫️"), 51: ("Light drizzle", "🌦️"), 53: ("Drizzle", "🌦️"), 55: ("Heavy drizzle", "🌧️"),
       56: ("Freezing drizzle", "🌧️"), 57: ("Freezing drizzle", "🌧️"), 61: ("Light rain", "🌦️"), 63: ("Rain", "🌧️"),
       65: ("Heavy rain", "🌧️"), 66: ("Freezing rain", "🌧️"), 67: ("Freezing rain", "🌧️"), 71: ("Light snow", "🌨️"),
       73: ("Snow", "🌨️"), 75: ("Heavy snow", "❄️"), 77: ("Snow grains", "🌨️"), 80: ("Showers", "🌦️"), 81: ("Showers", "🌧️"),
       82: ("Heavy showers", "⛈️"), 85: ("Snow showers", "🌨️"), 86: ("Heavy snow showers", "❄️"), 95: ("Thunderstorms", "⛈️"),
       96: ("Thunderstorms with hail", "⛈️"), 99: ("Thunderstorms with hail", "⛈️")}
WEATHER_RE = re.compile(r"\b(weather|forecast|temperature|temp|rain(ing|y)?|snow(ing|y)?|sunny|cloudy|windy|humid(ity)?|"
                        r"umbrella|jacket|coat|degrees|storm(s|y)?|hot|cold|freezing|heat ?wave|uv index)\b|"
                        r"\b(the )?(high|low)s? (today|tomorrow|tonight|this week|on \w+day)\b|\b(today|tomorrow)'?s? (high|low)\b")


_US_REGIONS = dict(zip(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming".split("|"),
    strict=True))


def geocode(name: str) -> dict | None:
    # Older region-qualified cache entries could silently point to a different state.
    k = Store.key("geo.region" if "," in name else "geo", name.lower().strip())
    hit = STORE.get(k, 90 * 86400, disk=True)
    if hit:
        return hit
    parts = [p.strip() for p in name.split(",")]
    j = fetch("https://geocoding-api.open-meteo.com/v1/search", {"name": parts[0], "count": 5, "language": "en"}, timeout=4)
    res = j.get("results") or []
    if len(parts) > 1:  # "Portland, Maine" / "Paris, TX"
        wants = {p.casefold() for p in parts[1:] if p}
        def matches_region(r):
            labels = {str(r.get(k, "")).casefold() for k in ("admin1", "country", "country_code")}
            if r.get("country_code") == "US":
                labels.update(code.lower() for code, state in _US_REGIONS.items() if state.casefold() == str(r.get("admin1")).casefold())
                labels.add("usa")
            return wants <= labels
        res = [r for r in res if matches_region(r)]
    if not res:
        return None
    r = res[0]
    place = {"name": r["name"], "region": r.get("admin1") or "", "country": r.get("country_code") or "", "lat": r["latitude"],
             "lon": r["longitude"]}
    STORE.put(k, place, disk=True)
    return place


_MONTH_DAY = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(\d{4}))?\b", re.I)


def weather_place(q: str) -> str | None:
    q = WEATHER_PERIOD_RE.sub(" ", _MONTH_DAY.sub(" ", q)).strip()
    qualified = re.search(r"\b(?:in|at|for|near|around)\s+([\w.' -]+?,\s*[\w.' -]+(?:,\s*[\w.' -]+)?)"
                          r"(?=[?!]|$)", q, re.I)
    if qualified:
        place = re.split(r"\s+(?:on|over|instead|please|and)\b", qualified[1], maxsplit=1, flags=re.I)[0]
        return place.strip(" .,")
    m = re.search(r"\b(?:in|for|at|near|around)\s+([A-Z][\w.'-]*(?:[ ,]+[A-Z][\w.'-]*){0,3})", q)
    if m:
        return m.group(1).strip(" ,")
    m = re.search(r"\b(?:in|for|at)\s+([a-z][a-z .'-]{2,30}?)(?:\s+(?:today|tonight|tomorrow|this|next|right|now|on|over)\b|[?!.,]|$)", q.lower())
    if m and m.group(1).split()[0] not in ("the", "a", "my", "an"):
        return m.group(1).strip().title()
    return None


def weather(q: str, home: str = "", units: str = "us") -> dict | None:
    # This provider supplies a current observation and forecasts, not historical observations.
    if historical_weather_route(q) == "weather":
        return {"need": "The weather feed doesn't provide historical observations for that question.",
                "reason": "absent_evidence"}
    name = weather_place(q) or home
    if not name:
        return {"cards": [], "text": "", "need": "Which city? (Tip: set your home city in Preferences → Web answers.)"}
    place = geocode(name)
    if not place:
        return {"cards": [], "text": "", "need": f"I couldn't find a place called {name}."}
    f = units != "metric"
    j = fetch("https://api.open-meteo.com/v1/forecast",
              {"latitude": place["lat"], "longitude": place["lon"], "timezone": "auto", "forecast_days": 6,
               "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m,is_day,precipitation",
               "hourly": "temperature_2m,precipitation_probability,weather_code",
               "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,uv_index_max",
               "temperature_unit": "fahrenheit" if f else "celsius", "wind_speed_unit": "mph" if f else "kmh", "forecast_hours": 12},
              ttl=600, timeout=4)
    cur, d, hr = j.get("current") or {}, j.get("daily") or {}, j.get("hourly", {})
    try:
        observed = datetime.fromisoformat(cur["time"])
        offset = j.get("utc_offset_seconds")
        if observed.tzinfo is None and offset is not None:
            observed = observed.replace(tzinfo=timezone(timedelta(seconds=int(offset))))
        if observed.tzinfo is None:
            return {"need": "The weather source didn't identify the observation time zone.", "reason": "absent_evidence"}
        age = (datetime.now(timezone.utc) - observed).total_seconds()
        stale = not -1800 <= age <= 7200
        if stale or not d.get("time") or d["time"][0] != observed.date().isoformat():
            return {"need": "The weather observation is out of date. I can't confirm the current forecast.", "reason": "stale_evidence"}
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"need": "No current weather observation is available.", "reason": "absent_evidence"}
    ql = q.lower()
    if re.search(r"\b(?:record(?:[- ]breaking)? (?:high|low|temperature|rainfall|snowfall)|(?:hottest|coldest|wettest) (?:ever|on record))\b", ql):
        return {"need": "The forecast feed doesn't provide historical weather records.", "reason": "absent_evidence"}
    # Resolve the requested day against the provider's local observation date.
    day0 = observed.date()
    weekday_names = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    weekday = re.search(r"\b(" + "|".join(weekday_names) + r")\b", ql)
    iso = re.search(r"\b\d{4}-\d{2}-\d{2}\b", ql)
    unavailable = {"need": "I don't have weather observations or a forecast for the requested date.",
                   "reason": "absent_evidence"}
    if re.search(r"\b(yesterday|last (?:night|week|month|year)|(?:last|previous) (?:mon|tues|wednes|thurs|fri|satur|sun)day|next (?:week|month|year))\b", ql):
        return unavailable
    named = _MONTH_DAY.search(ql)
    if iso or named:
        try:
            if iso:
                target = datetime.strptime(iso[0], "%Y-%m-%d").date()
            else:
                months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
                target = day0.replace(year=int(named[3] or day0.year), month=months.index(named[1][:3]) + 1,
                                      day=int(named[2]))
        except ValueError:
            return unavailable
    elif weekday:
        ahead = (weekday_names.index(weekday[0]) - day0.weekday()) % 7
        if ahead == 0 and "next " + weekday[0] in ql:
            ahead = 7
        target = day0 + timedelta(days=ahead)
    else:
        target = day0 + timedelta(days=2 if "day after tomorrow" in ql else int("tomorrow" in ql))
    if target.isoformat() not in d["time"]:
        return unavailable
    ask_i = d["time"].index(target.isoformat())
    deg, wind = ("°F", "mph") if f else ("°C", "km/h")
    cond, icon = WMO.get(cur["weather_code"], ("", "🌡️"))
    days = [{"day": datetime.fromisoformat(t).strftime("%a"), "hi": round(hi), "lo": round(lo), "rain": p,
             "icon": WMO.get(c, ("", "🌡️"))[1], "cond": WMO.get(c, ("", ""))[0]}
            for t, hi, lo, p, c in zip(d["time"], d["temperature_2m_max"], d["temperature_2m_min"],
                                       d["precipitation_probability_max"], d["weather_code"])]
    hours = [{"h": datetime.fromisoformat(t).strftime("%I %p").lstrip("0"), "t": round(v), "rain": p, "icon": WMO.get(c, ("", ""))[1]}
             for t, v, p, c in list(zip(hr.get("time", []), hr.get("temperature_2m", []), hr.get("precipitation_probability", []),
                                        hr.get("weather_code", [])))[:12:2]]
    where = ", ".join(x for x in (place["name"], place["region"] if place["country"] == "US" else place["country"]) if x)
    card = {"type": "weather", "place": where, "temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
            "cond": cond, "icon": icon, "wind": round(cur["wind_speed_10m"]), "humidity": cur["relative_humidity_2m"], "deg": deg,
            "windu": wind, "days": days, "hours": hours, "uv": d.get("uv_index_max", [None])[0]}
    facts = {"place": place["name"], "temp": card["temp"], "feels": card["feels"], "cond": cond.lower(), "deg": deg,
             "wind": card["wind"], "wind_unit": wind, "humidity": card["humidity"]}
    for nm, d0 in (("today", days[0] if days else None), ("tomorrow", days[1] if len(days) > 1 else None),
                   ("sat", next((x for x in days if x["day"] == "Sat"), None)), ("sun", next((x for x in days if x["day"] == "Sun"), None))):
        if d0:
            facts.update({f"{nm}.hi": d0["hi"], f"{nm}.lo": d0["lo"], f"{nm}.rain": d0["rain"], f"{nm}.cond": d0["cond"].lower(),
                          f"{nm}.wet": "precipitation"})
    facts["week.summary"] = "; ".join(f"{x['day']} {x['cond'].lower()} {x['hi']}/{x['lo']}{deg}" + (
        f" ({x['rain']}% chance)" if (x['rain'] or 0) >= 30 else "") for x in days[:6])
    intent = weather_intent(q)
    answer = ""
    # which day is the question about? (Gemma otherwise tends to answer for today)
    names = {"mon": "monday", "tue": "tuesday", "wed": "wednesday", "thu": "thursday", "fri": "friday", "sat": "saturday", "sun": "sunday"}
    if ask_i >= len(days):
        return unavailable
    ask_day = days[ask_i]
    ask_label = ("today" if ask_i == 0 else "tomorrow" if ask_i == 1 else "on " + names.get(ask_day["day"].lower()[:3], ask_day["day"]).title()) if ask_day else ""
    if ask_day and re.search(r"\b(umbrella|rain ?(coat|jacket|boots|gear)|will it (rain|snow)|is it going to (rain|snow))\b", ql) \
            and spec().get("instant", {}).get("weather", True):
        if ask_day["rain"] is None:
            return {"need": "No precipitation probability is available for that day.", "reason": "absent_evidence"}
        p = ask_day["rain"]
        verdict = "Yes" if p >= 60 else "Maybe" if p >= 30 else "Probably not"
        full = names.get(ask_day["day"].lower()[:3], ask_day["day"]).title()
        when = {0: f"Today ({full})", 1: f"Tomorrow ({full})"}.get(ask_i, full)
        requested = re.search(r"\b(?:will it|is it going to) (rain|snow)\b", ql)
        answer = (f"{when} in {place['name']}: {ask_day['cond'].lower()}, {p}% chance of precipitation "
                  f"(high {ask_day['hi']}{deg}, low {ask_day['lo']}{deg}).")
        if requested:
            answer += f" The feed doesn't give a separate probability for {requested[1]}."
        else:
            answer = f"{verdict}. " + answer
    if not answer and (weekday or iso or named or "day after tomorrow" in ql) and intent.get("mode") != "llm":
        answer = (f"{target:%A, %Y-%m-%d} in {place['name']}: {ask_day['cond'].lower()}, "
                  f"high {ask_day['hi']}{deg}, low {ask_day['lo']}{deg}.")
    if not answer and intent.get("mode") != "llm" and spec().get("instant", {}).get("weather", True):
        answer = templated("weather", intent["name"], facts)  # SIM-written answers win over the built-in ones
        if not answer and intent["name"] == "tomorrow" and len(days) > 1:
            t = days[1]
            answer = f"Tomorrow in {place['name']}: {t['cond'].lower()}, high {t['hi']}{deg}, low {t['lo']}{deg}, {t['rain']}% chance of {facts['tomorrow.wet']}."
        elif not answer and intent["name"] == "weekend" and ("sat.hi" in facts or "sun.hi" in facts):
            answer = f"This weekend in {place['name']}: " + "; ".join(
                f"{nm} {facts[k + '.cond']}, high {facts[k + '.hi']}{deg}, low {facts[k + '.lo']}{deg}, {facts[k + '.rain']}% chance of {facts[k + '.wet']}"
                for nm, k in (("Saturday", "sat"), ("Sunday", "sun")) if k + ".hi" in facts) + "."
        elif not answer and intent["name"] == "week":
            answer = f"{place['name']} this week: {facts['week.summary']}."
        elif not answer and intent["name"] == "now":
            t = days[0]
            answer = (f"It's {card['temp']}{deg} and {cond.lower()} in {place['name']} (feels like {card['feels']}{deg}). "
                      f"Today: high {t['hi']}{deg}, low {t['lo']}{deg}, {t['rain']}% chance of precipitation.")
    text = (f"Weather for {where} (Open-Meteo observation, local time {observed:%Y-%m-%d %H:%M}): {cond}, {card['temp']}{deg} "
            f"(feels {card['feels']}{deg}), wind {card['wind']} {wind}, humidity {card['humidity']}%.\nNext hours: " +
            ", ".join(f"{h['h']} {h['t']}{deg} {h['rain']}% precipitation" for h in hours) + "\nDays: " +
            "; ".join(f"{x['day']}: {x['cond']}, {x['hi']}/{x['lo']}{deg}, {x['rain']}% chance of precipitation" for x in days))
    if ask_day and ask_i:
        text += f"\nThe question is about {ask_label} ({ask_day['day']}), not today: answer for {ask_day['day']}."
    return {"cards": [card], "text": text, "answer": answer, "facts": facts, "intent": intent["name"]}


# --------------------------------------------------------------------------- news (Google News RSS)

NEWS_RE = re.compile(r"\b(news|headlines?|breaking|what'?s happening|what is happening|what happened|latest on|update on|updates on|"
                     r"stories|story about|reports? (on|about))\b")


def news(q: str) -> dict:
    s = re.sub(r"[^\w\s'&.-]", " ", q.lower())
    topic = " ".join(w for w in s.split() if w not in STOP and w not in
                     {"news", "headlines", "headline", "breaking", "happening", "happened", "stories", "story", "top", "update",
                      "updates", "anything", "going", "world", "me", "the", "whats", "what's", "on", "about", "latest"}).strip()
    if topic:
        x = fetch("https://news.google.com/rss/search", {"q": f"{topic} when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
                  ttl=_ttl("news", 300), as_json=False, headers=BROWSER, timeout=5)
    else:
        x = fetch("https://news.google.com/rss", {"hl": "en-US", "gl": "US", "ceid": "US:en"}, ttl=_ttl("news", 300), as_json=False,
                  headers=BROWSER, timeout=5)
    items = []
    for it in re.findall(r"<item>(.*?)</item>", x, re.S)[:10]:
        g = lambda tag: htmllib.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", it, re.S) or [None, ""])[1])).strip()  # noqa: E731
        title, src = g("title"), g("source")
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            dt = datetime.strptime(g("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc)
            age = _ago(dt)
        except ValueError:
            age = ""
        items.append({"title": title, "source": src, "url": g("link"), "age": age})
    label = topic.title() if topic else "Top headlines"
    return {"cards": [{"type": "news", "title": label, "items": items[:8]}] if items else [],
            "text": f"News headlines about {topic or 'the top stories'} (Google News, just now):\n" +
                    "\n".join(f"[{n}] {i['title']} ({i['source']}, {i['age']})" for n, i in enumerate(items[:8], 1)),
            "sources": [{"n": n, "title": i["title"], "url": i["url"], "site": i["source"]} for n, i in enumerate(items[:8], 1)]}


# --------------------------------------------------------------------------- markets (Yahoo Finance, CoinGecko, Frankfurter)

CRYPTO = {"bitcoin": "bitcoin", "btc": "bitcoin", "ethereum": "ethereum", "ether": "ethereum", "eth": "ethereum",
          "solana": "solana", "dogecoin": "dogecoin", "doge": "dogecoin", "xrp": "ripple", "ripple": "ripple",
          "cardano": "cardano", "litecoin": "litecoin", "polkadot": "polkadot", "chainlink": "chainlink", "avalanche": "avalanche-2"}
COIN_SYMBOL = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL", "dogecoin": "DOGE", "ripple": "XRP", "cardano": "ADA",
               "litecoin": "LTC", "polkadot": "DOT", "chainlink": "LINK", "avalanche-2": "AVAX"}
INDEXES = {"dow jones": "^DJI", "the dow": "^DJI", "dow": "^DJI", "s&p 500": "^GSPC", "s&p": "^GSPC", "sp500": "^GSPC",
           "nasdaq": "^IXIC", "russell 2000": "^RUT", "vix": "^VIX", "ftse": "^FTSE", "nikkei": "^N225", "dax": "^GDAXI"}
CURRENCIES = {"dollar": "USD", "dollars": "USD", "usd": "USD", "euro": "EUR", "euros": "EUR", "eur": "EUR", "pound": "GBP",
              "pounds": "GBP", "gbp": "GBP", "yen": "JPY", "jpy": "JPY", "yuan": "CNY", "cny": "CNY", "rupee": "INR", "rupees": "INR",
              "inr": "INR", "peso": "MXN", "pesos": "MXN", "mxn": "MXN", "cad": "CAD", "canadian dollars": "CAD", "aud": "AUD",
              "franc": "CHF", "francs": "CHF", "chf": "CHF", "won": "KRW", "krw": "KRW", "sek": "SEK", "nok": "NOK", "pln": "PLN"}
MARKET_RE = re.compile(r"\b(stocks?|shares|share price|stock price|trading at|market cap|ticker|"
                       r"exchange rate|crypto|bitcoin|btc|ethereum|dogecoin|xrp|solana|dow jones|the dow|s&p( 500)?|nasdaq|"
                       r"stock market|markets? (doing|today|up|down))\b|\$[A-Z]{1,5}\b")
BROAD_MARKET_RE = re.compile(r"\b(stock market|the market|markets|wall street|stocks (doing|today|up|down))\b")


def _fx(q: str) -> dict | None:
    s = q.lower()
    names = "|".join(sorted(map(re.escape, CURRENCIES), key=len, reverse=True))
    m = re.search(rf"(\d[\d,.]*)?\s*({names})\s+(?:to|in|into)\s+({names})\b", s)
    if not m:
        return None
    amt = float((m.group(1) or "1").replace(",", ""))
    a, b = CURRENCIES[m.group(2)], CURRENCIES[m.group(3)]
    if a == b:
        return None
    j = fetch("https://api.frankfurter.app/latest", {"from": a, "to": b}, ttl=1800, timeout=4)
    rate = j["rates"][b]
    item = {"name": f"{a} → {b}", "symbol": f"{a}{b}", "price": round(amt * rate, 4 if amt * rate < 10 else 2), "currency": b,
            "note": f"{amt:g} {a} at {rate:.4f} (ECB reference rate, {j['date']})"}
    return {"cards": [{"type": "quote", "items": [item]}], "answer": f"{amt:g} {a} is {item['price']:,} {b} (ECB reference rate {rate:.4f}, {j['date']}).",
            "text": f"Exchange rate (ECB via Frankfurter, {j['date']}): {amt:g} {a} = {item['price']} {b} (rate {rate:.4f})."}


def _quote(symbol: str) -> dict | None:
    j = fetch(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}", {"range": "1d", "interval": "15m"}, ttl=30,
              headers=BROWSER, timeout=4)
    m = j["chart"]["result"][0]["meta"]
    price, prev = m.get("regularMarketPrice"), m.get("chartPreviousClose") or m.get("previousClose")
    if price is None:
        return None
    ch = price - prev if prev else 0
    t = datetime.fromtimestamp(m.get("regularMarketTime", time.time())).strftime("%b %d %I:%M %p").replace(" 0", " ")
    return {"name": m.get("longName") or m.get("shortName") or symbol, "symbol": m.get("symbol", symbol), "price": round(price, 2),
            "change": round(ch, 2), "pct": round(100 * ch / prev, 2) if prev else 0, "currency": m.get("currency", ""), "time": t,
            "exchange": m.get("exchangeName", "")}


def markets(q: str) -> dict | None:
    s = q.lower()
    fx = _fx(q)
    if fx:
        return fx
    items = []
    coins = list(dict.fromkeys(CRYPTO[w] for w in re.findall(r"[a-z]+", s) if w in CRYPTO))
    if coins:
        j = fetch("https://api.coingecko.com/api/v3/simple/price", {"ids": ",".join(coins), "vs_currencies": "usd",
                                                                     "include_24hr_change": "true"}, ttl=30, timeout=4)
        for c in coins:
            if c in j:
                items.append({"name": c.replace("-2", "").title(), "symbol": COIN_SYMBOL.get(c, c.upper()[:5]), "price": j[c]["usd"], "currency": "USD",
                              "pct": round(j[c].get("usd_24h_change") or 0, 2), "note": "24 h change"})
    for name, sym in INDEXES.items():
        if re.search(rf"(?<![\w&]){re.escape(name)}(?![\w&])", s) and all(i["symbol"] != sym for i in items):
            items.append(_quote(sym))
            break
    if not items and BROAD_MARKET_RE.search(s):  # "how's the stock market doing?" -> the big three indexes
        items = list(POOL.map(_quote, ("^GSPC", "^DJI", "^IXIC")))
    if not items:
        tick = re.findall(r"\$([A-Z]{1,5})\b", q) or re.findall(r"\b([A-Z]{2,5})\b(?=\s+(?:stock|shares|price))", q)
        name = None
        if not tick:
            m = re.search(r"(?:price of|how much is|how's|how is|stock price (?:of|for)|shares of|market cap of)\s+([\w .&'-]+?)(?:\s+(?:stock|shares|today|now|trading|doing|worth)\b|[?!.]|$)", s) \
                or re.search(r"([\w .&'-]+?)\s+(?:stock|shares|share price|stock price)\b", s)
            name = m and m.group(1).strip()
            name = name and re.sub(r"^(the|a|an|what is|what's|whats|how is|how's)\s+", "", name)
        if name:
            j = fetch("https://query1.finance.yahoo.com/v1/finance/search", {"q": name, "quotesCount": 3, "newsCount": 0}, ttl=86400,
                      headers=BROWSER, timeout=4, disk=True)
            tick = [x["symbol"] for x in j.get("quotes", []) if x.get("quoteType") in ("EQUITY", "ETF", "INDEX", "MUTUALFUND")][:1]
        for t in tick[:3]:
            try:
                items.append(_quote(t))
            except Exception:
                pass
    items = [i for i in items if i]
    if not items:
        return None

    def say(i):
        p = f"{i['price']:,.2f}" if i["price"] >= 1 else f"{i['price']:.4f}"
        if str(i.get("symbol", "")).startswith("^"):  # an index is in points, not dollars
            pass
        elif i.get("currency") == "USD":
            p = f"${p}"
        else:
            p = f"{p} {i.get('currency', '')}".strip()
        if "change" in i:
            mv = f", {'up' if i['pct'] >= 0 else 'down'} {abs(i['pct'])}% today"
        elif "pct" in i:
            mv = f", {'up' if i['pct'] >= 0 else 'down'} {abs(i['pct'])}% in 24 hours"
        else:
            mv = ""
        return f"{i['name']} is at {p}{mv}"
    i0 = items[0]
    facts = {"name": i0["name"], "symbol": i0.get("symbol"), "price": i0["price"], "currency": i0.get("currency"),
             "pct": i0.get("pct"), "change": i0.get("change"), "direction": "up" if (i0.get("pct") or 0) >= 0 else "down",
             "time": i0.get("time")}
    answer = templated("markets", "quote", facts) or (("; ".join(say(i) for i in items) + ".") if len(items) <= 3 else "")
    return {"cards": [{"type": "quote", "items": items}], "answer": answer, "facts": facts, "intent": "quote",
            "text": "Market data (just now): " + "; ".join(
                f"{i['name']} ({i['symbol']}): {i['price']} {i['currency']}" + (f", {i['change']:+} ({i['pct']:+}%) today" if 'change' in i
                                                                                else f", {i['pct']:+}% in 24 h" if 'pct' in i else "") +
                (f" as of {i['time']}" if i.get("time") else "") for i in items)}


# --------------------------------------------------------------------------- Wikipedia, Bing, page reading

def wiki(q: str) -> dict | None:
    s = re.sub(r"^(who|what) (is|was|are|were) (the )?|^(tell me about|explain) ", "", q.strip().rstrip("?").lower())
    if len(s) < 3:
        return None
    j = fetch("https://en.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": s, "format": "json",
                                                     "srlimit": 1}, ttl=86400, timeout=3, disk=True)
    hits = j.get("query", {}).get("search", [])
    if not hits:
        return None
    title = hits[0]["title"]
    sm = fetch("https://en.wikipedia.org/api/rest_v1/page/summary/" + title.replace(" ", "_"), ttl=86400, timeout=3, disk=True)
    if sm.get("type") == "disambiguation" or not sm.get("extract"):
        return None
    return {"title": f"{title} - Wikipedia", "url": sm.get("content_urls", {}).get("desktop", {}).get("page", ""),
            "site": "wikipedia.org", "snippet": sm["extract"][:900]}


# --------------------------------------------------------------------------- structured facts (Wikidata): who holds a job, populations

_ROLES = [  # (words people use, Wikidata properties to try in order, how to say it)
    (r"ceo|chief executive(?: officer)?", ["P169"], "CEO"),
    (r"prime minister|premier", ["P6"], "prime minister"),
    (r"mayor", ["P6"], "mayor"), (r"governor", ["P6"], "governor"),
    (r"president", ["P35", "P488", "P6"], "president"),
    (r"king|queen|monarch", ["P35"], "head of state"),
    (r"chair(?:man|woman|person)?", ["P488"], "chair"),
    (r"head coach|coach|manager", ["P286"], "head coach"),
    (r"founder|founders", ["P112"], "founder"), (r"owner", ["P127"], "owner"),
    (r"leader|head", ["P6", "P35", "P488", "P169"], "leader"),
]
_ROLE_ALT = "|".join(r for r, _, _ in _ROLES)
_FACT_PATTERNS = [
    re.compile(rf"^(?:who|what)(?:'s|s| is| was| are)?\s+(?:the\s+)?(?:current\s+|new\s+|present\s+)?(?P<role>{_ROLE_ALT})\s+(?:of|for|at)\s+(?:the\s+)?(?P<ent>.+?)(?:\s+(?:right )?now|\s+today|\s+currently)?$"),
    re.compile(rf"^(?:who|what)(?:'s|s| is| was| are)?\s+(?:the\s+)?(?P<ent>.+?)(?:'s|s'|’s)\s+(?:current\s+|new\s+)?(?P<role>{_ROLE_ALT})(?:\s+(?:right )?now|\s+today|\s+currently)?$"),
    re.compile(r"^who\s+(?:currently\s+)?(?P<role>runs|leads|heads)\s+(?:the\s+)?(?P<ent>(?:(?!\b(?:in|at|for|with|on)\b)[a-z0-9&.' -]){2,40})$"),
    re.compile(r"^who\s+(?P<role>founded|started|created)\s+(?:the\s+)?(?P<ent>(?:(?!\b(?:in|at|for|with|on)\b)[a-z0-9&.' -]){2,40})$"),
    re.compile(r"^(?:what(?:'s|s| is)\s+)?(?:the\s+)?(?:current\s+)?(?P<role>population)\s+(?:of|in)\s+(?P<ent>.+?)(?:\s+now)?$"),
    re.compile(r"^how many (?P<role>people)\s+(?:live|are there|reside)\s+in\s+(?P<ent>.+?)(?:\s+now)?$"),
    re.compile(r"^how (?:big|large) is (?:the )?(?P<role>population) of (?P<ent>.+)$"),
]


def fact_question(q: str) -> dict | None:
    """'who is the ceo of microsoft' / "nvidia's ceo" / 'population of seattle' -> {'ent', 'props', 'say'}; else None."""
    s = re.sub(r"[?!.]+$", "", q.strip().lower()).strip()
    s = re.sub(r"^(?:hey,?\s+)?(?:capy(?: space)?,?\s+)?(?:do you know |can you tell me |tell me )?", "", s)
    for p in _FACT_PATTERNS:
        m = p.match(s)
        if not m:
            continue
        role, ent = m.group("role"), m.group("ent").strip(" ,")
        if not ent or PERSONAL_RE.search(ent) or len(ent) > 60:
            return None
        if role in ("population", "people"):
            return {"ent": ent, "props": ["P1082"], "say": "population"}
        if role in ("founded", "started", "created"):
            return {"ent": ent, "props": ["P112"], "say": "founder"}
        if role in ("runs", "leads", "heads"):
            return {"ent": ent, "props": ["P169", "P6", "P35", "P488"], "say": "leader"}
        for rx, props, say in _ROLES:
            if re.fullmatch(rx, role):
                return {"ent": ent, "props": props, "say": say}
    return None


def _wd_entity(eid: str) -> dict:
    return fetch(f"https://www.wikidata.org/wiki/Special:EntityData/{eid}.json", ttl=86400, timeout=5, disk=True)["entities"][eid]


def _wd_label(e: dict) -> str | None:
    """English name, else the multilingual one, else the English Wikipedia title, else any label (new entries often lack 'en')."""
    lab = e.get("labels", {})
    for k in ("en", "mul", "en-gb", "en-us"):
        if lab.get(k, {}).get("value"):
            return lab[k]["value"]
    t = e.get("sitelinks", {}).get("enwiki", {}).get("title")
    return t or next((v.get("value") for v in lab.values() if v.get("value")), None)


def _wd_year(c: dict, prop: str) -> str:
    t = str((c.get("qualifiers", {}).get(prop) or [{}])[0].get("datavalue", {}).get("value", {}).get("time", ""))
    return t[1:5] if re.match(r"^\+\d{4}", t) else ""


def _wd_current(claim, today):
    """Use date qualifiers at their stated precision. An indeterminate boundary cannot prove incumbency."""
    for key in ("P580", "P582"):
        for snak in claim.get("qualifiers", {}).get(key, []):
            value = (snak.get("datavalue") or {}).get("value") or {}
            raw = value.get("time", "")
            if not re.match(r"^\+\d{4}-\d\d-\d\dT", raw):
                return None
            length = {9: 4, 10: 7, 11: 10}.get(value.get("precision", 11))
            if not length:
                return None
            boundary, now = raw[1:1+length], today[:length]
            if boundary == now and length < 10:
                return None
            if key == "P580" and boundary > now or key == "P582" and boundary <= now:
                return False
    return True


def wikidata_fact(q: str) -> dict | None:
    """Answer a 'who holds this job' / 'how many people live in' question from Wikidata (structured, kept current by editors)."""
    fq = fact_question(q)
    if not fq or re.search(r"\b(?:was|were|former|previous|before|after|as of|in (?:19|20)\d\d)\b", q, re.I):
        return None
    # Head of state/government and chair do not establish a more specific title.
    if fq["say"] in {"president", "governor", "mayor", "prime minister", "head of state"}:
        return None
    j = fetch("https://www.wikidata.org/w/api.php", {"action": "wbsearchentities", "search": fq["ent"], "language": "en",
                                                     "format": "json", "limit": 4, "type": "item"}, ttl=86400, timeout=4, disk=True)
    candidates = [c for c in j.get("search", []) if fq["ent"].casefold() in
                  {str(c.get("label", "")).casefold(), str((c.get("match") or {}).get("text", "")).casefold()}]
    if len(candidates) != 1:
        return None
    cand = candidates[0]
    try:
        e = _wd_entity(cand["id"])
    except (KeyError, requests.RequestException):
        return None
    for prop in fq["props"]:
        claims = e.get("claims", {}).get(prop, [])
        eligible = [c for c in claims if c.get("rank") in ("preferred", "normal") and c.get("mainsnak", {}).get("datavalue")]
        if prop not in ("P1082", "P112"):
            today = datetime.now(timezone.utc).date().isoformat()
            dated = [(_wd_current(c, today), c) for c in eligible]
            if any(active is None for active, _ in dated):
                return None
            eligible = [c for active, c in dated if active]
        best = [c for c in eligible if c["rank"] == "preferred"] or eligible
        if not best:
            continue
        name = _wd_label(e) or cand.get("label") or fq["ent"].title()
        url = f"https://www.wikidata.org/wiki/{cand['id']}"
        src = [{"title": f"{name} - Wikidata", "url": url, "site": "wikidata.org", "snippet": cand.get("description", "")}]
        if prop == "P1082":
            c = sorted(best, key=lambda c: _wd_year(c, "P585"))[-1]
            n = int(float(c["mainsnak"]["datavalue"]["value"]["amount"]))
            yr = _wd_year(c, "P585")
            ans = f"{name} has about {n:,} people" + (f" ({yr} figure)." if yr else ".")
            return {"answer": ans + " [1]", "context": f"Wikidata: population of {name} ({cand.get('description', '')}): {n:,}"
                    + (f", as of {yr}" if yr else ""), "sources": src, "facts": {"population": n, "year": yr}}
        people = []
        seen_ids = set()
        for c in best:
            v = c["mainsnak"]["datavalue"]["value"]
            if not isinstance(v, dict) or "id" not in v:
                return None
            if v["id"] in seen_ids:
                continue
            seen_ids.add(v["id"])
            try:
                lab = _wd_label(_wd_entity(v["id"]))
            except Exception:
                lab = None
            if not lab:
                return None
            starts = {_wd_year(x, "P580") for x in best if x["mainsnak"]["datavalue"]["value"] == v}
            people.append((lab, starts.pop() if len(starts) == 1 else ""))
        if not people or (len(people) != 1 and fq["say"] != "founder"):
            return None
        role = fq["say"] if fq["say"] != "leader" else {"P169": "CEO", "P6": "head of government", "P35": "head of state",
                                                        "P488": "chair"}[prop]
        names = [p for p, _ in people]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        since = people[0][1] if len(people) == 1 and people[0][1] else ""
        poss = f"{name}'" if name.endswith("s") else f"{name}'s"
        ans = f"{poss} {role}{'s are' if len(people) > 1 else ' is'} {who}" + (f" (since {since})." if since else ".")
        return {"answer": ans + " [1]", "context": f"Wikidata: {role} of {name} ({cand.get('description', '')}): {who}"
                + (f", in office since {since}" if since else ""), "sources": src, "facts": {"who": who, "since": since, "entity": name, "role": role}}
    return None


def _bing_url(u: str) -> str:
    u = htmllib.unescape(u)
    if "bing.com/ck/a" in u:
        enc = (parse_qs(urlparse(u).query).get("u") or [""])[0]
        if enc.startswith("a1"):
            enc = enc[2:]
            try:
                return base64.urlsafe_b64decode(enc + "=" * (-len(enc) % 4)).decode()
            except Exception:
                pass
    return u


def bing(q: str, n: int = 8) -> list[dict]:
    page = fetch("https://www.bing.com/search", {"q": q, "setlang": "en", "cc": "US", "count": 15}, ttl=_ttl("search", 600), as_json=False,
                 headers=BROWSER, timeout=4)
    out = []
    for blk in page.split('<li class="b_algo"')[1:]:
        a = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not a:
            continue
        p = re.search(r'<p[^>]*>(.*?)</p>', blk, re.S) or re.search(r'class="b_lineclamp\d?"[^>]*>(.*?)</', blk, re.S)
        clean = lambda t: re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", t))).replace(" ", " ").strip()  # noqa: E731
        url = _bing_url(a.group(1))
        if not url.startswith("http"):
            continue
        out.append({"title": clean(a.group(2)), "url": url, "site": urlparse(url).netloc.removeprefix("www."),
                    "snippet": clean(p.group(1)) if p else ""})
        if len(out) >= n:
            break
    return out


def relevant(r: dict, q: str) -> bool:
    """Keep a result only if it's actually about the question (engines sometimes answer a looser query)."""
    terms = [w for w in _words(q) if w not in STOP]
    if not terms:
        return True
    hay = (r.get("title", "") + " " + r.get("snippet", "") + " " + r.get("url", "")).lower()
    hits = sum(1 for t in terms if t in hay)
    return hits >= max(1, math.ceil(0.6 * len(terms)))


def brave(q: str, key: str, n: int = 10) -> list[dict]:
    """Brave Search API (optional; your own free key in Preferences). Comes with extra snippets, so fewer pages to read."""
    j = fetch("https://api.search.brave.com/res/v1/web/search", {"q": q, "count": n, "extra_snippets": "true"}, ttl=600,
              headers={"X-Subscription-Token": key, "Accept": "application/json"}, timeout=4)
    out = []
    for r in j.get("web", {}).get("results", [])[:n]:
        snip = re.sub(r"<[^>]+>", "", " ".join([r.get("description", "")] + (r.get("extra_snippets") or [])[:3]))
        out.append({"title": htmllib.unescape(r.get("title", "")), "url": r["url"], "site": urlparse(r["url"]).netloc.removeprefix("www."),
                    "snippet": htmllib.unescape(snip)[:900] + (f" ({r['age']})" if r.get("age") else "")})
    return out


def news_results(q: str, n: int = 6) -> list[dict]:
    """Google News search as plain results: titles, outlets and times for anything recent (links aren't readable pages)."""
    x = fetch("https://news.google.com/rss/search", {"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"}, ttl=600, as_json=False,
              headers=BROWSER, timeout=4)
    out = []
    for it in re.findall(r"<item>(.*?)</item>", x, re.S)[:n]:
        g = lambda tag: htmllib.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", it, re.S) or [None, ""])[1])).strip()  # noqa: E731
        title, src = g("title"), g("source")
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            age = _ago(datetime.strptime(g("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc))
        except ValueError:
            age = ""
        out.append({"title": title, "url": g("link"), "site": src or "news", "snippet": f"News headline, {age}.", "_noread": True})
    return out


def wiki_pages(q: str, n: int = 2) -> list[dict]:
    """Wikipedia articles through its API: search, then the plain text of the top articles (readable, no scraping)."""
    j = fetch("https://en.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": q, "format": "json",
                                                     "srlimit": n}, ttl=86400, timeout=3, disk=True)
    titles = [h["title"] for h in j.get("query", {}).get("search", [])][:n]
    if not titles:
        return []
    k = fetch("https://en.wikipedia.org/w/api.php", {"action": "query", "prop": "extracts", "explaintext": 1, "exlimit": n,
                                                     "titles": "|".join(titles), "format": "json", "redirects": 1},
              ttl=86400, timeout=4, disk=True)
    out = []
    for p in k.get("query", {}).get("pages", {}).values():
        text = re.sub(r"\n={2,}\s*(See also|References|External links|Further reading|Notes)\s*={2,}.*", "", p.get("extract", ""), flags=re.S)
        if len(text) < 200:
            continue
        url = "https://en.wikipedia.org/wiki/" + p["title"].replace(" ", "_")
        page = {"url": url, "title": p["title"] + " - Wikipedia", "text": re.sub(r"\n={2,}\s*(.*?)\s*={2,}", r"\n## \1", text)[:60000]}
        out.append({"title": page["title"], "url": url, "site": "wikipedia.org", "snippet": text[:300], "_page": page})
    out.sort(key=lambda r: titles.index(r["title"][:-12]) if r["title"][:-12] in titles else 9)
    return out


def instant(q: str) -> dict | None:
    """DuckDuckGo's Instant Answer API: a one-paragraph answer for well-known things, when there is one."""
    j = fetch("https://api.duckduckgo.com/", {"q": q, "format": "json", "no_html": 1, "skip_disambig": 1}, ttl=86400, timeout=3, disk=True)
    text = j.get("AbstractText") or j.get("Answer") or ""
    if len(text) < 40:
        return None
    return {"title": j.get("Heading") or q, "url": j.get("AbstractURL") or "https://duckduckgo.com", "site": j.get("AbstractSource") or "duckduckgo",
            "snippet": text[:900], "_noread": True}


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "button", "iframe", "template",
            "select", "figure", "menu", "dialog"}
    BLOCK = {"p", "h1", "h2", "h3", "h4", "li", "td", "th", "blockquote", "pre", "article", "section", "div", "br", "tr", "dd",
             "dt", "figcaption", "main", "table", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.blocks, self.cur, self.title, self.in_title = 0, [], [], "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in self.BLOCK:
            self._flush()
        if tag in ("h1", "h2", "h3"):
            self.cur.append("## ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self.in_title = False
        elif tag in self.BLOCK:
            self._flush()

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.cur.append(data)

    def _flush(self):
        t = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        self.cur = []
        if t and t != "##":
            self.blocks.append(t)


JUNK = re.compile(r"(?i)(cookie|subscribe|sign up|sign in|log in|newsletter|advertisement|all rights reserved|©|privacy policy|"
                  r"terms of (use|service)|accept all|enable javascript|skip to (main )?content|share this|follow us)")


def _needs_fresh_page(q):
    return bool(LIVE_RE.search(q.lower()) or fact_question(q))


def read(url: str, timeout: float = 3.0, *, fresh=False) -> dict | None:
    """Fetch a page and keep only its readable text (cached 6 h locally)."""
    shieldpolicy.require_unprotected()
    hit = None if fresh else STORE.page(url, 6 * 3600)
    if hit:
        return hit
    host = urlparse(url).netloc
    headers = BOT if host.endswith("wikipedia.org") else BROWSER
    r = _S.get(url, headers=headers, timeout=timeout, stream=True)
    ctype = r.headers.get("Content-Type", "")
    if r.status_code >= 400 or not ("html" in ctype or "text/plain" in ctype):
        r.close()
        return None
    raw = r.raw.read(1_500_000, decode_content=True)
    r.close()
    text = raw.decode(r.encoding or "utf-8", "ignore")
    if "text/plain" in ctype:
        title, blocks = url, text.splitlines()
    else:
        p = _Text()
        try:
            p.feed(text)
            p.close()
        except Exception:
            pass
        title, blocks = p.title.strip() or url, p.blocks
    keep = [b for b in blocks if (len(b) > 60 or b.startswith("## ")) and not (len(b) < 200 and JUNK.search(b))]
    body = "\n".join(dict.fromkeys(keep))[:60000]
    if len(body) < 200:
        return None
    STORE.add_page(url, title[:200], body)
    return {"url": url, "title": title[:200], "text": body}


SKIP_SITES = re.compile(r"(youtube\.com|youtu\.be|tiktok\.com|facebook\.com|instagram\.com|twitter\.com|x\.com|pinterest\.|"
                        r"linkedin\.com|reddit\.com|quora\.com|\.pdf($|\?))")


EMBED = None  # set by Capy Space: texts -> unit vectors (the local nomic embedder), for meaning-based re-ranking
PREFS = None  # set by Capy Space: -> current settings (followed teams, home city) for "my team" / "at home"


def personalize(q: str, prefs: dict | None = None) -> str:
    """'how did my team do?' -> 'how did Los Angeles Lakers do?'; 'weather at home' -> 'weather in Denver'. Only used to
    pick league feeds / a forecast city - the rewritten question itself is never sent to a search engine."""
    prefs = prefs if prefs is not None else (PREFS() if PREFS else {})
    s = q
    teams = [t for t in (prefs.get("web_teams") or []) if t]
    if teams:
        s = re.sub(r"(?i)\bmy (?:favou?rite )?teams\b", " and ".join(teams[:2]), s)
        s = re.sub(r"(?i)\bmy (?:favou?rite )?team\b", teams[0], s)
        if re.search(r"(?i)\b(win|won|lose|lost|play|playing|score|game|doing|do|record|next|tonight)\b", s):
            s = re.sub(r"(?i)\b(?:did|do|are|were) we\b", lambda m: m.group(0).split()[0] + " " + teams[0], s)
    city = prefs.get("web_home_city")
    if city and WEATHER_RE.search(s.lower()):
        s = re.sub(r"(?i)\b(at home|back home|where i live|my area|around here|here)\b", f"in {city}", s)
    return s


def passages(q: str, pages: list[dict], k: int, size: int = 650, per_page: int = 3, rerank: bool = False) -> list[tuple[int, str]]:
    """The k chunks that best match the question (BM25-ish, then re-ranked by meaning when the embedder is up),
    at most per_page from one page, in page order."""
    terms = [w for w in _words(q) if w not in STOP] or _words(q)
    chunks = []
    for i, p in enumerate(pages):
        buf = ""
        for para in p["text"].split("\n"):
            if len(buf) + len(para) > size and buf:
                chunks.append((i, buf.strip()))
                buf = ""
            buf += para + "\n"
        if buf.strip():
            chunks.append((i, buf.strip()))
    if not chunks:
        return []
    toks = [Counter(_words(c)) for _, c in chunks]
    n = len(chunks)
    idf = {t: math.log(1 + n / (1 + sum(1 for c in toks if t in c))) for t in set(terms)}
    avg = sum(sum(c.values()) for c in toks) / n
    wants_num = re.search(r"\b(how (many|much|old|long|tall|far)|when|what time|score|price|cost|date|year|percent)\b", q.lower())
    scored = []
    for j, ((i, c), tf) in enumerate(zip(chunks, toks)):
        ln = sum(tf.values())
        s = sum(idf[t] * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * ln / avg)) for t in idf if tf[t])
        if not s:
            continue  # Numbers and source rank alone are not evidence about the subject.
        s += 0.15 / (1 + i)  # better-ranked results first on ties
        if wants_num and re.search(r"\d", c):
            s += 0.3
        scored.append((s, j, i, c))
    scored.sort(reverse=True)
    if rerank and EMBED and len(scored) > k:
        try:  # meaning beats word overlap for paraphrases ("battery life" vs "lasts 14 hours")
            pool = [x for x in scored if x[0] > 0.2][: max(3 * k, 24)]
            vecs = EMBED([f"search_query: {q}"] + [f"search_document: {c[:1200]}" for _, _, _, c in pool])
            sims = vecs[1:] @ vecs[0]
            top = max(x[0] for x in pool) or 1.0
            scored = sorted(((0.7 * float(sim) + 0.3 * x[0] / top, x[1], x[2], x[3]) for x, sim in zip(pool, sims)), reverse=True)
        except Exception as e:
            log.info("rerank: %s", e)
    picked, per = [], Counter()
    for s, j, i, c in scored:
        if s <= 0.2 or per[i] >= per_page:
            continue
        picked.append((j, i, c))
        per[i] += 1
        if len(picked) >= k:
            break
    return [(i, c) for j, i, c in sorted(picked)]


def search_terms(q: str) -> str:
    """'Hey, can you search the web for X please?' -> 'X' (what a search engine should see)."""
    s = q.strip()
    s = re.sub(r"(?i)^(hey|ok|okay)?[, ]*(recall|myrecall|capy(?: space)?)?[, ]*(can|could|would|will) you (please )?", "", s)
    s = re.sub(r"(?i)^(please )?(do (some )?(deep )?research on|deep research|research|investigate|dig into|look up|google|"
               r"search( the)?( web| online| internet)?( for)?|find( me)?( out)?|check (the )?(web|internet) for)\s+", "", s)
    s = re.sub(r"(?i)\s+(on the (web|internet)|online|for me|please)\s*([?.!]*)$", r"\3", s)
    return s.strip() or q.strip()


def search_all(q: str, brave_key: str = "", deep: bool = False) -> list[dict]:
    """All engines at once; ordered best first, off-topic results dropped."""
    jobs = {"ia": POOL.submit(instant, q), "wiki": POOL.submit(wiki_pages, q, 2),
            "news": POOL.submit(news_results, q, 6 if deep else 4), "bing": POOL.submit(bing, q)}
    if brave_key:
        jobs["brave"] = POOL.submit(brave, q, brave_key)
    got = {}
    for name, f in jobs.items():
        try:
            got[name] = f.result(timeout=5) or []
        except Exception as e:
            log.info("engine %s: %s", name, type(e).__name__)  # (the error text can contain the question)
            got[name] = []
    ia = got["ia"] if isinstance(got["ia"], dict) else None
    web = got.get("brave") or [r for r in got["bing"] if relevant(r, q)]
    wiki_hits = [r for r in got["wiki"] if relevant({"title": r["title"], "snippet": r["_page"]["text"][:3000]}, q)]
    recent = LIVE_RE.search(q.lower()) or len(web) < 3
    out = ([ia] if ia else []) + web[:6] + wiki_hits[:1 if web else 2] + (got["news"] if recent else got["news"][:2]) + wiki_hits[1:]
    seen, res = set(), []
    for r in out:
        if r["url"] not in seen:
            seen.add(r["url"])
            res.append(r)
    return res


def _fast_search(q: str, brave_key: str, n_pages: int, t0: float) -> tuple[list[dict], dict]:
    """Quick path: start reading the main engine's top results the moment it answers, while Wikipedia, news and
    instant answers are still coming in. Returns (results in search_all order, {future: result} of page reads)."""
    jobs = {"ia": POOL.submit(instant, q), "wiki": POOL.submit(wiki_pages, q, 2), "news": POOL.submit(news_results, q, 4)}
    prim = POOL.submit(brave, q, brave_key) if brave_key else POOL.submit(bing, q)
    try:
        raw = prim.result(timeout=_budget("engine_seconds", 1.4)) or []
    except Exception as e:
        log.info("engine %s: %s", "brave" if brave_key else "bing", type(e).__name__)
        raw = []
    web = raw if brave_key else [r for r in raw if relevant(r, q)]
    reads = {}
    for r in [r for r in web if not SKIP_SITES.search(r["url"])][:n_pages]:
        reads[POOL.submit(read, r["url"], 2.5, fresh=_needs_fresh_page(q))] = r
    done, _ = cf.wait(jobs.values(), timeout=max(0.15, _budget("engine_seconds", 1.4) - (time.perf_counter() - t0)))
    got = {k: (f.result() if f in done and not f.exception() else []) or [] for k, f in jobs.items()}
    ia = got["ia"] if isinstance(got["ia"], dict) else None
    wiki_hits = [r for r in got["wiki"] if relevant({"title": r["title"], "snippet": r["_page"]["text"][:3000]}, q)]
    recent = LIVE_RE.search(q.lower()) or len(web) < 3
    out = ([ia] if ia else []) + web[:6] + wiki_hits[:1 if web else 2] + (got["news"] if recent else got["news"][:2]) + wiki_hits[1:]
    seen, res = set(), []
    for r in out:
        if r["url"] not in seen:
            seen.add(r["url"])
            res.append(r)
    return res, reads


def gather(q: str, deep: bool = False, queries: list[str] | None = None, brave_key: str = "") -> dict:
    """Search, read the best pages in parallel within a time budget, keep the matching passages."""
    t0 = time.perf_counter()
    q = search_terms(q)
    queries = [search_terms(x) for x in queries] if queries else [q]
    budget = _budget("deep_seconds", 7.0) if deep else _budget("fast_seconds", 1.9)
    n_pages = int(_budget("deep_pages", 8) if deep else _budget("fast_pages", 3))
    results, seen, futs = [], set(), {}
    if not deep and len(queries) == 1:
        results, futs = _fast_search(q, brave_key, n_pages, t0)
        seen = {r["url"] for r in results}
    else:
        for f in [POOL.submit(search_all, x, brave_key, deep) for x in queries]:
            try:
                for r in f.result(timeout=8):
                    if r["url"] not in seen:
                        seen.add(r["url"])
                        results.append(r)
            except Exception as e:
                log.warning("search: %s", type(e).__name__)
    local = [] if _needs_fresh_page(q) else STORE.find_pages(q, 6 * 3600, 2)
    for p in local:
        if p["url"] not in seen:
            results.append({"title": p["title"], "url": p["url"], "site": urlparse(p["url"]).netloc, "snippet": "", "_page": p})
            seen.add(p["url"])
    reading = {id(r) for r in futs.values()}
    to_read = [r for r in results if "_page" not in r and id(r) not in reading and not r.get("_noread")
               and not SKIP_SITES.search(r["url"])][:max(0, n_pages - len(futs))]
    futs.update({POOL.submit(read, r["url"], 2.5 if not deep else 6, fresh=_needs_fresh_page(q)): r for r in to_read})
    pending = set(futs)
    enough = int(_budget("enough_pages", 2))
    got_pages = sum(1 for r in results if r.get("_page"))
    while pending:  # stop once a couple of good pages are in (fast path), or the budget runs out
        left = budget - (time.perf_counter() - t0)
        if left <= 0:
            break
        done, pending = cf.wait(pending, timeout=left, return_when=cf.FIRST_COMPLETED)
        for f in done:
            try:
                p = f.result()
                if p:
                    futs[f]["_page"] = p
                    got_pages += 1
            except Exception:
                pass
        if not deep and got_pages >= enough and time.perf_counter() - t0 > 0.6:
            break
    sources = results[: (12 if deep else 6)]
    pages = [r["_page"] for r in sources if r.get("_page")]
    picks = passages(q, pages, k=14 if deep else 5, per_page=3 if deep else 2,
                     rerank=deep or bool(spec().get("budget", {}).get("rerank_fast", 0)))
    by_page: dict[int, list[str]] = {}
    for i, c in picks:
        by_page.setdefault(i, []).append(c)
    cited = []
    cap = int(_budget("deep_chars", 15000) if deep else _budget("fast_chars", 5600))
    page_ix = {id(p): n for n, p in enumerate(pages)}
    blocks = []
    for r in sources:
        pi = page_ix.get(id(r.get("_page")))
        evidence = "\n...\n".join(filter(None, [(r.get("snippet") or "").strip(), *by_page.get(pi, [])]))
        if not evidence:
            continue
        n = len(cited) + 1
        header = f"[{n}] {r['title']} - {r['site']}\n"
        if cap <= len(header):
            break
        block = header + evidence[:cap - len(header)]
        blocks.append(block)
        cited.append({"n": n, "title": r["title"], "url": r["url"], "site": r["site"]})
        cap -= len(block) + 2
    return {"sources": cited, "context": "\n\n".join(blocks), "read": len(pages),
            "ms": round(1000 * (time.perf_counter() - t0))}


# --------------------------------------------------------------------------- routing + the one call everything uses

EXPLICIT_RE = re.compile(r"\b(search( the)?( web| online| internet)?( for)?|look (it |this |that )?up|google( it)?|bing it|"
                         r"on the (web|internet)|online|web search|check (the )?(web|internet)|browse)\b")
RESEARCH_RE = re.compile(r"^\s*(deep research|research|investigate|dig into|do (some )?research on)\b", re.I)
LIVE_RE = re.compile(r"\b(latest|newest|recent(ly)?|current(ly)?|right now|today'?s?|tonight|this (week|weekend|month|season|year)|"
                     r"yesterday'?s?|last night|upcoming|release date|come out|coming out|released|price of|how much (is|does|do|are)|"
                     r"cost of|open now|hours (for|of)|202[5-9]|election|polls?|announce[ds]?|launch(ed|es)?|"
                     r"who (won|wins|is winning|leads|is leading)|is it true|did .* (die|resign|win)|still alive|"
                     r"reviews?|benchmarks?|specs|worth (it|buying)|best .+ (to buy|for the money|right now)|vs\.?|versus|"
                     r"postponed|cancell?ed|delayed|outage|(is|are) .+ down|how old (is|are)|net worth)\b")
FACT_RE = re.compile(r"^(who|what) (is|was|are) (the )?(current |new |present )?(ceo|president|prime minister|owner|coach|head coach|"
                     r"founder|mayor|governor|leader|chair(man)?|king|queen|pope|champion|world record)\b")
PERSONAL_RE = re.compile(r"\b(i|i'm|i've|me|my|mine|we|our|us)\b")


_CREATIVE = re.compile(r"^(?:please\s+)?(?:(?:draw|paint|illustrate)\b|(?:write|compose|draft|invent|create|generate)\s+"
                       r"(?:(?:me|a|an|the|short|new|brief)\s+){0,3}(?:poem|story|haiku|song|fiction|joke)\b)", re.I)


def historical_weather_route(q):
    """Choose public weather or private Recall before generic past-tense routing."""
    s = re.sub(r"^i (?:was wondering|wonder|want to know|would like to know)\s+", "", q.strip().lower())
    if not re.search(r"\b(was|were|did|had|yesterday|ago|earlier today|last (night|week|weekend|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", s):
        return None
    if (not re.search(r"\b(weather|forecast|temperatures?|precipitation|rain(fall|ed|ing|y)?|snow(fall|ed|ing|y)?|humidity|wind (speed|chill)|how (hot|cold|warm|windy)|was it (hot|cold|warm|windy|sunny|cloudy))\b", s)
            or _CREATIVE.match(s) or re.search(r"\b(revenue|sales|earnings|financial|election|economic) forecasts?\b|\brain check\b|\bcold (brew|call|case)\b", s)):
        return None
    if re.search(r"\b(i|we|my|our|mine|ours|screen(?:shot)?s?|photos?|videos?|clipboard|calendar|inbox|emails?|messages?|browsing history|thermostat|thermometer|sensor|oven|fridge|cpu|gpu|body temperature|room temperature|weather (app|widget))\b", s):
        return "recall"
    if re.search(r"\b(scores?|scoreline|won|win|lost|lose|beat|goals?|touchdowns?)\b", s):
        return None
    return "weather"


def live_public_kind(q):
    """Recognize unambiguous source-dependent questions without a feed, cache or preference read."""
    s = q.strip().lower()
    if _CREATIVE.match(s) or re.search(r"\b(?:my (?:screen|history|files?|notes)|(?:did|was) i|i saw)\b", s):
        return None
    history = historical_weather_route(q)
    if history:
        return "weather" if history == "weather" else None
    fact = fact_question(s)
    if fact and fact["say"] not in ("founder", "population"):
        return "web"
    if WEATHER_RE.search(s) and (WEATHER_PERIOD_RE.search(s) or weather_place(q)
                                 or re.fullmatch(r"(?:(?:what(?:'s| is) )?(?:the )?)?(?:local )?(?:weather|forecast)[?!. ]*", s)):
        return "weather"
    if MARKET_RE.search(s) and re.search(r"\b(?:price|quote|trading at|today|current|right now)\b", s):
        return "markets"
    if re.search(r"\b(?:today'?s? (?:news|headlines)|latest (?:news|headlines)|breaking news)\b", s):
        return "news"
    return None


def classify(q: str, explicit: bool = False) -> str | None:
    """Which live source fits ('sports', 'weather', 'news', 'markets', 'web'), or None = no need to go online."""
    if _CREATIVE.match(q.strip()) and not explicit and not EXPLICIT_RE.search(q.lower()):
        return None
    history = historical_weather_route(q)
    q = personalize(q) if not history else q
    s = q.lower().strip()
    routes = spec().get("route_extra") or {}
    for p in routes.get("offline", []):  # learned: questions that must never go online
        try:
            if re.search(p, s):
                return None
        except re.error:
            pass
    if history:
        return "weather" if history == "weather" else None

    def is_weather():
        return (WEATHER_RE.search(s) or any(_safe_search(p, s) for p in kind_words("weather"))) and \
            not re.search(r"\b(hot dog|cold (call|brew|feet|case)|heat (maps?|sinks?|pumps?)|rain ?(check|man)|climates?)\b", s)

    def is_markets():
        return MARKET_RE.search(q if "$" in q else s) or _fx_like(s) or any(_safe_search(p, s) for p in kind_words("markets"))

    def is_sports():
        try:
            if find_teams(q) or (any(re.search(p, s) for p, _ in LEAGUE_WORDS) and (SCORES_WORDS.search(s) or SPORTY.search(s))):
                return True
            # a player's stats: sports() finds the player (and falls back to the web if it can't)
            return bool(re.search(r"\bhow many (points|rebounds|assists|yards|touchdowns|tds|goals|saves|hits|home runs|strikeouts)\b|"
                                  r"\b(stat ?line|box ?score)\b", s)) and not PERSONAL_RE.search(s)
        except Exception as e:
            log.warning("teams: %s", e)
            return False

    def is_news():
        return NEWS_RE.search(s) or any(_safe_search(p, s) for p in kind_words("news"))
    checks = {"weather": is_weather, "markets": is_markets, "sports": is_sports, "news": is_news}
    order = [k for k in (spec().get("route_order") or []) if k in checks]  # learned priority (SIM: set_route_order)
    for k in order + [k for k in ("weather", "markets", "sports", "news") if k not in order]:
        if checks[k]():
            return k
    if explicit or EXPLICIT_RE.search(s) or RESEARCH_RE.search(s):
        return "web"
    if (LIVE_RE.search(s) or FACT_RE.search(s) or fact_question(s)) and not PERSONAL_RE.search(s):
        return "web"
    for p in routes.get("web", []):  # learned: more questions that need fresh information
        try:
            if re.search(p, s) and not PERSONAL_RE.search(s):
                return "web"
        except re.error:
            pass
    return None


WEATHER_PERIOD = (r"day after tomorrow|today|tomorrow|yesterday|this weekend|this week|"
                  r"(?:(?:last|next) )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|\d{4}-\d{2}-\d{2}")
WEATHER_PERIOD_RE = re.compile(rf"\b(?:{WEATHER_PERIOD})\b", re.I)
WEATHER_FOLLOWUP_RE = re.compile(
    rf"\s*(?:(?:and|but)\s+)?(?:(?:what|how)\s+about\s+)?"
    rf"(?:(?P<day>{WEATHER_PERIOD})(?:\s+(?P<place>in\s+[^?!]+?))?|(?P<place_only>in\s+[^?!]+?))"
    r"(?:\s+instead)?[?!.]*\s*", re.I)
SPORTS_RECORD_FOLLOWUP_RE = re.compile(r"\s*(?:and\s+)?(?:what(?:'s| is)\s+)?(?:their|its|the)\s+record[?!.]*\s*", re.I)


def weather_followup(weather, q, prev):
    new_place = weather["place"] or weather["place_only"]
    place = weather_place(new_place or prev)
    if new_place and not place:
        return q
    period = WEATHER_PERIOD_RE.search(q) or WEATHER_PERIOD_RE.search(prev)
    when = period[0].lower() if period else "today"
    # Carry only recognized weather detail; the new turn may replace the day or city.
    precip = re.search(r"\b(?:will it|is it going to) (rain|snow)\b", prev, re.I)
    topic = f"will it {precip[1].lower()}" if precip else "weather"
    if not precip and re.search(r"\bumbrella\b", prev, re.I):
        topic = "will I need an umbrella"
    return f"{topic} {when} in {place}" if place else f"{topic} {when}"


def followup_query(q: str, prev: str) -> str:
    """Resolve short, recognized follow-ups using the immediately preceding web question."""
    if not prev:
        return q
    weather = WEATHER_FOLLOWUP_RE.fullmatch(q)
    record = SPORTS_RECORD_FOLLOWUP_RE.fullmatch(q)
    if not (weather or record) or len(q.split()) > int(spec().get("followup_words", 7)):
        return q

    kind = classify(prev)
    if weather and kind == "weather":
        return weather_followup(weather, q, prev)
    if record and kind == "sports":
        return f"{prev} {q}"
    return q


FOLLOWUP_RE = re.compile(r"^\s*(and|but|or|so|also|what about|how about|same for|and what about)\b|"
                         r"\b(it|its|it's|they|them|their|theirs|that one|this one|one|ones|those|these|that|he|she|his|her|him|there)\b", re.I)


def is_followup(q: str) -> bool:
    """Short and leaning on what came before ('how much does one cost?', 'and in Denver?', 'when did he start?')."""
    return len(q.split()) <= 12 and bool(FOLLOWUP_RE.search(q)) and not fact_question(q)


def standalone(q: str, history: list, llm) -> str:
    """Rewrite a follow-up using only the preceding turn. Falls back to q."""
    previous = next((i for i in range(len(history) - 1, -1, -1) if history[i].get("role") == "user"), None)
    if previous is None:
        return q

    turns = []
    for m in history[previous:]:
        c = m.get("content")
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text") if isinstance(c, list) else str(c or "")
        if c.strip():
            turns.append(f"{'User' if m.get('role') == 'user' else 'Assistant'}: {c.strip()[:300]}")
    if not turns:
        return q
    try:
        out = llm("Conversation so far:\n" + "\n".join(turns) + f"\n\nNew question: {q}\n\n"
                  "Rewrite the new question so it makes sense on its own as a web search, replacing words like it, they, one, "
                  "that with what they refer to. Keep it a short, natural question (not keywords). Add nothing personal about the "
                  "user. If it already makes sense alone, repeat it unchanged. Reply with only the rewritten question.")
    except Exception:
        return q
    out = re.sub(r"^\W*(rewritten question:|question:)\s*", "", (out or "").strip().splitlines()[0] if out and out.strip() else "", flags=re.I)
    out = out.strip(" \"'")
    return out if 3 <= len(out) <= 160 else q


def _fx_like(s: str) -> bool:
    names = "|".join(sorted(map(re.escape, CURRENCIES), key=len, reverse=True))
    return bool(re.search(rf"\b({names})\s+(to|in|into)\s+({names})\b", s))


def lookup(q: str, prefs: dict | None = None, deep: bool = False, explicit: bool = False, llm=None) -> dict | None:
    """Everything a web answer needs: {'kind', 'cards', 'sources', 'context', 'need', 'ms'}; None if not a web question."""
    prefs = prefs or {}
    if shieldpolicy.enabled():
        if explicit or deep or EXPLICIT_RE.search(q) or RESEARCH_RE.search(q):
            raise PrivacyError("Capy Shield blocks web searches.")
        return None
    guard(q)
    kind = classify(q, explicit or deep)
    if not kind:
        return None
    if kind in ("sports", "weather"):  # "my team" / "at home" -> your teams / city (local only: league feeds, a forecast city)
        q = personalize(q, prefs if prefs.get("web_teams") or prefs.get("web_home_city") else None)
    t0 = time.perf_counter()
    out = {"kind": kind, "cards": [], "sources": [], "context": "", "need": None}
    try:
        r = None
        if kind == "sports":
            r = sports(q)
            if not r and (SPORTY.search(q.lower()) or PERSONAL_RE.search(q.lower())):
                r = {"need": "I couldn't verify that game or team from the sports feed.", "reason": "absent_evidence"}
            if r and not r.get("need") and re.search(r"\b(why|who scored|top scorer|stats|injur\w*|trade[ds]?|how did .* play|highlights|recap)\b", q.lower()):
                g = gather(q, brave_key=prefs.get("web_brave_key", ""))  # the box score says what; the web says why
                r["context_extra"], r["sources"] = g["context"], g["sources"]
        elif kind == "weather":
            r = weather(q, prefs.get("web_home_city", ""), prefs.get("web_units", "us"))
        elif kind == "news":
            r = news(q)
        elif kind == "markets":
            r = markets(q)
        if r:
            out["cards"], out["need"] = r.get("cards", []), r.get("need")
            out["answer"] = "" if r.get("context_extra") else r.get("answer", "")  # "why did they lose" still needs the AI
            out.update({k: r[k] for k in ("team", "event", "reason") if k in r})
            out["intent"] = r.get("intent")
            out["facts"] = {k: v for k, v in (r.get("facts") or {}).items() if v not in (None, "")}
            if kind in ("weather", "markets") and not spec().get("instant", {}).get(kind, True):
                out["answer"] = ""
            out["sources"] = r.get("sources", [])
            out["context"] = (r.get("text", "") + ("\n\nWeb results:\n" + r["context_extra"] if r.get("context_extra") else "")).strip()
        if (not r or (not out["context"] and not out["need"])) and not deep and kind == "web":
            try:  # "who is the ceo of…", "population of…": a structured, current answer beats news snippets
                f = wikidata_fact(q)
            except requests.RequestException:
                f = None
            if f:
                out.update(kind="web", answer=f["answer"], context=f["context"], sources=f["sources"], facts=f["facts"],
                           intent="fact")
                r = {"context": f["context"]}
        if not r or (not out["context"] and not out["need"]):
            out["kind"] = "web"
            qs = None
            if deep and llm:
                qs = research_queries(q, llm)
            g = gather(q, deep=deep, queries=qs, brave_key=prefs.get("web_brave_key", ""))
            out["sources"], out["context"], out["read"] = g["sources"], g["context"], g["read"]
    except PrivacyError:
        raise
    except requests.RequestException as e:
        log.warning("web lookup: %s", type(e).__name__)
        out["need"] = "I couldn't reach the web just now (no connection, or the source didn't answer)."
    out["ms"] = round(1000 * (time.perf_counter() - t0))
    log.info("web %s: %d card(s), %d source(s), %d chars in %d ms", out["kind"], len(out["cards"]), len(out["sources"]),
             len(out["context"]), out["ms"])
    return out


@dataclass
class GroundedRequest:
    query: str
    detail: str = ""
    time: str = ""
    scope: str = "public"
    entity: str = ""
    prior: dict = field(default_factory=dict, repr=False)
    prior_token: str = field(default="", repr=False)


# Only an opaque handle crosses the UI boundary. The client cannot supply an event, a record or a search term.
def prior_turn(token):
    if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token):
        with _turn_lock:
            return STORE.get("turn:" + token, 1800) or {}
    return {}


_turn_lock = threading.Lock()
_RECORD = re.compile(r"\b(record|win[- ]loss)\b", re.I)
_PAST = re.compile(r"\b(after(?:wards?)?|following|then|at that (?:point|time)|before|as of|was|were|last|yesterday|(?:19|20)\d\d|on \d+)\b", re.I)
_REFERRED_RECORD = re.compile(r"^(?:and |but )?(?:what(?:'s| is| was) |how about )?(?:their|its|the) "
                              r"(?:(?:current|season|overall|win-loss) )?record\b(?=\s*(?:[?!.]*$|after\w*\b|before\b|as of\b|at\b|then\b|now\b|today\b|currently\b|right now\b|last\b|in\b|on\b|against\b))", re.I)
_FINAL_SCORE = re.compile(r"^(?:and |what(?:'s| was| is) |what about )?(?:their |the )?(?:final score|scoreline)[?!. ]*$", re.I)
_DETAIL = re.compile(r"^(?:and |what about |how about )?(?:their |the )?(?:tally|win[- ]loss tally|final score|scoreline)"
                     r"(?: (?:then|afterward[s]?|now))?[?!. ]*$", re.I)


_TENURE_FOLLOWUP = re.compile(r"(?:and\s+)?when did (?:he|she|they) (?:start|take office|take over|start (?:the|that) job)[?!. ]*", re.I)


def public_followup(q):
    return bool(_TENURE_FOLLOWUP.fullmatch(q.strip()) or _REFERRED_RECORD.match(q) or _FINAL_SCORE.fullmatch(q) or _DETAIL.fullmatch(q) or WEATHER_FOLLOWUP_RE.fullmatch(q))


def resolve_request(q, token=None, scope="public"):
    prior = prior_turn(token) if scope == "public" else {}
    req = GroundedRequest(q.strip()[:1000], scope=scope)
    if scope != "public":
        return req
    if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token) and _TENURE_FOLLOWUP.fullmatch(req.query):
        req.detail = "tenure_start"
        if prior.get("kind") == "office":
            req.prior = prior
            req.prior_token = token
        return req
    if WEATHER_FOLLOWUP_RE.fullmatch(q) and prior.get("kind") == "weather":
        req.prior = prior
        req.query = weather_followup(WEATHER_FOLLOWUP_RE.fullmatch(q), q, prior["q"])
    if _REFERRED_RECORD.match(q) or (_DETAIL.fullmatch(q) and _RECORD.search(q)):
        req.detail = "record"
        req.time = "after_event" if _PAST.search(q) else "current"
    if _REFERRED_RECORD.match(q) or _DETAIL.fullmatch(q) or _FINAL_SCORE.fullmatch(q):
        if prior.get("kind") == "sports":
            req.prior = prior
            req.entity = (prior.get("team") or {}).get("name", "")
        if _FINAL_SCORE.fullmatch(q):
            req.detail, req.time = "score", "after_event"
        elif _DETAIL.fullmatch(q) and _RECORD.search(q):
            # "Win-loss tally" names the statistic. Plain "tally" still needs clarification.
            req.detail = "record"
            req.query = "their record afterward?" if req.time == "after_event" else "their current record?"
        elif _DETAIL.fullmatch(q):
            req.detail = "resolve"
    return req


def _ground_result(answer="", need="", reason="", **data):
    return {"kind": "sports", "cards": [], "sources": [], "context": answer, "need": need,
            "answer": answer, "reason": reason, **data}


def _record_answer(req):
    prior = req.prior
    team = prior.get("team")
    if not team:
        return _ground_result(need="Which team and game did you mean?", reason="ambiguous_identity")
    game = prior.get("event")
    if req.time == "current":
        if not re.fullmatch(r"(?:and |but )?(?:what(?:'s| is) |how about )?(?:their|its|the) (?:current |season |overall )?record(?: now| today| currently| right now)?[?!. ]*", req.query, re.I):
            return _ground_result(need="Which team and season should I check?", reason="ambiguous_identity")
        record = team_info(team).get("record")
        if record and re.fullmatch(r"\d+(?:-\d+){1,2}", str(record)):
            return _ground_result(f"{team['name']}'s current season record is {record} (ESPN).", team=team,
                                  event=game, intent="record", record=record)
        return _ground_result(need="ESPN didn't supply a current overall record.", reason="absent_evidence")
    if not verified_score(game, team) or game["state"] != "post":
        return _ground_result(need="I need a verified final game to check their record afterward.", reason="absent_evidence")
    # An explicit date, opponent or different event must not inherit the old event.
    if not re.fullmatch(r"(?:and |but )?(?:what(?:'s| is| was) )?(?:their|its|the) (?:season )?record"
                        r"(?: afterward[s]?| then| after (?:it|that|the game|that game)| at that (?:point|time))?[?!. ]*",
                        req.query, re.I):
        return _ground_result(need="Which game or date should I check?", reason="ambiguous_identity")
    side, _ = _sides(game, team["id"])
    # A dated ESPN listing can show standings from after a subsequent game.
    record = side.get("postgame_record")
    if not record and not side.get("record"):
        try:
            # Exactly one dated scoreboard request. Never substitute the nearest game or current team standings.
            matches = [g for g in scoreboard(team["league"], _local(game["date"]))
                       if g.get("id") == game["id"] and g.get("date") == game["date"] and
                       verified_score(g, team) and g["state"] == "post" and
                       all(g[k]["id"] == game[k]["id"] and g[k]["score"] == game[k]["score"] for k in ("home", "away"))]
            if len(matches) == 1:
                record = _sides(matches[0], team["id"])[0].get("postgame_record")
        except (requests.RequestException, KeyError, ValueError, TypeError):
            pass
    date = _local(game["date"]).date().isoformat()
    if not record or not re.fullmatch(r"\d+(?:-\d+){1,2}", str(record)):
        return _ground_result(need=f"I found the final game on {date}, but couldn't verify {team['name']}'s record afterward.",
                              reason="absent_evidence", team=team, event=game)
    return _ground_result(f"After the {date} game, {team['name']}'s record was {record} (ESPN game record).",
                          team=team, event=game, intent="record")


def grounded_lookup(req, prefs, *, explicit=False, deep=False, decide=None, llm=None):
    if req.scope != "public":
        return None
    kind = live_public_kind(req.query)
    if shieldpolicy.enabled():
        if kind or explicit or deep or req.detail or EXPLICIT_RE.search(req.query) or RESEARCH_RE.search(req.query):
            return _ground_result(need="Capy Shield blocks web searches, so I can't verify that answer.",
                                  kind=kind or "web", reason="source_disabled", outcome="source_disabled", work=[], ms=0)
        return None
    started = time.monotonic()
    guard(req.query)
    if not explicit and not prefs.get("web_auto", True):
        if kind or req.detail or req.prior or (SPORTY.search(req.query.lower()) and not _CREATIVE.match(req.query)):
            return _ground_result(need="Web answers are off, so I can't verify that fact.", kind=kind or "web",
                                  reason="source_disabled", outcome="source_disabled", work=[], ms=0)
        return None
    work = []
    if req.detail == "tenure_start":
        facts = req.prior.get("facts", {})
        who, since = facts.get("who"), facts.get("since")
        if not who:
            info = _ground_result(need="Which person and position did you mean?", reason="ambiguous_identity", kind="web")
        elif not since:
            info = _ground_result(need=f"The cited source doesn't give a verified start date for {who}'s current term.",
                                  reason="absent_evidence", kind="web")
        else:
            info = _ground_result(f"{who}'s current term as {facts['role']} of {facts['entity']} began in {since}. [1]",
                                  kind="web", sources=req.prior["sources"], facts=facts, intent="fact")
    elif req.detail == "score":
        game = req.prior.get("event")
        if verified_score(game, req.prior.get("team")) and game["state"] == "post":
            info = _ground_result(game_line(game), team=req.prior["team"], event=game, intent="score")
        else:
            info = _ground_result(need="Which final game should I check?", reason="absent_evidence")
    elif req.detail == "resolve":
        choice = decide(req.query, ["final score", "current record", "record after that game", "clarify"], work) if decide and req.entity else None
        if (choice == "final score" and (req.prior.get("event") or {}).get("state") == "post"
                and verified_score(req.prior.get("event"), req.prior.get("team"))):
            game = req.prior["event"]
            info = _ground_result(game_line(game), team=req.prior["team"], event=game, intent="score")
        elif choice in ("current record", "record after that game") and not (
                (_PAST.search(req.query) and choice == "current record") or ("now" in req.query.lower() and choice != "current record")):
            req.time = "current" if choice == "current record" else "after_event"
            req.query = "their record afterward?" if req.time == "after_event" else "their current record?"
            info = _record_answer(req)
        else:
            info = _ground_result(need="Do you mean the final score, their record after the game, or their current record?",
                                  reason="invalid_arguments" if work and choice is None else "ambiguous_identity")
    elif req.detail == "record":
        info = _record_answer(req)
    else:
        info = lookup(req.query, prefs, deep=deep, explicit=explicit, llm=llm)
    if not info:
        return None
    if not info.get("answer") and not info.get("need") and not info.get("context"):
        info["need"] = "I couldn't find source evidence for that question."
    info["ms"] = round((time.monotonic() - started) * 1000)
    info["work"] = work
    info["outcome"] = info.get("reason") or ("absent_evidence" if info.get("need") else "direct" if info.get("answer") else "synthesis")
    if req.prior_token:
        # Repeating a question about this evidence must not renew its original lifetime.
        info["turn"] = req.prior_token
        return info
    turn = None
    if info.get("intent") == "fact" and info.get("facts", {}).get("who") and info["facts"].get("role") not in ("founder", "owner"):
        turn = {"kind": "office", "facts": info["facts"], "sources": info["sources"]}
    elif info["kind"] in ("sports", "weather"):
        turn = {"kind": info["kind"], "q": req.query, "team": info.get("team"), "event": info.get("event")}
    if turn:
        token = secrets.token_hex(16)
        with _turn_lock:
            STORE.put("turn:" + token, turn)
        info["turn"] = token
    return info


def research_queries(q: str, llm) -> list[str]:
    try:
        raw = llm("Write 3 different web search queries (short keyword style) that together would answer the question below. "
                  "Reply with only a JSON list of strings.\n\nQuestion: " + q)
        qs = json.loads(re.search(r"\[.*\]", raw, re.S).group(0))
        qs = [str(x)[:120] for x in qs if isinstance(x, str)][:3]
        return list(dict.fromkeys([q] + qs))
    except Exception:
        return [q]


def system_prompt(q: str, info: dict, voice: bool = False, deep: bool = False) -> str:
    now = datetime.now()
    has_card = bool(info.get("cards"))
    s = (f"You are Capy, the calm, helpful capybara assistant in Capy Space, answering with the supplied source material. "
         f"It is {now:%A %B %d, %Y}, "
         f"{now:%I:%M %p}".replace(" 0", " ") + " local time.\n"
         "Use ONLY the information below for anything that changes over time (scores, news, prices, weather, dates, who holds a job). "
         "If it doesn't answer the question, say what you did find and that you couldn't confirm the rest. Never invent numbers.\n"
         "Start straight with the substance: no greeting, no introducing yourself, no 'here is what I found'.\n")
    if voice:
        s += (f"This will be spoken: at most {int(spec().get('voice_max_words', 45))} words in one to three short sentences, "
              "no lists, no citations, no URLs, say numbers naturally.\n")
    elif has_card and info["kind"] == "news":
        s += ("The user already sees the list of headlines. Give a two or three sentence overview of the main stories in plain "
              "prose (no bullet list, no markdown), citing like [2].\n")
    elif has_card and info["kind"] in ("sports", "weather", "markets"):
        s += ("The user already sees a live card with the full numbers, so answer in one or two sentences with the key fact "
              "(who won and the score, or the temperature and what to expect); don't repeat the whole table.\n")
    elif deep:
        s += ("Write a thorough, well-organized answer with short headings or bullets where useful, comparing sources when they "
              "disagree. Cite sources inline like [2] after the facts they support.\n")
    else:
        s += ("Lead with the direct answer in the first sentence. Be concise: two to four sentences in plain prose (a few '- ' lines "
              "only if the user asked for a list). Cite sources inline like [1] after the facts they support.\n")
    rules = (spec().get("prompt_rules") or {})
    extra = [r for r in (rules.get("all") or []) + (rules.get(info.get("kind", "")) or []) + ((rules.get("voice") or []) if voice else [])
             if isinstance(r, str)]
    if info.get("intent") and info["intent"] != "summary":
        s += f"The user is asking specifically about: {info['intent']}. Answer that detail first and exactly.\n"
    if extra:
        s += "".join(f"- {r}\n" for r in extra[:12])
    return s + "\n=== Information ===\n" + (info.get("context") or "(nothing found)")


# --------------------------------------------------------------------------- the "Do it for me" agent's web tools (reading only)

def agent_search(q: str, prefs: dict) -> str:
    try:
        info = lookup(q, prefs, explicit=True)
    except PrivacyError as e:
        return str(e)
    if not info:
        return "nothing found"
    src = "\n".join(f"[{s.get('n', i)}] {s['title']} - {s['url']}" for i, s in enumerate(info.get("sources", [])[:8], 1))
    return (info.get("need") or "") + (info.get("context") or "")[:3200] + ("\n\nSources:\n" + src if src else "")


def agent_read(url: str) -> str:
    if shieldpolicy.enabled():
        return "Capy Shield blocks reading web pages."
    if not re.match(r"^https?://", str(url)):
        return "only http(s) pages can be read"
    import agent
    why = agent._bad_url(str(url))
    if why:
        return why
    try:
        p = read(url, 6)
    except requests.RequestException as e:
        return f"couldn't load the page: {e}"
    return f"{p['title']}\n{p['text'][:3500]}" if p else "that page has no readable text (it may need a browser or be a PDF/video)"


# --------------------------------------------------------------------------- background: keep followed things fresh

def keep_fresh(get_prefs, stop: threading.Event):
    """Warm the team list and connections, then refresh followed teams' games and news topics so answers come from disk."""
    if stop.wait(20):
        return
    try:
        if not shieldpolicy.enabled():
            team_index()
        STORE.prune()
    except Exception as e:
        log.info("web warm-up: %s", e)
    while not stop.is_set():
        p = get_prefs() or {}
        live = False
        if not shieldpolicy.enabled() and p.get("web_auto", True):
            for name in (p.get("web_teams") or [])[:8]:
                try:
                    cands = find_teams(f"{name} game")
                    if cands:
                        g = team_games(_closest(cands[0], None))
                        live = live or "live" in g or ("next" in g and _local(g["next"]["date"]) < datetime.now().astimezone() + timedelta(minutes=30))
                except Exception as e:
                    log.info("follow %s: %s", name, e)
            for topic in (p.get("web_topics") or [])[:6]:
                try:
                    news(f"{topic} news")
                except Exception as e:
                    log.info("topic %s: %s", topic, e)
        stop.wait(90 if live else 480)
