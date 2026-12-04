"""Route sports questions and answer from normalized ESPN scoreboard data."""
from collections import OrderedDict
import calendar
from datetime import date, datetime, timedelta
import re
import unicodedata
import secrets
import threading
import time


LEAGUES = ("nba", "wnba", "nfl", "mlb", "nhl")
LIVE_LEAGUES = (*LEAGUES, "ncaaf", "ncaam", "ncaaw", "mls")
SPORTS = {"basketball": ("nba", "wnba"), "football": ("nfl",), "baseball": ("mlb",), "hockey": ("nhl",)}
LEAGUE_NAME = re.compile(
    r"\b(?:(?P<ncaaf>ncaaf|fbs|(?:ncaa|college) football)|"
    r"(?P<ncaam>ncaam|men(?:'s|s)? (?:ncaa |college )?basketball|(?:ncaa|college) men(?:'s|s)? basketball)|"
    r"(?P<ncaaw>ncaaw|women(?:'s|s)? (?:ncaa |college )?basketball|(?:ncaa|college) women(?:'s|s)? basketball)|"
    r"(?P<college>(?:ncaa|college) basketball)|(?P<mls>mls|major league soccer)|nba|wnba|nfl|mlb|nhl)\b"
)
# Routing vocabulary only. Teams, events and results are resolved from the supplied scoreboard.
NICKNAMES = """
hawks|celtics|nets|hornets|bulls|cavaliers|mavericks|nuggets|pistons|warriors|rockets|pacers|clippers|lakers|
grizzlies|heat|bucks|timberwolves|pelicans|knicks|thunder|magic|76ers|suns|trail blazers|kings|spurs|raptors|jazz|wizards|
dream|sky|sun|wings|valkyries|fever|aces|sparks|lynx|liberty|mercury|storm|mystics|tempo|fire|
cardinals|falcons|ravens|bills|panthers|bears|bengals|browns|cowboys|broncos|lions|packers|texans|colts|jaguars|
chiefs|raiders|chargers|rams|dolphins|vikings|patriots|saints|giants|jets|eagles|steelers|49ers|seahawks|buccaneers|titans|commanders|
diamondbacks|athletics|braves|orioles|red sox|cubs|white sox|reds|guardians|rockies|tigers|astros|royals|angels|dodgers|
marlins|brewers|twins|mets|yankees|phillies|pirates|padres|mariners|blue jays|rays|rangers|nationals|
ducks|bruins|sabres|flames|hurricanes|blackhawks|avalanche|blue jackets|stars|red wings|oilers|wild|canadiens|
predators|devils|islanders|senators|flyers|penguins|sharks|kraken|blues|lightning|maple leafs|mammoth|canucks|golden knights|capitals
""".replace("\n", "").split("|")
ALIASES = {"cavs": "cavaliers", "mavs": "mavericks", "sixers": "76ers", "niners": "49ers", "habs": "canadiens",
           "wolves": "timberwolves", "blazers": "trail blazers", "leafs": "maple leafs", "bucs": "buccaneers",
           "dbacks": "diamondbacks", "d backs": "diamondbacks", "a's": "athletics", "yanks": "yankees",
           "sox": "sox", "bolts": "lightning"}
TEAM = re.compile(r"\b(?:" + "|".join(map(re.escape, NICKNAMES + list(ALIASES))) + r")\b")
COMMON = {"heat", "magic", "fire", "sun", "sky", "dream", "storm", "stars", "wild", "wings", "lightning",
          "thunder", "avalanche", "hurricanes", "liberty", "fever", "jazz", "blues", "tempo", "twins", "bills"}
ACTION = re.compile(r"\b(?:score[sd]?|scoreboard|win|won|lose|lost|beat|tied?|games?|matchup|vs|versus|against|"
                    r"record|tally|result|final|playing|played|play|schedule|standings|leading|winning|did .+ do)\b")
NONSPORT = re.compile(r"\b(?:credit|test|exam|sat|act|music|musical|film|sheet music|bowling|golf|video game|"
                      r"fantasy|risk|benchmark|blood|temperature|forecast|weather|invoice|meeting|screen|lottery|election|auction|"
                      r"earnings|stock|portfolio|my files|record (?:my|the screen|a video))\b")
GENERIC = re.compile(r"\b(?:scoreboard|live scores?|sports scores?|final score|what(?:'s| is| are| was| were) the scores?\b|"
                     r"(?:who|which team) (?:won|is playing|played|is winning)|(?:any|what|which) (?:live )?games|"
                     r"(?:what|which) teams (?:are|were|played|play)|games (?:on|live|today|tonight)|who.s playing|"
                     r"did (?:the |they |[a-z][\w -]{0,45} )(?:win|lose|beat)\b|their record after (?:that|the) game)")
MARKETS = re.compile(r"\b(?:atlanta|baltimore|boston|brooklyn|buffalo|calgary|charlotte|chicago|cincinnati|"
                     r"cleveland|colorado|columbus|dallas|denver|detroit|edmonton|florida|houston|indiana|"
                     r"indianapolis|kansas city|las vegas|los angeles|memphis|miami|milwaukee|minnesota|montreal|"
                     r"nashville|new jersey|new orleans|new york|oklahoma city|orlando|ottawa|philadelphia|"
                     r"phoenix|pittsburgh|portland|sacramento|san antonio|san diego|san francisco|san jose|"
                     r"seattle|st louis|tampa bay|tennessee|toronto|utah|vancouver|washington|winnipeg)\b")
ABBREVIATIONS = frozenset(
    "atl bal bos bkn buf car chi cin cle col dal den det edm fla gb gsw hou ind jax kc la lac lal lar lv "
    "mem mia mil min mtl nj njd no nop ny nyg nyj nyk nym nyr nyy oak okc orl ott phi phx pit por sac "
    "sa sas sd sea sf sfg sj sl stl tb tor uta van vgk wsh was wpg".split())
ID = re.compile(r"[0-9]{1,16}")
RECORD = re.compile(r"\d{1,3}-\d{1,3}(?:-\d{1,3})?")
MONTHS = {name.lower(): n for n in range(1, 13) for name in (calendar.month_name[n], calendar.month_abbr[n])}
MONTHS["sept"] = 9
MONTH = "(?:" + "|".join(MONTHS) + ")"
NAMED = re.compile(rf"\b({MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b")
DAY_FIRST = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({MONTH})\.?(?:,?\s+(\d{{4}}))?\b")
RELATIVE = re.compile(r"\b(?:last night|yesterday|tonight|today|tomorrow|this evening|this morning)\b")
FOLLOW = re.compile(r"^(?:and |but )?(?:did they|did (?:it|that team)|were they|are they|who won|what about|"
                    r"how about|how did they|(?:what(?:'s| is| was| were) )?(?:their|its|the final score|the score)|"
                    r"after (?:that|the) game|game [1-9]\b|the (?:first|second) game)")


def _text(value):
    return " ".join(unicodedata.normalize("NFKD", value.replace("’", "'")).encode("ascii", "ignore")
                    .decode().lower().split())


def _words(value):
    return " ".join(re.findall(r"[a-z0-9]+", _text(value)))


def _day(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def _named_leagues(question):
    named = []
    for m in LEAGUE_NAME.finditer(question):
        named.extend(("ncaam", "ncaaw") if m.lastgroup == "college" else (m.lastgroup or m[0],))
    return list(dict.fromkeys(named)) or [lg for word, ids in SPORTS.items() if re.search(rf"\b{word}\b", question) for lg in ids]


# A turn stores scoped identifiers and, for live requests, the queried day needed
# to re-fetch a follow-up. Scores, records, questions and assistant text are never retained.
_TTL = 30 * 60
_CAP = 256
_handles = OrderedDict()
_lock = threading.Lock()


def _turn(token):
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        return {}
    with _lock:
        entry = _handles.get(token)
        return entry[1] if entry and entry[0] > time.monotonic() else {}


def _remember(league, team, games, candidates, day=None):
    if not (league or team or games or candidates):
        return None
    refs = {"league": league, "team": team, "games": tuple(games[:8]), "candidates": tuple(candidates[:8])}
    if day is not None:
        refs["day"] = day
    token = secrets.token_hex(16)
    with _lock:
        now = time.monotonic()
        while _handles:
            if len(_handles) < _CAP and next(iter(_handles.values()))[0] > now:
                break
            _handles.popitem(last=False)
        _handles[token] = (now + _TTL, refs)
    return token


def matches(question, previous=None):
    """Pure intent gate. No snapshot, preferences, inference or network access."""
    if not isinstance(question, str) or not 0 < len(question) <= 2000:
        return False
    q = _text(question).strip(" ?!.")
    if not q or NONSPORT.search(q):
        return False
    prior = _turn(previous)
    if prior and (FOLLOW.search(q) and (ACTION.search(q) or re.search(r"afterward|after that", q))
                  or re.fullmatch(r"(?:and |what about |how about )?(?:yesterday|last night|today|tonight)", q)
                  or re.fullmatch(r"(?:the )?(?:first|second) game|game [1-8]", q)):
        return True
    if re.fullmatch(r"(?:and )?(?:what (?:was|is) )?(?:their|its) (?:record|win.loss tally) (?:afterward[s]?|after that game)", q):
        return True
    if re.fullmatch(r"who(?:'s| is) (?:winning|leading)(?: the game)?", q):
        return True
    if GENERIC.search(q) or re.fullmatch(r"(?:any |show(?: me)? (?:the )?)?scores?(?: (?:today|tonight|yesterday|last night|now))?", q):
        return True
    league = LEAGUE_NAME.search(q) or re.search(r"\b(?:basketball|baseball|football|hockey)\b", q)
    if league and (q == league[0] or ACTION.search(q) or RELATIVE.search(q) or re.search(r"\b(?:live|teams)\b", q)):
        return True
    if re.fullmatch(r"(?:what (?:was|is) the |show (?:me )?(?:the )?)?(?:game )?scores?(?: of the game)?"
                    r"(?: (?:on |from |for )?(?:last night|yesterday|today|tonight|.+?\d.*))?", q):
        return True
    abbr = re.fullmatch(r"(?:the )?([a-z0-9]{2,4}) (?:score[s]?|last night|today|tonight|yesterday)", q)
    if abbr and abbr[1] in ABBREVIATIONS:
        return True
    if MARKETS.search(q) and re.search(r"\b(?:scores?|games?|win|won|playing|did .+ do)\b", q):
        return True
    team = TEAM.search(q)
    if team and re.fullmatch(r"(?:the )?"+re.escape(team[0])+r" (?:last night|today|tonight|yesterday)", q):
        if team[0] not in COMMON or question.strip()[0].isupper() or prior:
            return True
    if team and re.fullmatch(r"(?:the )?[a-z0-9' ]{2,70}", q):
        if MARKETS.fullmatch(q[:team.start()].removeprefix("the ").strip()) and team.end() == len(q):
            return True
    if team and (ACTION.search(q) or (team[0] not in COMMON and (RELATIVE.search(q) or NAMED.search(q)
                    or re.search(r"\b(?:\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2})\b", q) or _words(q) == team[0]))):
        return True
    return bool(prior and (q.startswith("did they win") or q.startswith("did they lose")))


def _date_query(q, today):
    """A supplied date takes precedence over the previous turn's game."""
    iso = re.search(r"\b(\d{4}-\d{1,2}-\d{1,2})\b", q)
    numeric = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b", q)
    m = NAMED.search(q)
    rev = DAY_FIRST.search(q)
    if iso:
        return date(*map(int, iso[1].split("-")))
    if m or rev or numeric:
        if numeric:
            month, day, year = int(numeric[1]), int(numeric[2]), numeric[3]
        elif m:
            month, day, year = MONTHS[m[1]], int(m[2]), m[3]
        else:
            month, day, year = MONTHS[rev[2]], int(rev[1]), rev[3]
        candidate = date(int(year) if year else today.year, month, day)
        if not year and candidate > today and re.search(r"\b(?:was|were|won|did|lost|played)\b", q):
            return date(today.year-1, month, day)
        return candidate
    m = RELATIVE.search(q)
    if m:
        return today + timedelta(days={"last night": -1, "yesterday": -1, "tomorrow": 1}.get(m[0], 0))
    for i, name in enumerate(calendar.day_name):
        m = re.search(rf"\b(last |next )?{name.lower()}\b", q)
        if m:
            days = (today.weekday() - i) % 7
            if m[1] == "next ":
                return today + timedelta(days=7-days)
            return today - timedelta(days=days or (7 if m[1] else 0))
    return None


def _intent(q):
    if re.search(r"\b(record|win.loss|tally|standings)\b", q):
        if re.search(r"\b(?:before|prior to|going into|entering)\b", q):
            return "pregame"
        if re.search(r"\b(after|afterward[s]?|then|that game|at the time|was|were|yesterday|last night)\b", q):
            return "record"
        return "overall"
    if re.search(r"\b(win|won|beat)\b", q):
        return "win"
    if re.search(r"\b(lose|lost)\b", q):
        return "loss"
    if re.search(r"\b(live|right now|in progress|currently playing|playing now|winning|leading)\b", q):
        return "live"
    if re.search(r"\blast (?:completed )?game\b", q):
        return "latest"
    if re.search(r"\bteams\b", q) and not re.search(r"\b(?:score|win|won|game)\b", q):
        return "teams"
    return "score"


def _teams(games):
    teams, aliases = {}, {}
    for game in games:
        for side in (game["away"], game["home"]):
            key = game["league"], side["id"]
            if key in teams:
                continue
            full, short = _words(side["full"]), _words(side["name"])
            names = {full, short, _words(side.get("abbr") or "")}
            if short and full.endswith(" "+short):
                names.add(full[:-len(short)].strip())
            for nickname in NICKNAMES:
                if full.endswith(" "+nickname):
                    names.update((nickname, full[:-len(nickname)].strip()))
            for alias, canonical in ALIASES.items():
                if full.endswith(" "+canonical):
                    names.add(_words(alias))
            teams[key] = side["full"]
            for alias in names:
                if len(alias) >= 2:
                    aliases.setdefault(alias, set()).add(key)
    return teams, aliases


def _mentions(q, aliases):
    padded = " " + _words(q) + " "
    hits = []
    for alias, keys in aliases.items():
        start = padded.find(" "+alias+" ")
        if start >= 0:
            hits.append((start, start+len(alias), keys))
    # A full team name outranks its shared city or nickname at that position.
    return [keys for a, b, keys in sorted(hits, key=lambda h: h[:2])
            if not any(c <= a and b <= d and (a, b) != (c, d) for c, d, _ in hits)]


def _valid_game(g, leagues):
    if not isinstance(g, dict) or g.get("league") not in leagues or g.get("source") != "ESPN":
        return False
    if not isinstance(g.get("id"), str) or not ID.fullmatch(g["id"]) or not _day(g.get("local_date")) or g.get("state") not in ("pre", "in", "post"):
        return False
    return all(isinstance(s, dict) and isinstance(s.get("id"), str) and ID.fullmatch(s["id"])
               and isinstance(s.get("full"), str) and 0 < len(s["full"]) <= 100
               and isinstance(s.get("name"), str) for s in (g.get("away"), g.get("home")))


def _stamp(value):
    if type(value) not in (int, float):
        return None
    try:
        return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    except (OSError, ValueError, OverflowError):
        return None


def _summary(g):
    a, h = g["away"], g["home"]
    if g.get("result_conflict"):
        return f"Conflicting result for {a['full']} at {h['full']}. The score is unconfirmed."
    valid = all(re.fullmatch(r"\d{1,3}", str(s.get("score", ""))) for s in (a, h))
    final = g["state"] == "post" and g.get("completed") is True
    detail = str(g.get("detail") or "").strip()[:80]
    if final:
        label = "Final"
    elif g["state"] == "in":
        label = "Last reported live" if g.get("stale") else "Live"
    else:
        label = "Scheduled" if g["state"] == "pre" else "Result unconfirmed"
    if detail and detail.lower() != label.lower():
        label += " ("+detail+")"
    if valid and (final or g["state"] == "in"):
        return f"{label} — {a['full']} {a['score']}, {h['full']} {h['score']}."
    return f"{label} — {a['full']} at {h['full']}."


def live_answer(question, previous):
    """Fetch a new scoreboard for this question before resolving teams and scores on the device."""
    if not matches(question, previous):
        return None
    from scorefeed import HISTORICAL_DAYS, live_snapshot

    today = date.today()
    q = _text(question).strip(" ?!.")
    previous_turn = _turn(previous)
    named = _named_leagues(q)
    followup = not named and previous_turn and (FOLLOW.search(q) or RELATIVE.fullmatch(q)
               or re.fullmatch(r"(?:the )?(?:first|second) game|game [1-8]", q))
    try:
        day = _date_query(q, today) or (_day(previous_turn.get("day")) if followup else None) or today
    except (ValueError, OverflowError):
        return {"answer": "Which calendar date did you mean? That date is invalid.", "outcome": "clarify", "turn": None}
    if not -HISTORICAL_DAYS <= (day - today).days <= 1:
        return {"answer": "The ESPN scoreboard can check a date in the last 30 days through tomorrow.",
                "outcome": "unavailable", "turn": None}
    remembered_league = previous_turn.get("league") if followup else None
    leagues = named or ([remembered_league] if remembered_league in LIVE_LEAGUES else LEAGUES)
    if len(leagues) > len(LEAGUES):
        return {"answer": "Choose up to five leagues for this live scoreboard.", "outcome": "clarify", "turn": None}
    current = live_snapshot(leagues, day, today=today)
    return answer(question, previous, current) or {
        "answer": "Which league and game did you mean?", "outcome": "clarify", "turn": None}


def answer(question, previous, snapshot):
    """Return plain answer, opaque turn handle and outcome, or None for a different route."""
    if not matches(question, previous):
        return None
    q, prev = _text(question), _turn(previous)
    snap = snapshot if isinstance(snapshot, dict) else {}
    live = snap.get("live") is True
    scoreboard = "live ESPN scoreboard" if live else "saved scoreboard"
    active = [lg for lg in (LIVE_LEAGUES if live else LEAGUES) if lg in (snap.get("leagues") or [])]
    feeds = snap.get("feeds") or {}
    today = _day(snap.get("today")) or date.today()
    if snap.get("busy"):
        return {"answer": "Capy is checking other live scores. Try this question again in a moment.",
                "outcome": "unavailable", "turn": None}
    if snap.get("healthy") is False:
        return {"answer": "The saved ESPN scoreboard is unavailable. Its last update could not be read.",
                "outcome": "unavailable", "turn": None}
    if not active:
        return {"answer": "Choose a league to get scores. Open Plugins → Sports Scores → choose leagues → Apply. "
                          "Capy Shield can stay on.", "outcome": "source_disabled", "turn": None}
    named = _named_leagues(q)
    scope = [lg for lg in active if not named or lg in named]
    from scorefeed import checked_game, latest_observation
    by_id = {}
    for game in snap.get("games") or []:
        if _valid_game(game, scope):
            key = (game["league"], game["id"])
            by_id[key] = latest_observation(by_id.get(key), checked_game(game, game["league"]))
    games = list(by_id.values())
    teams, aliases = _teams(games)
    intent = _intent(q)
    try:
        explicit_day = _date_query(q, today)
    except (ValueError, OverflowError):
        return {"answer": "Which calendar date did you mean? That date is invalid.", "outcome": "clarify", "turn": None}
    groups = _mentions(q, aliases)
    mentioned = set().union(*groups)
    pick = re.fullmatch(r"\s*(?:the (first|second) game|game ([1-8]))[?!. ]*", q)
    refer = bool(re.search(r"\b(?:they|their|them|that game|afterward[s]?|that team|its)\b", q)
                 or FOLLOW.search(q) or pick or (prev and RELATIVE.fullmatch(q.rstrip("?!."))))
    # On a clarification, resolve the user's named choice against the same
    # saved candidates. A newly named team otherwise starts a fresh lookup.
    if prev and mentioned and mentioned <= set(prev["candidates"]):
        refer = True
    prior = prev if refer else {}
    old_ids = prior.get("games", ())
    old_games = [by_id[k] for k in old_ids if k in by_id]
    days = {g["local_date"] for g in old_games}
    selected = explicit_day or (_day(days.pop()) if len(days) == 1 else _day(prior.get("day"))) or today
    if intent == "overall" and explicit_day and not re.search(r"\b(?:now|current|overall)\b", q):
        intent = "record"
    when = selected.isoformat()
    focus = None
    choices = []
    context_games = []

    def result(text, outcome="answered", observations=(), leagues=None):
        leagues = scope if leagues is None else leagues
        stale, missing, partial, times = set(), set(), set(), set()
        checked_at = None
        for lg in leagues:
            feed = feeds.get(lg, {})
            values = [g for g in observations if g["league"] == lg]
            raw_times = [g.get("fetched_at") for g in values] if values else [feed.get("fetched_at")]
            stamps = [_stamp(value) for value in raw_times]
            for value, stamp in zip(raw_times, stamps):
                if stamp and (checked_at is None or value > checked_at):
                    checked_at = value
            times.update(s for s in stamps if s)
            if not any(stamps):
                missing.add(lg.upper())
            elif live and feed.get("error"):
                partial.add(lg.upper())
            if feed.get("stale") or any(g.get("stale") for g in values):
                stale.add(lg.upper())
        ordered = sorted(times)
        at = "as of " + ordered[0] if ordered else ("no verified response" if live else "no saved update")
        if len(ordered) > 1:
            at += " to "+ordered[-1]
        note = ("ESPN live request" if live else "ESPN scoreboard") + " · " + at
        if stale:
            note += " · stale "+", ".join(sorted(stale))
        if missing:
            note += " · unavailable "+", ".join(sorted(missing))
        if partial:
            note += " · partial coverage "+", ".join(sorted(partial))
        ids = [(g["league"], g["id"]) for g in (context_games or observations)]
        lg = focus[0] if focus else leagues[0] if len(leagues) == 1 else None
        reply = {"answer": text+"\n"+note+".", "outcome": outcome,
                 "turn": _remember(lg, focus, ids, choices, when if live else None) if outcome != "source_disabled" else None}
        if live:
            reply["freshness"] = {"checked_at": checked_at, "missing": sorted(missing), "partial": sorted(partial)}
        return reply

    if not scope:
        return result("Scores for that league are turned off. Open Plugins → Sports Scores → choose leagues → Apply.",
                      "source_disabled")
    if not games and not any(_stamp(feeds.get(lg, {}).get("fetched_at")) for lg in scope):
        if live:
            return result("I couldn't get a live scoreboard from ESPN. Try asking again shortly.", "unavailable")
        if any(feeds.get(lg, {}).get("error") for lg in scope):
            return result("ESPN could not load scores for the selected leagues. Capy will retry automatically.",
                          "unavailable")
        return result("The selected leagues are waiting for their first ESPN update. Try your question again shortly.",
                      "unavailable")
    if explicit_day is None and re.search(r"\b(?:last (?:week|month|season)|next week|(?:19|20)\d\d)\b", q):
        return result("Which calendar date do you mean? This scoreboard covers individual game days.", "clarify")
    if re.search(r"\b(?:who scored|player stats|box score|most points|most goals|roster|highlights)\b", q):
        return result(f"Player-level details are unavailable in the {scoreboard}.", "unavailable")
    prior_key = prior.get("team")
    focus = next(iter(mentioned)) if len(mentioned) == 1 else None
    if not mentioned and prior_key in teams:
        focus = prior_key
    if prior_key and not mentioned and not focus:
        return result(f"The previously selected team is unavailable in the {scoreboard}.", "unavailable")
    if old_ids and not explicit_day and intent != "overall" and len(old_games) != len(old_ids):
        return result(f"The referenced game is unavailable in the {scoreboard}.", "unavailable")
    if "that game" in q and not old_games and not explicit_day and focus:
        return result("Which game date did you mean?", "clarify")
    if prior.get("league") and not named and not mentioned:
        scope = [lg for lg in scope if lg == prior["league"]]
    def clarify(keys, events):
        choices.extend(sorted(keys)[:8])
        context_games.extend(events[:8])
        names = sorted({teams[k] for k in keys if k in teams})
        return result("Which team do you mean"+(" — "+", ".join(names[:8]) if names else "")+"?", "clarify")
    pair = len(mentioned) == 2 and all(len(group) == 1 for group in groups) and len(groups) >= 2
    if len(mentioned) > 1 and not pair:
        relevant_games = [g for g in games if g["local_date"] == when and
                          any((g["league"], g[s]["id"]) in mentioned for s in ("away", "home"))]
        return clarify(mentioned, relevant_games)
    if pair and re.search(r"\b(?:did|does)\b.+\b(?:win|lose|beat)\b", q):
        focus = next(iter(groups[0]))
    opponent = re.search(r"\b(?:vs\.?|versus|against|beat)\s+(.+)", q)
    if not pair and opponent and not re.match(r"(?:last|on|yesterday|today|that day)\b", opponent[1]) and not re.search(r"\bwho\b", q):
        return result(f"I couldn't identify both teams in the {scoreboard}.", "unavailable")
    if not mentioned and not focus and (TEAM.search(q) or MARKETS.search(q) or
            re.search(r"\bdid (?!they\b|that team\b).+? (?:win|lose|beat)\b", q)):
        return result(f"I couldn't find that team in the {scoreboard} for {when}.", "unavailable")
    eligible = old_games if old_ids and not explicit_day and intent != "overall" else games
    if pick and prior:
        pos = int(pick[2])-1 if pick[2] else int(pick[1] == "second")
        eligible = old_games[pos:pos+1]
        if not eligible:
            return result("That game selection is unavailable.", "unavailable")
        when = eligible[0]["local_date"]
    eligible = [g for g in eligible if g["league"] in scope]
    targets = mentioned or ({focus} if focus else set())
    if targets:
        eligible = [g for g in eligible if targets <= {(g["league"], s["id"]) for s in (g["away"], g["home"])}]
    if not focus and not pair and re.search(r"\b(?:they|their|them|its)\b", q):
        candidates = {k for k in prior.get("candidates", ()) if k in teams}
        pool = old_games or [g for g in eligible if g["local_date"] == when]
        if not candidates:
            candidates = {(g["league"], s["id"]) for g in pool for s in (g["away"], g["home"])}
        return clarify(candidates, [g for g in eligible if g["local_date"] == when])
    if intent in ("record", "pregame", "overall") and not focus:
        return clarify(mentioned, eligible if pair else [])
    if intent == "overall" and focus:
        conflicts = [g for g in games if g.get("result_conflict") and g["league"] == focus[0]
                     and focus[1] in (g["away"]["id"], g["home"]["id"])]
        observations = [(g, s["record"]) for g in games for s in (g["away"], g["home"])
                        if (g["league"], s["id"]) == focus and isinstance(s.get("record"), str)
                        and RECORD.fullmatch(s["record"]) and _stamp(g.get("fetched_at"))]
        latest = max((g["fetched_at"] for g, _ in observations), default=None)
        if conflicts and (latest is None or any(g.get("fetched_at", 0) > latest for g in conflicts
                                                if _stamp(g.get("fetched_at")))):
            return result(f"The latest listing for {teams[focus]} has a conflicting result. Its overall record is unconfirmed.",
                          "conflicting_evidence", conflicts, [focus[0]])
        if observations:
            observed = [(g, rec) for g, rec in observations if g["fetched_at"] == latest]
            records = {rec for _, rec in observed}
            if len(records) == 1:
                return result(f"The ESPN listing showed {teams[focus]} at {records.pop()} overall.",
                              observations=[g for g, _ in observed], leagues=[focus[0]])
        return result(f"A consistent overall record for {teams[focus]} is unavailable.", "unavailable", leagues=[focus[0]])
    if not explicit_day and (intent == "latest" or re.search(r"\b(?:last|most recent) (?:completed )?game\b", q)):
        eligible = [g for g in eligible if g["state"] == "post" and (g.get("completed") or g.get("result_conflict"))
                    and g["local_date"] <= when]
        if eligible:
            when = max(g["local_date"] for g in eligible)
    if intent == "live":
        eligible = [g for g in eligible if g["state"] == "in" and (not explicit_day or g["local_date"] == when)]
    else:
        eligible = [g for g in eligible if g["local_date"] == when]
    eligible.sort(key=lambda g: (g.get("date") or "", str(g["id"])))
    relevant = sorted({k[0] for k in targets}) or scope
    covered = [lg for lg in relevant if _stamp(feeds.get(lg, {}).get("fetched_at"))
               and (feeds[lg].get("start_date") or "~") <= when <= (feeds[lg].get("end_date") or "")]
    if not eligible:
        known = (bool(covered) and len(covered) == len(relevant) and (not old_ids or explicit_day)
                 and all(not feeds[lg].get("stale") for lg in covered))
        text = (f"No {'live ' if intent == 'live' else ''}game listed" if known else "Scoreboard coverage is unavailable")
        return result(text+(f" for {teams[focus]}" if focus else "")+f" for {when}.",
                      "no_games" if known else "unavailable", leagues=relevant)
    if intent == "pregame":
        return result(f"A verified pregame record for {teams[focus]} on {when} is unavailable.",
                      "unavailable", eligible, relevant)
    if intent == "teams":
        names = sorted({s["full"] for g in eligible for s in (g["away"], g["home"])})
        return result(f"Teams on the {when} scoreboard include "+", ".join(names)+".", observations=eligible, leagues=relevant)
    if intent == "record":
        if len(eligible) != 1:
            return result(f"{teams[focus]} has multiple games on {when}. Which game did you mean?\n"+
                          "\n".join(f"Game {i}. "+_summary(g) for i, g in enumerate(eligible[:8], 1)),
                          "clarify", eligible, relevant)
        g = eligible[0]
        if g.get("result_conflict"):
            return result(_summary(g)+" The postgame record is unconfirmed.", "conflicting_evidence", [g], relevant)
        side = next(s for s in (g["away"], g["home"]) if s["id"] == focus[1])
        record = side.get("postgame_record")
        if g["state"] == "post" and g.get("completed") is True and isinstance(record, str) and RECORD.fullmatch(record):
            return result(f"{teams[focus]} finished that {when} game with a record of {record}. "+_summary(g),
                          observations=[g], leagues=relevant)
        return result(f"The verified postgame record for {teams[focus]} on {when} is unavailable. "+_summary(g),
                      "unavailable", [g], relevant)
    choosing = bool(focus and (pick or focus in prior.get("candidates", ())))
    lines = []
    for g in eligible[:20]:
        text = _summary(g)
        if g.get("result_conflict"):
            lines.append(text)
            continue
        if focus and (choosing or intent in ("win", "loss")):
            a, h = g["away"], g["home"]
            side, other = (a, h) if a["id"] == focus[1] else (h, a)
            if g["state"] == "post" and g.get("completed") is True and all(
                    re.fullmatch(r"\d{1,3}", str(s.get("score", ""))) for s in (side, other)):
                score, opp = int(side["score"]), int(other["score"])
                verb = "won" if score > opp else "lost" if score < opp else "tied"
                margin = f" by {abs(score-opp)}" if score != opp else ""
                text = f"{teams[focus]} {verb}{margin}. "+text
                observed = side.get("postgame_record")
                if choosing and isinstance(observed, str) and RECORD.fullmatch(observed):
                    text += f" Their verified postgame record was {observed}."
            else:
                text = "No confirmed final result. "+text
        elif intent == "win" and g.get("completed") and g["state"] == "post":
            a, h = g["away"], g["home"]
            if all(re.fullmatch(r"\d{1,3}", str(s.get("score", ""))) for s in (a, h)):
                x, y = int(a["score"]), int(h["score"])
                text = (f"{a['full'] if x > y else h['full']} won. " if x != y else "The teams tied. ") + text
        lines.append(text)
    if len(eligible) > len(lines):
        lines.append(f"{len(eligible)-len(lines)} more games are listed. Name a league or team to narrow the list.")
    heading = "Live scoreboard" if intent == "live" and not explicit_day else when
    outcome = "conflicting_evidence" if all(g.get("result_conflict") for g in eligible) else "answered"
    return result(heading+"\n"+"\n".join(lines), outcome, eligible, relevant)
