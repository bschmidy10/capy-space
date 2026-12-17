"""ESPN scoreboards for explicit questions and scheduled league subscriptions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import http.client
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

import shieldpolicy
import nativescorefeed


_DATA = None  # Optional fixture data directory
_IDLE = 900
_LIVE = 60
_FINAL_WATCH = 15 * 60
_POLL = 10
_IDLE_POLL = 300  # no league subscribed: nothing can come due, so look rarely (configure() wakes the loop at once)
_WAKE = threading.Event()
_MAX_GAMES = 100
_MAX_CACHE = 192 * 1024
_LEAGUES = tuple(shieldpolicy._SCORE_SPORTS)
_LIVE_LEAGUES = (*_LEAGUES, *shieldpolicy._EXTRA_LIVE_SCORES)
_FINAL_STATUSES = frozenset(("STATUS_FINAL", "STATUS_FINAL_OVERTIME", "STATUS_FINAL_SHOOTOUT"))
_FAILURE = "Could not verify a fresh ESPN scoreboard."
_STORAGE_ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, RecursionError)
_SOURCE_ERRORS = _STORAGE_ERRORS + (AttributeError, http.client.HTTPException)
_LOG = logging.getLogger("scorefeed")
_LIVE_QUERIES = threading.BoundedSemaphore(2)
HISTORICAL_DAYS = 30
_RECORD = re.compile(r"[0-9]{1,3}(?:-[0-9]{1,3}){1,2}")
_SCHEMA = """CREATE TABLE IF NOT EXISTS score_pages (
    league TEXT NOT NULL REFERENCES subscriptions(league) ON DELETE CASCADE,
    source_day TEXT NOT NULL, attempt TEXT, attempted_at INTEGER, due INTEGER NOT NULL DEFAULT 0,
    fetched_at INTEGER, games TEXT, failed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(league, source_day)
)"""


def _path():
    if _DATA is not None:
        directory = Path(_DATA)
    else:
        root = os.environ.get("MYRECALL_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
        directory = Path(root) / "data"
    if not directory.is_absolute():
        raise PermissionError("Scoreboard storage requires an absolute local directory.")
    return directory / "scorefeed.sqlite3"


@contextmanager
def _database(mode):
    path = _path()
    for suffix in ("", "-journal", "-wal", "-shm"):
        shieldpolicy.require_local_storage_path(str(path) + suffix)
    if mode == "rwc":
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        if mode != "rwc":
            raise
    else:
        if size > 8 * 1024 * 1024:
            raise ValueError("Scoreboard storage exceeds its limit.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_CACHE + 8192)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if mode == "ro":
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
        else:
            db.execute("BEGIN IMMEDIATE")
            if mode == "rwc":
                db.execute("CREATE TABLE IF NOT EXISTS subscriptions (league TEXT PRIMARY KEY)")
                db.execute(_SCHEMA)
        with db:
            yield db


def configure(leagues):
    """Atomically replace the opt-ins. Removing a league deletes its cache and pending claims."""
    if (type(leagues) is not list or len(leagues) > len(_LEAGUES)
            or any(type(item) is not str or item not in _LEAGUES for item in leagues)
            or len(set(leagues)) != len(leagues)):
        raise ValueError("Choose distinct supported league IDs.")
    with _database("rwc") as db:
        for league in _LEAGUES:
            if league in leagues:
                db.execute("INSERT OR IGNORE INTO subscriptions (league) VALUES (?)", (league,))
            else:
                db.execute("DELETE FROM subscriptions WHERE league=?", (league,))
    _WAKE.set()  # a new subscription is due now: don't wait out the idle poll
    return status()


def _clean(value, limit):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable()
            or "<" in value or ">" in value):
        raise ValueError("Invalid scoreboard text.")
    return value.strip()


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9]{1,16}", value):
        raise ValueError("Invalid scoreboard identifier.")
    return value


def _score(value):
    if isinstance(value, dict):
        value = value.get("displayValue")
    if type(value) in (str, int) and re.fullmatch("[0-9]{1,3}", str(value)):
        return str(value)
    return None


def _side(entry, state):
    team = entry["team"]
    full = _clean(team["displayName"], 96)
    records = entry.get("records") or []
    totals = {r["summary"] for r in records if isinstance(r, dict)
              and (r.get("type") == "total" or str(r.get("name", "")).lower() in ("overall", "total"))
              and isinstance(r.get("summary"), str) and _RECORD.fullmatch(r["summary"])}
    return {"id": _id(team["id"]), "full": full, "name": _clean(team.get("shortDisplayName") or full, 96),
            "abbr": _clean(team["abbreviation"], 12), "score": _score(entry.get("score")) if state != "pre" else None,
            "record": totals.pop() if len(totals) == 1 else None, "postgame_record": None,
            "winner": entry.get("winner") if state == "post" and type(entry.get("winner")) is bool else None}


def _instant(value):
    instant = datetime.fromisoformat(_clean(value, 40).replace("Z", "+00:00"))
    if instant.utcoffset() is None:
        raise ValueError("Missing scoreboard timezone.")
    return instant.astimezone(timezone.utc)


def _games(raw, league, source_day):
    doc = json.loads(raw)
    sources = doc["leagues"]
    route = shieldpolicy._EXTRA_LIVE_SCORES.get(league)
    slug = route[1] if route else league
    if (not isinstance(sources, list) or len(sources) != 1 or sources[0]["abbreviation"].lower() != league
            or sources[0].get("slug", "" if route else slug).lower() != slug):
        raise ValueError("Unexpected scoreboard league.")
    if "day" in doc and doc["day"].get("date") != source_day.isoformat():
        raise ValueError("Unexpected scoreboard date.")
    events = doc["events"]
    if not isinstance(events, list) or len(events) > _MAX_GAMES:
        raise ValueError("Invalid scoreboard event count.")
    games = {}
    for event in events:
        instant = _instant(event["date"])
        # ESPN assigns a league calendar date; the ISO kickoff is in UTC.
        if abs((instant.date() - source_day).days) > 1:
            raise ValueError("Event lies outside the requested scoreboard date.")
        comp, = event["competitions"]
        if comp.get("date") and _instant(comp["date"]) != instant:
            raise ValueError("Inconsistent scoreboard start.")
        status = comp.get("status") or event["status"]
        kind = status["type"]
        state = kind["state"]
        if state not in ("pre", "in", "post"):
            raise ValueError("Unknown scoreboard event state.")
        sides = comp["competitors"]
        if not isinstance(sides, list) or len(sides) != 2 or {s["homeAway"] for s in sides} != {"home", "away"}:
            raise ValueError("Missing scoreboard competitors.")
        teams = {s["homeAway"]: _side(s, state) for s in sides}
        if teams["home"]["id"] == teams["away"]["id"]:
            raise ValueError("Invalid scoreboard matchup.")
        detail = _clean(kind.get("shortDetail") or kind["name"], 100)
        is_final_status = kind.get("name") in _FINAL_STATUSES or (
            league == "mls" and kind.get("name") == "STATUS_FULL_TIME"
        )
        final = (state == "post" and kind.get("completed") is True
                 and is_final_status
                 and all(side["score"] is not None for side in teams.values()))
        period = status.get("period")
        overtime = league == "nhl" and (
            (type(period) is int and period > 3) or bool(re.search(r"\b(?:[0-9]*OT|SO|shootout|overtime)\b", detail, re.I)))
        gid = _id(event["id"])
        row = {"id": gid, "date": instant.isoformat(), "state": state, "completed": final,
               "detail": detail, "_overtime": overtime, **teams}
        if gid in games and games[gid] != row:
            if not _results_disagree(games[gid], row, league):
                raise ValueError("Conflicting scoreboard observations.")
            row["result_conflict"] = True
        games[gid] = row
    return list(games.values())


def final_outcome(game, league):
    """Return home, away, tie, conflict, or None for an unfinished/missing result."""
    if game.get("result_conflict") is True:
        return "conflict"
    if game["state"] != "post":
        return None
    home, away = game["home"], game["away"]
    if home.get("winner") is True and away.get("winner") is True:
        return "conflict"
    if game.get("completed") is not True:
        return None
    scores = [_score(side.get("score")) for side in (home, away)]
    if None in scores:
        return None
    diff = int(scores[0]) - int(scores[1])
    if diff == 0 and league not in ("nfl", "mls"):
        return "conflict"
    for side, won in ((home, diff > 0), (away, diff < 0)):
        flag = side.get("winner")
        if isinstance(flag, bool) and flag != won:
            return "conflict"
    if diff == 0:
        return "tie"
    return "home" if diff > 0 else "away"


def _results_disagree(first, second, league):
    outcomes = (final_outcome(first, league), final_outcome(second, league))
    if "conflict" in outcomes:
        return True
    if not any(outcomes) or first["state"] != "post" or second["state"] != "post":
        return False
    known = outcomes[0] or outcomes[1]
    for key in ("home", "away"):
        sides = first[key], second[key]
        if sides[0]["id"] != sides[1]["id"]:
            return True
        scores = {_score(s.get("score")) for s in sides} - {None}
        if len({int(score) for score in scores}) > 1:
            return True
        if any(isinstance(s.get("winner"), bool) and s["winner"] != (known == key) for s in sides):
            return True
    return False


def latest_observation(current, incoming):
    """Select a dated observation without breaking a disputed final by input order."""
    if current is None:
        return incoming
    first_at, next_at = (g.get("fetched_at") for g in (current, incoming))
    first_at = first_at if type(first_at) in (int, float) else -1
    next_at = next_at if type(next_at) in (int, float) else -1
    if next_at != first_at:
        return incoming if next_at > first_at else current
    league = incoming["league"]
    if _results_disagree(current, incoming, league):
        return checked_game(dict(current, result_conflict=True), league)
    if not current.get("completed") and incoming.get("completed"):
        current, incoming = incoming, current
    # Separate contemporaneous standings can disagree even on an undisputed score.
    merged = dict(current)
    for side in ("home", "away"):
        lost = {k: None for k in ("record", "postgame_record") if current[side].get(k) is not None
                and incoming[side].get(k) is not None and current[side][k] != incoming[side][k]}
        if lost:
            merged[side] = {**current[side], **lost}
    return merged


def checked_game(game, league):
    """Keep the matchup and observation metadata when the result cannot be cited."""
    outcome = final_outcome(game, league)
    if outcome == "conflict":
        view = dict(game, result_conflict=True, completed=False, detail="")
        for key in ("home", "away"):
            view[key] = dict(game[key], score=None, winner=None, postgame_record=None, record=None)
        return view
    if game.get("completed") is True and outcome is None:
        # Older or independently supplied snapshots can mark an incomplete score final.
        return dict(game, completed=False, detail="")
    return game


def _agrees(league, before, after, result, overtime):
    if not before or not after:
        return False
    old = [int(n) for n in before.split("-")]
    new = [int(n) for n in after.split("-")]
    if league == "nfl":
        old += [0] * (3 - len(old))
        new += [0] * (3 - len(new))
    expected_length = 3 if league in ("nhl", "nfl") else 2
    if len(old) != expected_length or len(new) != expected_length:
        return False
    if result > 0:
        index = 0
    elif result == 0 or (league == "nhl" and overtime):
        index = 2
    else:
        index = 1
    old[index] += 1
    return old == new


def _observe_final(game, previous, league, now):
    same_match = previous and all(game[s]["id"] == previous[s]["id"] for s in ("home", "away"))
    if same_match and (previous.get("_retracted") or (previous["state"] == "post" and game["state"] != "post")):
        game["_retracted"] = True
        return
    result = final_outcome(game, league)
    if result not in ("home", "away", "tie"):
        return
    baselines = {}
    if same_match and previous["state"] in ("pre", "in"):
        game["_watch_until"] = now + _FINAL_WATCH
        baselines = {side: previous[side]["record"] for side in ("home", "away")}
    elif same_match and previous["completed"]:
        game["_watch_until"] = previous.get("_watch_until", 0)
        if (final_outcome(previous, league) == result and previous["_overtime"] == game["_overtime"]
                and all(game[s]["score"] == previous[s]["score"] for s in ("home", "away"))):
            for side in ("home", "away"):
                game[side]["postgame_record"] = previous[side]["postgame_record"]
            if now < game["_watch_until"]:
                baselines = previous.get("_pending", {})
    elif 0 <= now - _instant(game["date"]).timestamp() < 6 * 3600:
        game["_watch_until"] = now + _FINAL_WATCH
    for side, before in baselines.items():
        if not before:
            continue
        after = game[side]["record"]
        outcome = 0 if result == "tie" else (1 if result == side else -1)
        if _agrees(league, before, after, outcome, game["_overtime"]):
            game[side]["postgame_record"] = after
        elif after is None or after == before:
            # ESPN can close the game before publishing the updated standings.
            # One unchanged pre-final observation may survive until this watch expires.
            game.setdefault("_pending", {})[side] = before


def _next_due(games, now):
    due = now + _IDLE
    for game in games:
        start = _instant(game["date"]).timestamp()
        if game["state"] == "in" or game.get("_watch_until", 0) > now:
            return now + _LIVE
        if game["state"] == "pre" and start + 8 * 3600 >= now:
            due = min(due, max(now + _LIVE, int(start) - 15 * 60))
    return due


def _window(today):
    return tuple(today + timedelta(days=n) for n in range(-2, 3))


def _load_games(row):
    if not row or row["fetched_at"] is None:
        return []
    try:
        games = json.loads(row["games"])
        if (type(row["fetched_at"]) is not int or row["fetched_at"] < 0
                or not isinstance(games, list) or len(games) > _MAX_GAMES):
            return None
        day = date.fromisoformat(row["source_day"])
        for game in games:
            _id(game["id"])
            _clean(game["detail"], 100)
            if (abs((_instant(game["date"]).date() - day).days) > 1 or game["state"] not in ("pre", "in", "post")
                    or type(game["completed"]) is not bool or type(game["_overtime"]) is not bool
                    or type(game.get("_watch_until", 0)) is not int):
                return None
            for key in ("home", "away"):
                side = game[key]
                _id(side["id"])
                for name, limit in (("name", 96), ("full", 96), ("abbr", 12)):
                    _clean(side[name], limit)
                if (type(side["winner"]) not in (bool, type(None))
                        or (side["score"] is not None and _score(side["score"]) != side["score"])):
                    return None
                for record in (side["record"], side["postgame_record"], game.get("_pending", {}).get(key)):
                    if record is not None and not _RECORD.fullmatch(record):
                        return None
                if side["postgame_record"] is not None and not game["completed"]:
                    return None
            if (set(game.get("_pending", ())) - {"home", "away"} or
                    (game["completed"] and (game["state"] != "post" or
                     any(game[key]["score"] is None for key in ("home", "away"))))):
                return None
        return games
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        # A damaged page is independently recoverable. Its next valid observation
        # starts fresh and cannot inherit unverified record evidence.
        return None


def _public_game(game, league, source_day, at, stale, *, live=False):
    local_day = _instant(game["date"]).astimezone().date()
    result = {key: game[key] for key in ("id", "date", "state", "completed", "detail")}
    for side in ("home", "away"):
        result[side] = {key: game[side][key] for key in
                        ("id", "full", "name", "abbr", "score", "winner", "record", "postgame_record")}
    if game.get("result_conflict") is True:
        result["result_conflict"] = True
    result.update(league=league, local_date=local_day.isoformat(), source="ESPN",
                  source_url="https://" + shieldpolicy._SCORE_HOST + shieldpolicy._score_path(league, source_day, live=live),
                  fetched_at=at, stale=stale)
    return checked_game(result, league)


def _read(include_games):
    today = date.today()
    window = _window(today)
    now = time.time()
    result = {"available": list(_LEAGUES), "leagues": [], "healthy": True, "feeds": {}, "today": today.isoformat()}
    if include_games:
        result["games"] = []
    try:
        native = nativescorefeed.read(_path().parent, include_games, today, now)
        if native is not None:
            return native
        with _database("ro") as db:
            enabled = {r[0] for r in db.execute("SELECT league FROM subscriptions LIMIT 6")}
            if not enabled.issubset(_LEAGUES):
                raise ValueError("Invalid stored subscription.")
            for league in _LEAGUES:
                if league not in enabled:
                    continue
                result["leagues"].append(league)
                observations = {}
                times = []
                stale = False
                failed = False
                for source_day in window:
                    row = db.execute("SELECT * FROM score_pages WHERE league=? AND source_day=?",
                                     (league, source_day.isoformat())).fetchone()
                    if row is None or row["fetched_at"] is None:
                        stale = True
                        failed |= bool(row and row["failed"])
                        continue
                    games = _load_games(row)
                    if games is None:
                        stale = failed = True
                        continue
                    at = row["fetched_at"]
                    times.append(at)
                    cadence = min(_next_due(games, at) - at, _next_due(games, now) - now)
                    page_stale = bool(row["failed"] or not 0 <= now - at <= 2 * cadence)
                    stale |= page_stale
                    failed |= bool(row["failed"])
                    if include_games:
                        for game in games:
                            local_day = _instant(game["date"]).astimezone().date()
                            if abs((local_day - today).days) <= 1 and 0 <= now - at <= 3 * 86400:
                                gid = game["id"]
                                view = _public_game(game, league, source_day, at, page_stale)
                                observations[gid] = latest_observation(observations.get(gid), view)
                covered = len(times) == len(window)
                result["feeds"][league] = {"stale": stale, "error": _FAILURE if failed else None,
                                           "fetched_at": max(times, default=None),
                                           "start_date": window[1].isoformat() if covered else None,
                                           "end_date": window[-2].isoformat() if covered else None}
                if include_games:
                    result["games"].extend(observations.values())
    except FileNotFoundError:
        pass
    except _STORAGE_ERRORS:
        result.update(healthy=False, leagues=[], feeds={})
        if include_games:
            result["games"] = []
    return result


def status():
    return _read(False)


def snapshot():
    return _read(True)


def live_snapshot(leagues, day, *, today=None):
    """Read only new provider responses. Keep scheduled subscriptions and their cache out of the chat path."""
    today = today or date.today()
    if (type(day) is not date or not -HISTORICAL_DAYS <= (day - today).days <= 1 or not leagues
            or len(leagues) > len(_LEAGUES) or len(set(leagues)) != len(leagues)
            or any(lg not in _LIVE_LEAGUES for lg in leagues)):
        raise ValueError("Choose supported leagues and a date in the last 30 days through tomorrow.")
    result = {"leagues": list(leagues), "healthy": True, "feeds": {}, "games": [], "today": today.isoformat(),
              "live": True}
    if not _LIVE_QUERIES.acquire(blocking=False):
        return {**result, "busy": True}
    stop = threading.Event()
    # ESPN pages use league calendar dates. The adjoining dates account for timezone boundaries.
    dates = [day + timedelta(days=offset) for offset in (0, -1, 1)]

    def fetch(item):
        league, source_day = item
        try:
            raw = shieldpolicy._fetch_live_scoreboard(league, source_day, stop)
            games = _games(raw, league, source_day)
            now = time.time()
            full_page = league in shieldpolicy._EXTRA_LIVE_SCORES and len(games) == _MAX_GAMES
            return league, now, [_public_game(g, league, source_day, now, False, live=True) for g in games], full_page
        except _SOURCE_ERRORS:
            return league, None, [], False

    try:
        by_league = {league: [] for league in leagues}
        with ThreadPoolExecutor(max_workers=5, thread_name_prefix="live-scores") as workers:
            for league, when, games, full_page in workers.map(fetch, ((lg, page) for page in dates for lg in leagues)):
                by_league[league].append((when, full_page))
                result["games"].extend(games)
        for league, pages in by_league.items():
            timestamps = [when for when, _ in pages if when is not None]
            complete = len(timestamps) == len(dates) and not any(full for _, full in pages)
            result["feeds"][league] = {"stale": False, "error": None if complete else _FAILURE,
                                       "fetched_at": max(timestamps, default=None),
                                       "start_date": day.isoformat() if complete else None,
                                       "end_date": day.isoformat() if complete else None}
        return result
    finally:
        stop.set()
        _LIVE_QUERIES.release()


def _claim(league, day):
    now = int(time.time())
    start, *_, end = _window(date.today())
    if not start <= day <= end:
        return None
    with _database("rw") as db:
        if db.execute("SELECT 1 FROM subscriptions WHERE league=?", (league,)).fetchone() is None:
            return None
        db.execute("DELETE FROM score_pages WHERE league=? AND source_day NOT BETWEEN ? AND ?",
                   (league, start.isoformat(), end.isoformat()))
        db.execute("INSERT OR IGNORE INTO score_pages (league, source_day) VALUES (?,?)", (league, day.isoformat()))
        attempt = secrets.token_hex(16)
        changed = db.execute("""UPDATE score_pages SET attempt=?, attempted_at=?, due=?
                                WHERE league=? AND source_day=? AND (due<=? OR attempted_at>?)""",
                             (attempt, now, now + _LIVE, league, day.isoformat(), now, now))
        return attempt if changed.rowcount else None


def _require_dispatch(league, day, attempt):
    if not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt):
        raise PermissionError("Missing scheduled scoreboard subscription.")
    with _database("ro") as db:
        row = db.execute("SELECT attempted_at FROM score_pages WHERE league=? AND source_day=? AND attempt=?",
                         (league, day.isoformat(), attempt)).fetchone()
    if row is None or not 0 <= time.time() - row["attempted_at"] < _LIVE:
        raise PermissionError("The scoreboard subscription has changed.")


def _refresh(league, day, attempt, stop):
    key = (league, day.isoformat(), attempt)
    try:
        raw = shieldpolicy._fetch_scoreboard(league, day, attempt, stop)
        games = _games(raw, league, day)
        at = int(time.time())
        with _database("rw") as db:
            row = db.execute("SELECT * FROM score_pages WHERE league=? AND source_day=? AND attempt=?", key).fetchone()
            if row is None:
                return
            previous = {g["id"]: g for g in (_load_games(row) or [])}
            observed = nativescorefeed.observe(games, previous, league, at)
            if observed is None:
                for game in games:
                    _observe_final(game, previous.get(game["id"]), league, at)
            else:
                games = observed
            data = json.dumps(games, separators=(",", ":"), allow_nan=False)
            if len(data) > _MAX_CACHE:
                raise ValueError("Normalized scoreboard exceeds cache limit.")
            db.execute("""UPDATE score_pages SET fetched_at=?, games=?, due=?, failed=0, attempt=NULL
                          WHERE league=? AND source_day=? AND attempt=?""", (at, data, _next_due(games, at), *key))
    except _SOURCE_ERRORS:
        with _database("rw") as db:
            row = db.execute("SELECT * FROM score_pages WHERE league=? AND source_day=? AND attempt=?", key).fetchone()
            if row is not None:
                due = _next_due(_load_games(row) or [], int(time.time()))
                db.execute("""UPDATE score_pages SET failed=1, due=?, attempt=NULL
                              WHERE league=? AND source_day=? AND attempt=?""", (due, *key))


def _tick(stop):
    """Refresh what's due. Returns whether any league is subscribed."""
    now = int(time.time())
    try:
        with _database("ro") as db:
            leagues = [r[0] for r in db.execute("SELECT league FROM subscriptions LIMIT 6")]
            if not leagues:
                return False
            scheduled = {(r["league"], r["source_day"]) for r in db.execute(
                "SELECT league, source_day FROM score_pages WHERE due>? AND attempted_at<=? LIMIT 26", (now, now))}
    except FileNotFoundError:
        return False
    # Today's page first. Yesterday and the fixed timezone/calendar padding follow.
    today = date.today()
    for offset in (0, -1, 1, -2, 2):
        day = today + timedelta(days=offset)
        for league in leagues:
            if stop.is_set():
                return True
            if league in _LEAGUES and (league, day.isoformat()) not in scheduled:
                attempt = _claim(league, day)
                if attempt:
                    _refresh(league, day, attempt, stop)
    return True


def run(stop):
    """Poll due pages without consulting prompts, plugin views or chat activity."""
    while not stop.is_set():
        subscribed = True
        try:
            subscribed = _tick(stop)
        except _STORAGE_ERRORS:
            _LOG.warning("Local scoreboard storage unavailable")
        if subscribed:
            stop.wait(_POLL)
            continue
        # A daemon thread: the service exiting ends it, so this needn't wake up just to notice `stop`.
        _WAKE.wait(_IDLE_POLL)
        _WAKE.clear()

