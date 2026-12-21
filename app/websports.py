"""Sports for websearch: ESPN's public JSON feeds (scores, schedules, records, box scores, players).

This file is part of the websearch module (see moduleparts). Names shared with websearch are read through ``web``,
the websearch module that loaded this file, so a patch or assignment on websearch reaches every caller, as when this
was one file. That includes this file's own functions, classes and the EMBED/PREFS hooks; its constants are used
directly.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta

import moduleparts
import shieldpolicy

web = moduleparts.owner(__name__)
log = logging.getLogger("web")
__all__ = ["ESPN", "LEAGUES", "LEAGUE_WORDS", "SCORES_WORDS", "SOCCER", "SPORTY", "STAT_WORDS", "TEAM_LEAGUES",
           "WEATHER_INTENTS", "_PH", "_closest", "_day_phrase", "_game", "_live_line", "_next_line", "_nm",
           "_player_in", "_player_line", "_result_line", "_safe_search", "_sides", "_sports_answer", "_teams_lock",
           "_vs", "_when_phrase", "dated_score_evidence", "find_teams", "game_box", "game_facts", "game_line",
           "kind_words", "live_games", "player_search", "render", "scoreboard", "sports", "sports_answer",
           "sports_facts", "sports_intent", "scheduled_game", "team_games", "team_index", "team_info", "templated", "verified_score",
           "weather_intent"]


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
    k = web.Store.key("team-index-v2")
    idx = web.STORE.get(k, 7 * 86400, disk=True)
    if idx:
        return idx
    with _teams_lock:
        idx = web.STORE.get(k, 7 * 86400, disk=True)
        if idx:
            return idx

        def one(lg):
            sport, league, _ = LEAGUES[lg]
            try:
                j = web.fetch(f"{ESPN}/{sport}/{league}/teams", timeout=6)
                return lg, [t["team"] for t in j["sports"][0]["leagues"][0]["teams"]]
            except Exception as e:
                log.warning("teams %s: %s", lg, e)
                return lg, []
        idx = {}
        for lg, teams in web.POOL.map(one, TEAM_LEAGUES):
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
            web.STORE.put(k, idx, disk=True)
        return idx


def kind_words(kind: str) -> list[str]:
    """Extra words SIM learned for a kind of question (harness spec: kind_words)."""
    return list((web.spec().get("kind_words") or {}).get(kind, [])) + (web.spec().get("sports_context", []) if kind == "sports" else [])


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
    for tpl in ((web.spec().get("answer_templates") or {}).get(kind) or {}).get(intent, []):
        out = web.render(tpl, facts)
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
    for it in web.spec().get("weather_intents") or WEATHER_INTENTS:
        if web._safe_search(it.get("pattern", "(?!)"), s):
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
    idx = web.team_index()
    found, used = [], []
    for alias in sorted(idx, key=len, reverse=True):
        i = s.find(f" {alias} ")
        if i < 0 or any(a <= i < b for a, b in used):
            continue
        multi = " " in alias
        sporty = SPORTY.search(s) or re.search(r"\bhow (did|are|is|were)\b.*\b(do|doing|play|look)\b", s) or \
            any(web._safe_search(p, s) for p in web.kind_words("sports"))  # words SIM learned mean "sports"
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
        day = web._when(g["date"]).rsplit(" ", 2)[0]
        return f"Final ({day}): {a.get('full')} {a.get('score')}, {h.get('full')} {h.get('score')}{res}"
    if g["state"] == "in":
        return f"LIVE now ({g['detail']}): {a.get('full')} {a.get('score')}, {h.get('full')} {h.get('score')}"
    return f"Upcoming {web._when(g['date'])}: {a.get('full')} at {h.get('full')}" + (f" (TV: {g['tv']})" if g["tv"] else "")


def scoreboard(league: str, day: datetime | None = None) -> list[dict]:
    sport, lg, _ = LEAGUES[league]
    params = {"dates": day.strftime("%Y%m%d")} if day else None
    j = web.fetch(f"{ESPN}/{sport}/{lg}/scoreboard", params, ttl=web._ttl("scoreboard", 20), timeout=4)
    return [web._game(e, league) for e in j.get("events", [])]


def dated_score_evidence(query, teams, date):
    """Fetch a dated scoreboard only for a uniquely resolved pair of teams."""
    shieldpolicy.require_unprotected()
    web.guard(query)
    day = datetime.strptime(date, "%Y-%m-%d")
    index = web.team_index()
    left, right = (index.get(name.casefold(), []) for name in teams)
    pairs = {(a["league"], str(a["id"]), str(b["id"])) for a in left for b in right
             if a["league"] == b["league"] and a["id"] != b["id"]}
    if len(pairs) != 1:
        return {"cards": []}
    league, first, second = pairs.pop()
    games = []
    for game in web.scoreboard(league, day):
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
    ttl = web._ttl("schedule", 300)
    futs = [web.POOL.submit(web.fetch, url, None, ttl, True, None, 4), web.POOL.submit(web.scoreboard, team["league"])]
    if sport == "soccer":
        futs.append(web.POOL.submit(web.fetch, url, {"fixture": "true"}, ttl, True, None, 4))
    events = []
    for f in futs[:1] + futs[2:]:
        try:
            events += [web._game(e, team["league"]) for e in f.result().get("events", [])]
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
    nxt = [g for g in games if g["state"] == "pre" and web._local(g["date"]) > datetime.now().astimezone() - timedelta(hours=4)]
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
        g = web.team_games(c)
        times = [abs((web._local(x["date"]) - datetime.now().astimezone()).total_seconds()) for x in g.values() if x.get("date")]
        return min(times) if times else 1e17
    for c, s in zip(cands, web.POOL.map(score, cands)):
        if s < gap:
            best, gap = c, s
    return best


def _day_phrase(iso: str) -> str:
    d = web._local(iso)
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
    for it in web.spec().get("sports_intents", []):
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
        j = web.fetch(f"{ESPN}/{sport}/{lg}/teams/{team['id']}", ttl=web._ttl("team", 600), timeout=4)["team"]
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
    ttl = web._ttl("summary_live", 30) if game["state"] == "in" else web._ttl("summary_final", 3600)
    try:
        j = web.fetch(f"{ESPN}/{sport}/{lg}/summary", {"event": game["id"]}, ttl=ttl, timeout=5)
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
    drop = web.STOP | {"many", "points", "point", "rebounds", "assists", "yards", "touchdowns", "goals", "score", "scored", "stats",
                   "game", "games", "night", "last", "tonight", "yesterday", "have", "has", "had", "put", "up", "against", "vs",
                   "season", "average", "averaging", "throw", "threw", "run", "ran", "catch", "caught", "box", "line", "statline"}
    name = " ".join(w for w in s.split() if w not in drop and not w.isdigit())
    if len(name) < 3:
        return None
    try:
        j = web.fetch("https://site.web.api.espn.com/apis/common/v3/search", {"query": name, "limit": 3, "type": "player"},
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
    when = web._when(iso).replace("Today", "today at").replace("Tomorrow", "tomorrow at")
    if not when.startswith(("today", "tomorrow")):
        when = when.rsplit(" ", 2)[0] + " at " + " ".join(when.rsplit(" ", 2)[1:])
    return when


def _result_line(t: dict, x: dict, asks_win: bool) -> str:
    us, them = web._sides(x, t["id"])
    a, b = us.get("score"), them.get("score")
    tie = us.get("winner") is None and them.get("winner") is None and a == b
    verb = "tied" if tie else "beat" if us.get("winner") else "lost to"
    lead = ("" if tie else "Yes, " if us.get("winner") else "No, ") if asks_win else ""
    return f"{lead}{web._nm(t)} {verb} {web._vs(t, them)} {a}–{b} {web._day_phrase(x['date'])}."


def _live_line(t: dict, x: dict) -> str:
    us, them = web._sides(x, t["id"])
    a, b = us.get("score") or "0", them.get("score") or "0"
    fa, fb = float(a or 0), float(b or 0)
    state = "leading" if fa > fb else "trailing" if fa < fb else "tied with"
    return f"{web._nm(t)} are {state} {web._vs(t, them)} {a}–{b} right now ({x['detail']})."


def _next_line(t: dict, x: dict, lead: str = "Next: ") -> str:
    us, them = web._sides(x, t["id"])
    where = "vs" if (x["home"] or {}).get("id") == t["id"] else "at"
    return f"{lead}{web._nm(t)} {'host' if where == 'vs' else 'play at'} {web._vs(t, them)} {web._when_phrase(x['date'])}" + (
        f" on {x['tv']}" if x.get("tv") else "") + "."


def _player_line(name: str, p: dict, game_desc: str) -> str:
    parts = []
    for grp, stats in p["lines"][:3]:
        keep = [(k, v) for k, v in stats if k not in ("+/-", "PF", "OREB", "DREB", "TO", "AVG", "QBR", "RTG", "LONG")][:7]
        parts.append((f"{grp}: " if grp and len(p["lines"]) > 1 else "") + ", ".join(f"{v} {k}" for k, v in keep))
    return f"{name}: " + "; ".join(parts) + f" {game_desc}."


def sports_answer(q: str, intent: dict, results: list, focus: dict | None, info: dict, box: dict, player: str | None) -> str:
    """A ready-made sentence that answers exactly the detail asked; '' when only the model can answer it."""
    text = web._sports_answer(q, intent, results, focus, info, box, player)
    return text[:1].upper() + text[1:] if text else ""


def _sports_answer(q: str, intent: dict, results: list, focus: dict | None, info: dict, box: dict, player: str | None) -> str:
    name = intent.get("name")
    if intent.get("mode") == "llm" or not web.spec().get("instant", {}).get("sports", True):
        return ""
    t, g = results[0]
    # yes/no only for "did they win?", not "who won?"
    asks_win = bool(re.search(r"^\s*(did|do|have|has|are|were|was|is)\b.*\b(win|won|beat|lose|lost)\b", q.lower()))
    game = focus or g.get("live") or g.get("last")
    desc = ""
    if game:
        us, them = web._sides(game, t["id"])
        desc = (f"in the {us.get('score')}–{them.get('score')} {'win over' if us.get('winner') else 'loss to'} {web._vs(t, them)} "
                f"{web._day_phrase(game['date'])}" if game["state"] == "post" else f"in the game vs {web._vs(t, them)} ({game['detail']})")
    if player and box.get("players", {}).get(player):
        return web._player_line(player, box["players"][player], desc)
    if name == "player":  # asked about a player who isn't in that box score
        return ""
    if focus and len(results) > 1:  # "who won the Lakers Spurs game"
        if focus["state"] == "pre":
            them = web._sides(focus, t["id"])[1]
            return (f"That game hasn't been played yet: {web._nm(t)} and {web._vs(t, them)} meet {web._when_phrase(focus['date'])}"
                    + (f" on {focus['tv']}" if focus.get("tv") else "") + ".")
        if focus["state"] == "in":
            return web._live_line(t, focus)
        return web._result_line(t, focus, asks_win)
    if name == "record":
        if not info.get("record"):
            return ""
        return f"{web._nm(t)[0:1].upper()}{web._nm(t)[1:]} are {info['record']}" + (f" ({info['standing']})" if info.get("standing") else "") + "."
    if name == "tv":
        x = g.get("live") or g.get("next")
        if not x:
            return ""
        us, them = web._sides(x, t["id"])
        when = "right now" if x["state"] == "in" else web._when_phrase(x["date"])
        return (f"{web._nm(t)} vs {web._vs(t, them)} ({when}) is on {x['tv']}." if x.get("tv") else
                f"ESPN doesn't list a TV channel for {web._nm(t)} vs {web._vs(t, them)} ({when}); it's probably on a local or team network.")
    if name == "leaders":
        if not game or not box.get("leaders", {}).get(str(t["id"])):
            return ""
        ls = box["leaders"][str(t["id"])]
        asked = [x for x in ls if any(w in q.lower() for w in re.findall(r"[a-z]{4,}", (x[0] or "").lower()) if w not in ("yards", "leader"))]
        pick = asked or ls[:3]  # "who led them in rushing" -> just rushing
        return f"For {web._nm(t)} {desc}: " + "; ".join(f"{who} led in {cat.lower()} ({val})" for cat, who, val in pick) + "."
    if name == "live":
        if "live" in g:
            return web._live_line(t, g["live"])
        if "next" in g and web._local(g["next"]["date"]).date() == datetime.now().astimezone().date():
            nx = web._next_line(t, g["next"], "")
            return f"{web._nm(t)[0:1].upper()}{web._nm(t)[1:]} haven't started yet. {nx[:1].upper()}{nx[1:]}"
        return (f"{web._nm(t)[0:1].upper()}{web._nm(t)[1:]} aren't playing right now. " + (web._result_line(t, g["last"], False) if "last" in g else "")).strip()
    if name == "next":
        return web._next_line(t, g["next"], "") if "next" in g else ""
    if name in ("score", "result"):
        if "live" in g:
            return web._live_line(t, g["live"])
        today = datetime.now().astimezone().date()
        about_now = name == "score" and not re.search(r"\b(last|yesterday|last night|previous|final|won|win|beat|lost|lose)\b", q.lower())
        if about_now and "next" in g and web._local(g["next"]["date"]).date() == today:  # "what's the score" before tonight's game
            nx = web._next_line(t, g["next"], "")
            return f"{web._nm(t)[0:1].upper()}{web._nm(t)[1:]} haven't started yet. {nx[:1].upper()}{nx[1:]}"
        if about_now and "last" in g and web._local(g["last"]["date"]).date() != today:  # no game today: say so, then the last one
            return (f"No {t.get('short') or t['name']} game today. Last game: " + web._result_line(t, g["last"], False)
                    + (" " + web._next_line(t, g["next"]) if "next" in g else ""))
        return web._result_line(t, g["last"], asks_win) if "last" in g else ""
    # no particular detail: what happened last, and what's next
    out = []
    if "live" in g:
        out.append(web._live_line(t, g["live"]))
    elif "last" in g:
        out.append(web._result_line(t, g["last"], asks_win))
    if "next" in g and "live" not in g:
        out.append(web._next_line(t, g["next"]))
    text = " ".join(out)
    return text[:1].upper() + text[1:] if text else ""


def game_facts(prefix: str, t: dict, x: dict) -> dict:
    us, them = web._sides(x, t["id"])
    home = (x["home"] or {}).get("id") == t["id"]
    f = {f"{prefix}.opponent": web._vs(t, them), f"{prefix}.opponent_name": them.get("name"), f"{prefix}.where": "vs" if home else "at",
         f"{prefix}.home_away": "home" if home else "away", f"{prefix}.tv": x.get("tv") or None, f"{prefix}.detail": x.get("detail"),
         f"{prefix}.status": {"pre": "upcoming", "in": "live", "post": "final"}.get(x["state"], x["state"]),
         f"{prefix}.when": web._day_phrase(x["date"]) if x["state"] == "post" else web._when_phrase(x["date"])}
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
    f = {"team": t["name"], "team_short": t.get("short") or t["name"], "the_team": web._nm(t), "league": LEAGUES[t["league"]][2],
         "record": info.get("record"), "standing": info.get("standing") or None}
    for k in ("last", "live", "next", "next_home"):
        if k in g:
            f.update(web.game_facts(k, t, g[k]))
    if focus:
        f.update(web.game_facts("focus", t, focus))
    ls = box.get("leaders", {}).get(str(t["id"])) if box else None
    if ls:
        f["leaders.summary"] = "; ".join(f"{who} led in {cat.lower()} ({val})" for cat, who, val in ls[:3])
    if player and box.get("players", {}).get(player):
        f["player.name"], f["player.line"] = player, web._player_line(player, box["players"][player], "").rstrip(" .")
    return f


def verified_score(game, team):
    if not game or not team or game.get("conflict") or game.get("league") != team["league"] or not game.get("id") or not game.get("date"):
        return False
    try:
        started = web._local(game["date"])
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


def scheduled_game(q, team, games):
    """Only answer from a scheduled fixture for the resolved team, in the device time zone."""
    home_only = bool(re.search(r"\bhome game\b", q, re.I))
    game = games.get("next")
    if home_only and game and str((game.get("home") or {}).get("id")) != str(team["id"]):
        game = games.get("next_home")
    missing = {"need": "I couldn't verify the next scheduled game for " + team["name"] + " on ESPN.",
               "reason": "absent_evidence", "team": team}
    if (not game or game.get("state") != "pre" or game.get("conflict") or not game.get("date")
            or game.get("league") != team["league"] or re.search(r"cancel|postpon|suspend", game.get("detail") or "", re.I)):
        return missing
    try:
        start = web._local(game["date"])
    except (TypeError, ValueError):
        return missing
    now = datetime.now().astimezone()
    home, away = game.get("home") or {}, game.get("away") or {}
    if (start < now or not home.get("id") or not away.get("id") or home["id"] == away["id"]
            or str(team["id"]) not in (str(home["id"]), str(away["id"]))):
        return missing
    host = str(team["id"]) == str(home["id"])
    if home_only and not host:
        return missing
    other = away if host else home
    opponent = other.get("full") or other.get("name")
    if not opponent:
        return missing
    requested = re.search(r"\b(today|tonight|tomorrow)\b", q, re.I)
    day = now.date() + timedelta(days=int(bool(requested and requested[1].lower() == "tomorrow")))
    if requested and day != start.date():
        return dict(missing, need=f"I couldn't confirm a game {requested[1].lower()} for {team['name']}.")
    date = f"{start:%A, %b} {start.day}"
    clock = " (time TBD)" if re.search(r"\btbd\b", game.get("detail") or "", re.I) else " at " + start.strftime("%I:%M %p %Z").lstrip("0")
    answer = f"{team['name']} {'vs.' if host else 'at'} {opponent} on {date}{clock}."
    if game.get("tv"):
        answer += f" Watch on {game['tv']}."
    return {"answer": answer, "text": answer, "intent": "next", "team": team,
            "cards": [{"type": "scores", "title": team["name"], "games": [game]}]}


def sports(q: str) -> dict | None:
    s = q.lower()
    hint = next((lg for p, lg in LEAGUE_WORDS if re.search(p, s)), None)
    teams = web.find_teams(q)
    player_hit = None
    if not teams and STAT_WORDS.search(s):  # "how many points did LeBron score" - find the player's team
        player_hit = web.player_search(q)
        if player_hit:
            teams = web.find_teams(f"{player_hit['team']} game")
            hint = hint or player_hit["league"]
    if teams:
        intent = web.sports_intent(q)
        picked = []
        for candidates in teams[:2]:
            choices = {(t["league"], t["id"]): t for t in candidates if not hint or t["league"] == hint}
            if len(choices) != 1:
                names = ", ".join(t["name"] for t in list(choices.values())[:5])
                return {"need": "Which team did you mean" + (f" ({names})?" if names else "?"),
                        "reason": "ambiguous_identity"}
            picked.append(next(iter(choices.values())))
        if web._RECORD.search(q) and web._PAST.search(q):
            return {"need": "Which final game and date should I check for the record?", "reason": "absent_evidence"}
        if len(picked) == 1 and intent.get("name") == "record" and web._RECORD.search(q):
            current = web._record_answer(web.GroundedRequest("their current record?", detail="record", time="current", prior={"team": picked[0]}))
            return dict(current, text=current["answer"], facts={"team": picked[0]["name"], "record": current.get("record")})
        results = list(zip(picked, web.POOL.map(web.team_games, picked)))
        t, g = results[0]
        if len(picked) == 1 and intent.get("name") == "next" and not re.search(r"\b(?:score|result|won|win|lose)\b", s) and re.search(
                r"\b(?:next|tonight|tomorrow|today|what time|when (?:do|does))\b", q, re.I):
            return web.scheduled_game(q, t, g)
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
                    ev = web.fetch(f"{ESPN}/{sport}/{lg}/teams/{t['id']}/schedule", None, web._ttl("schedule", 300), True, None, 4)
                    meet = [web._game(e, t["league"]) for e in ev.get("events", [])]
                    meet = [x for x in meet if other in (str((x["home"] or {}).get("id")), str((x["away"] or {}).get("id")))]
                    past = [x for x in meet if x["state"] == "post"]
                    fut = [x for x in meet if x["state"] != "post"]
                    focus = (fut[0] if fut and re.search(r"\b(next|tonight|today|when|upcoming|will)\b", s) else past[-1] if past else fut[0] if fut else None)
                except Exception:
                    focus = None
        if len(picked) == 2 and not focus:
            return {"need": "I couldn't verify a game between those teams.", "reason": "absent_evidence"}
        info = web.team_info(t)  # record + standing: cached 10 min, and every template / 👎-test may need them
        game = focus or g.get("live") or g.get("last")
        if game and game.get("conflict"):
            return {"need": "The final game reports disagree. I can't confirm the result.", "reason": "conflicting_evidence"}
        if intent.get("name") in ("result", "score") and game:
            day = re.search(r"\b(yesterday|last night|today|tonight|\d{4}-\d{2}-\d{2})\b", s)
            if day:
                today = datetime.now().astimezone().date()
                target = (today - timedelta(days=1)).isoformat() if day[1] in ("yesterday", "last night") else (
                    today.isoformat() if day[1] in ("today", "tonight") else day[1])
                if not game.get("date") or web._local(game["date"]).date().isoformat() != target:
                    return {"need": "I couldn't verify a game on that date.", "reason": "absent_evidence"}
        if intent.get("name") in ("result", "score") and not web.verified_score(game, t):
            return {"need": "I couldn't verify that team's score for the game.", "reason": "failed_verifier"}
        need_box = game and game["state"] != "pre" and (intent.get("name") in ("leaders", "player", "score") or player_hit or STAT_WORDS.search(s))
        box = web.game_box(t["league"], game) if need_box else {}
        player = web._player_in(q, box.get("players", {})) if box else None
        if player_hit and not player and box:
            player = player_hit["name"] if player_hit["name"] in box.get("players", {}) else None
        lines = []
        for tt, gg in results:
            show = [gg[k] for k in ("live", "last", "next") if k in gg]
            lines.append(f"{tt['name']} ({LEAGUES[tt['league']][2]}):\n" + "\n".join("- " + web.game_line(x) for x in show) +
                         (f"\n- Next HOME game: {web.game_line(gg['next_home'])}" if "next_home" in gg else
                          "\n- The next game listed is also their next home game." if "next" in gg and (gg["next"]["home"] or {}).get("id") == tt["id"] else ""))
        if info.get("record"):
            lines.append(f"{t['name']} season record: {info['record']}" + (f", {info['standing']}" if info.get("standing") else ""))
        if focus:
            lines.append(f"The game between {picked[0]['name']} and {picked[1]['name']} that the question is about: {web.game_line(focus)}")
        if box.get("leaders"):
            for tid, ls in box["leaders"].items():
                who = next((tt["name"] for tt, _ in results if str(tt["id"]) == tid), None) or next(
                    ((x.get("full")) for x in (game["home"], game["away"]) if x and str(x.get("id")) == tid), tid)
                lines.append(f"Leaders for {who} in that game: " + "; ".join(f"{cat}: {nm} ({val})" for cat, nm, val in ls))
        if player:
            lines.append("Player line: " + web._player_line(player, box["players"][player], ""))
        elif player_hit:
            lines.append(f"{player_hit['name']} plays for {player_hit['team']}" + ("" if box else "; no box score for their latest game was found."))
        lines.append(f"The question asks about: {intent.get('name')}.")
        facts = web.sports_facts(t, g, focus, info, box, player)
        cards = []
        for tt, gg in results:
            cards += [gg[k] for k in ("live", "last", "next") if k in gg][:2]
        if focus:
            cards.insert(0, focus)
        uniq = list({x["id"]: x for x in cards}.values())
        if not uniq:
            return None
        live = [x for x in uniq if x["state"] == "in" or (x["state"] == "pre" and web._local(x["date"]) < datetime.now().astimezone() + timedelta(minutes=45))]
        return {"cards": [{"type": "scores", "title": " · ".join(tt["name"] for tt in picked), "games": uniq,
                           "live": {"league": uniq[0]["league"], "ids": [x["id"] for x in live]} if live else None}],
                "text": "Live sports data (ESPN, fetched just now):\n" + "\n".join(lines),
                "answer": "" if intent.get("mode") == "llm" or not web.spec().get("instant", {}).get("sports", True) else
                (web.templated("sports", intent.get("name"), facts) or web.sports_answer(q, intent, results, focus, info, box, player)),
                "team": t if len(picked) == 1 else None,
                "event": game if intent.get("name") in ("score", "result", "live") else None,
                "intent": intent.get("name"), "facts": facts}
    if hint and SCORES_WORDS.search(s):
        now = datetime.now()
        day = now - timedelta(days=1) if "yesterday" in s or "last night" in s else now + timedelta(days=1) if "tomorrow" in s else None
        games = web.scoreboard(hint, day)
        if not games:
            return {"cards": [], "text": f"ESPN shows no {LEAGUES[hint][2]} games {'on that day' if day else 'today'}."}
        live = [g for g in games if g["state"] == "in"]
        return {"cards": [{"type": "scores", "title": f"{LEAGUES[hint][2]} · {(day or now):%a %b %d}".replace(" 0", " "),
                           "games": games[:16], "live": {"league": hint, "ids": [g["id"] for g in live]} if live else None}],
                "text": f"{LEAGUES[hint][2]} games (ESPN, just now):\n" + "\n".join("- " + web.game_line(g) for g in games[:16])}
    return None


def live_games(league: str, ids: list[str]) -> list[dict]:
    if league not in LEAGUES:
        return []
    return [g for g in web.scoreboard(league) if g["id"] in set(map(str, ids))]
