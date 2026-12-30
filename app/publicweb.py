"""Routing and read-only transport for the separate public search opt-in.

Only explicitly scoped answer lookups can reach these fixed endpoints. A result URL is
never fetched by this transport. Provider requests use fresh connections without cookies,
proxies, authentication, redirects or persistent search-page caches.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable
from datetime import datetime
import http.client
import json
import re
import ssl
import time
from threading import Event
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

import requests

import shieldpolicy


_STATUS = {"github": ("GitHub", "www.githubstatus.com"), "cloudflare": ("Cloudflare", "www.cloudflarestatus.com")}
_PATHS = {
    **{host: r"/api/v2/status\.json" for _, host in _STATUS.values()},
    "www.bing.com": r"/search",
    "support.apple.com": r"/en-us/100100",
    "html.duckduckgo.com": r"/html/",
    "news.google.com": r"/rss(?:/search)?",
    "en.wikipedia.org": r"/w/api\.php",
    "geocoding-api.open-meteo.com": r"/v1/search",
    "api.open-meteo.com": r"/v1/forecast",
    "api.coingecko.com": r"/api/v3/simple/price",
    "api.frankfurter.app": r"/latest",
    "query1.finance.yahoo.com": r"/(?:v1/finance/search|v8/finance/chart/[\w^=.-]{1,25})",
}
_CLOCK = re.compile(r"(?:(?:what(?:'s| is) (?:the )?(?:local |current )?time(?: is it)?|what time is it|"
                    r"(?:local |current )?time) (?:in|at) )([\w.' ,\-]{2,64}?)(?: right now| now| today)?[?!.]*$", re.I)
_EXPLICIT = re.compile(r"^(?:(?:hey[, ]+)?capy[, ]+)?(?:(?:can|could|would|will) you )?(?:please )?"
                       r"(?:search (?:the )?(?:web|internet|online)|web search|look (?:it |this |that )?up|"
                       r"check (?:the )?(?:web|internet)|google|browse (?:the )?(?:web|internet)|"
                       r"(?:deep )?research|find (?:on the web|online))\b", re.I)
_PRIVATE = re.compile(
    r"\b(?:my|mine|our|ours|we|i|myself|inbox|clipboard|screenshots?|myrecall|pass(?:word|code)s?|secrets?|"
    r"api[ _-]?keys?|access[ _-]?tokens?|private|confidential|internal|localhost|file://|browsing history|"
    r"screen history|(?:current|this|attached|selected|active) (?:page|window|document|file|screen|selection|image)|"
    r"meetings?|transcripts?|invoices?|bank account|social security|messages?|e-?mails?|calendar|"
    r"clients?|customers?|coworker|colleague|support ticket|ticket #|saved (?:chats?|notes?|files?)|(?:this|that|the) (?:attachment|file|chat|conversation)|"
    r"home address|phone number|near me|account number)\b|/(?:users|home)/"
    r"|@|\\|://|(?:\d{1,3}\.){3}\d{1,3}|\b[\w-]+\.(?:local|internal|lan)\b|(?:\d[\s.()\-]*){9,}|[\r\n]", re.I)
_LOCAL = re.compile(r"^(?:(?:can|could|would) you )?(?:please )?(?:draft|write|rewrite|rephrase|edit|translate|"
                    r"compose|summari[sz]e|remember|forget|respond to|reply to|send|create|make|open|turn (?:on|off))\b"
                    r"|\b(?:without (?:searching|browsing|the web)|(?:do not|don't|never) (?:search|browse|go online|use the web)|offline only)\b", re.I)
_CHANGES = re.compile(r"\b(?:outages?|downtime|service status|service disruptions?|experiencing (?:issues|problems)|"
                      r"having (?:issues|problems)|new version|new release|still supported|end of (?:life|support)|"
                      r"in stock|live updates?|breaking news|next game|trading at|(?:is|are) .+ (?:working|online|offline|down))\b", re.I)
_SPORT = re.compile(r"\b(?:scores?|standings|playoffs?|next (?:home )?game|last game|play(?:ing)? (?:next|tonight|tomorrow|today)|"
                    r"(?:when (?:do|does)|who (?:do|does|are)|what time (?:do|does)) .{1,60} play(?:ing)?\b|"
                    r"(?:next|last) [\w.' -]{2,42} game|(?:what(?:'s| is) (?:the )?[\w.' -]{2,42} (?:season )?record)|"
                    r"(?:game|season) (?:start|record)|(?:do|will|are) .{1,52} play(?:ing)? (?:tonight|today|tomorrow)|(?:did .+ (?:win|lose)|how did .+ do (?:last night|today|yesterday))|(?:won|win|lost|beat|playing|game).*(?:game|night|today|tonight|yesterday)|"
                    r"(?:nhl|nba|nfl|mlb|wnba|mls) (?:schedule|games?|results?))\b", re.I)

# Opening hours, and picks for a named place ("best pizza in Dallas").
_VENUE = re.compile(
    r"\bwhat time (?:do|does|will|is) .{2,60}\b(?:open|close)\b|\bwhen (?:do|does|will) (?:the )?[\w.'’& -]{2,50} (?:open|close)\b|"
    r"\b(?:opening|closing|store|business|holiday) hours\b|\bis [\w.'’& -]{2,50} open (?:on|today|tonight|tomorrow|late|now)\b|"
    r"\b(?:best|top|good|great|cheap|find|recommend|where|any|nice)\b.{0,30}\b(?:restaurants?|pizza|pizzerias?|sushi|barbecue|bbq|burgers?|"
    r"steak(?:house)?s?|seafood|tacos?|ramen|coffee(?: shops?)?|caf[eé]s?|brunch|breakfast|lunch|dinner|food|bars?|hotels?|museums?|"
    r"things to do|places to (?:eat|stay|visit|go))\b.{0,20}\b(?:in|near|around)\s+(?!(?:an?|the|my|our|your|this|that|general)\b)[a-z]", re.I)


def explicit(q):
    return bool(_EXPLICIT.search(q.strip()) or re.search(r"\b(?:on the web|on the internet|search online)[?.! ]*$", q, re.I))


def terms(q):
    s = re.sub(r"^(?:(?:hey[, ]+)?capy[, ]+)?(?:(?:can|could|would|will) you )?(?:please )?"
               r"(?:tell me (?:if )?|show me |find me |give me )?", "", q.strip(), flags=re.I)
    s = _EXPLICIT.sub("", s).strip(" :")
    s = re.sub(r"^(?:for )?how (?:do|can|should) I ", "how to ", s, flags=re.I)
    return re.sub(r"^for\s+|\s+(?:for me|please|on the web|on the internet)[?.! ]*$", "", s, flags=re.I).strip()


def private(q):
    query = terms(q)
    return (len(q) > 320 or _PRIVATE.search(query) is not None or _LOCAL.search(q.strip()) is not None
            or re.search(r"\b(?:[Mm]e|us)\b", query) is not None)


def status_service(q):
    m = re.fullmatch(r"(?:(?:is|are) (?:the )?)?(github|cloudflare)(?: service)? (?:down|up|offline|online|"
                     r"operational|working|having (?:issues|problems)|experiencing (?:issues|an outage)|status|outages?)"
                     r"(?: right now| now| today)?[?!.]*", q, re.I)
    return _STATUS.get(m[1].lower()) if m else None


def public_kind(q, web):
    """Classify without reading personal preferences or contacting providers."""
    if private(q) or web._CREATIVE.match(q.strip()):
        return None
    text = terms(q)
    s = text.lower()
    if not s:
        return None
    if status_service(text) or _CLOCK.fullmatch(text) or _APPLE.fullmatch(text.replace("’", "'")):
        return "web"
    if web.historical_weather_route(text) == "recall":
        return None
    if web.WEATHER_RE.search(s) and not re.search(r"\b(?:cold brew|heat pump|rain check|hot dog|cold call|weather app)\b", s):
        if web.WEATHER_PERIOD_RE.search(s) or web.weather_place(text) or re.search(r"\b(?:weather|forecast|temperature)\b", s):
            return "weather"
    if web.MARKET_RE.search(s) or web._fx_like(s):
        return "markets"
    if _SPORT.search(s) and not re.search(r"\b(?:credit score|test scores?|exam score|game theory|video game)\b", s):
        return "web"
    if _VENUE.search(s):
        return "web"
    if web.NEWS_RE.search(s):
        return "news"
    if (explicit(q) or web.RESEARCH_RE.search(q) or _CHANGES.search(s) or web.LIVE_RE.search(s)
            or web.FACT_RE.search(s) or web.live_public_kind(text)):
        return "web"
    return None


def preferred_route(q):
    """Explicit public lookups and dated public questions take priority over broad local keyword shortcuts."""
    if private(q):
        return False
    return bool(explicit(q) or _CLOCK.fullmatch(terms(q)) or _CHANGES.search(q)
                or re.search(r"\b(?:stock|shares?|trading at|exchange rate|headlines?|service status)\b", q, re.I)
                or re.search(r"\b(?:latest|current|newest|new) (?:version|release|release notes|prices?|specs?)\b", q, re.I))


# Only websearch's worker pool inherits the current, time-bounded public lookup.
_active: ContextVar[Callable[[], None] | None] = ContextVar("capy_public_lookup", default=None)


class SearchPool(ThreadPoolExecutor):
    def submit(self, fn, /, *args, **kwargs):
        grant = _active.get()
        if grant is None:
            return super().submit(fn, *args, **kwargs)
        def scoped():
            token = _active.set(grant)
            try:
                grant()
                return fn(*args, **kwargs)
            finally:
                _active.reset(token)
        return super().submit(scoped)


def active():
    return _active.get() is not None


@contextmanager
def authorized(prefs):
    shieldpolicy.install()
    revision = shieldpolicy.revision()
    closed = Event()
    deadline = time.monotonic() + 15
    def check():
        state = shieldpolicy.status()
        if (closed.is_set() or not state["enabled"] or not state["healthy"] or shieldpolicy.revision() != revision
                or prefs.get("shield_web") is not True or prefs.get("config_recovery_required")
                or time.monotonic() >= deadline):
            raise PermissionError("Public search permission expired or was turned off.")
    check()
    token = _active.set(check)
    try:
        yield
        check()
    finally:
        closed.set()
        _active.reset(token)


class _Read(shieldpolicy._Provider):
    purpose = "Public web search"

    def __init__(self, conn, check, payload):
        super().__init__(conn, check)
        self.payload = payload

    def allow_write(self, data):
        if self.payload is None or bytes(data) != self.payload:
            return False
        self.payload = None
        return True


def fetch(url, params, as_json, timeout):
    """Authorize one fixed GET. Revalidate opt-in, Shield revision, DNS and TLS peer when sending."""
    check = _active.get()
    u = urlsplit(url)
    if (not check or u.scheme != "https" or not re.fullmatch(_PATHS.get(u.netloc, r"(?!)"), u.path)
            or u.query or u.fragment or ".." in u.path or getattr(shieldpolicy._local, "provider", None)
            or getattr(shieldpolicy._local, "off_only", False)):
        raise PermissionError("This request is outside the public web allowlist.")
    check()
    target = u.path + ("?" + urlencode(params) if params else "")
    if len(target) > 4096:
        raise PermissionError("Search query is too long.")
    import certifi
    tls = ssl.create_default_context(cafile=certifi.where())
    conn = http.client.HTTPSConnection(u.netloc, timeout=min(timeout, 6), context=tls)
    agent = ("CapySpace/1.0 (https://github.com/bschmidy10/capy-space; public search)"
             if u.netloc == "en.wikipedia.org" else "CapySpace/1.0 (public search)")
    headers = {"Host": u.netloc, "Accept-Encoding": "identity", "User-Agent": agent,
               "Accept": "application/json" if as_json else "text/html, application/rss+xml, application/xml", "Connection": "close"}
    payload = ("GET " + target + " HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n").encode("ascii")
    try:
        with shieldpolicy._pinned_connection(_Read(conn, check, payload)):
            conn.connect()
            conn.auto_open = False
            conn.request("GET", target, headers=headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise requests.RequestException("Search provider did not return a result.")
                data = response.read(2_500_001)
                if len(data) > 2_500_000:
                    raise requests.RequestException("Search response too large.")
        check()
        return json.loads(data) if as_json else data.decode("utf-8", "replace")
    except PermissionError:
        raise
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise requests.RequestException("No usable response from provider.") from exc


def _source(site, url, title=None):
    return {"n": 1, "site": site, "title": title or site, "url": url}


_APPLE = re.compile(
    r"(?:(?:what(?:'s| is)|which is) (?:the )?|(?:the )?)?"
    r"(?:(?:latest|newest|current|most recent) (?:stable |public )?(?:(?:release|version|update) (?:of|for) )?"
    r"(macos|ios|ipados|watchos|tvos|visionos)(?: (?:version|release|update))?|"
    r"(macos|ios|ipados|watchos|tvos|visionos) (?:latest|newest|current) (?:version|release|update))"
    r"(?: right now| today)?[?!. ]*", re.I)


def apple_version(match, web):
    """Only Apple's explicit current-release statement. The first table row may be a security backport."""
    from html import unescape
    url = "https://support.apple.com/en-us/100100"
    raw = web.fetch(url, as_json=False)
    text = " ".join(unescape(re.sub(r"<[^>]*>", " ", raw)).split())
    name = next(x for x in ("macOS", "iOS", "iPadOS", "tvOS", "watchOS", "visionOS")
                if x.lower() == (match[1] or match[2]).lower())
    label = r"iOS and iPadOS" if name in ("iOS", "iPadOS") else name
    found = re.search(r"\blatest version of (?:" + label + "|" + name + r") is (\d{1,3}(?:\.\d{1,3}){1,3})(?!\d|\.\d)", text, re.I)
    if not found:
        return {"need": "Apple's release page didn't confirm the current version.", "reason": "absent_evidence"}
    answer = f"Apple lists {name} {found[1]} as the latest release."
    return {"answer": answer, "text": answer, "sources": [_source("Apple Support", url, "Apple security releases")], "intent": "direct"}


def direct(q, web):
    """Use a primary source for status, and a public timezone plus the local clock for world time."""
    query = terms(q)
    apple = _APPLE.fullmatch(query.replace("’", "'"))
    if apple:
        return apple_version(apple, web)
    service = status_service(query)
    clock = _CLOCK.fullmatch(query)
    if service:
        name, host = service
        data = web.fetch(f"https://{host}/api/v2/status.json")
        status = data["status"]
        if status["indicator"] not in {"none", "minor", "major", "critical", "maintenance"}:
            raise ValueError("Unrecognized service status")
        message = " ".join(str(status.get("description") or "").split())[:180]
        if not message:
            raise ValueError("Missing service status")
        answer = f"{name} reports “{message}”."
        source = _source(name + " Status", f"https://{host}/")
    elif clock:
        place = web.geocode(clock[1].strip())
        if not place or not place.get("timezone"):
            return {"need": "Which city and country should I check?", "reason": "ambiguous_identity"}
        now = datetime.now(ZoneInfo(place["timezone"]))
        label = ", ".join(dict.fromkeys(x for x in (place["name"], place["region"], place["country"]) if x))
        answer = f"In {label} it’s {now:%I:%M %p %Z} on {now:%A, %B %d}.".replace("it’s 0", "it’s ")
        source = _source("Open-Meteo", "https://open-meteo.com/en/docs/geocoding-api", "Time zone · " + place["timezone"])
    else:
        return None
    return {"answer": answer, "text": answer, "sources": [source], "intent": "direct"}


def _duck(web, q):
    from html import unescape
    from urllib.parse import parse_qs
    raw = web.fetch("https://html.duckduckgo.com/html/", {"q": q}, as_json=False, timeout=4)
    results = []
    def plain(v):
        return " ".join(unescape(re.sub("<[^>]+>", " ", v)).split())
    for part in raw.split('class="result__a"')[1:12]:
        m = re.search(r'href="([^"]+)"[^>]*>(.*?)</a>', part, re.S)
        snippet = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', part, re.S)
        if not m or not snippet:
            continue
        url = unescape(m[1])
        parsed = urlsplit(url)
        if parsed.hostname in ("duckduckgo.com", "www.duckduckgo.com") and parsed.path.startswith("/l/"):
            url = parse_qs(parsed.query).get("uddg", [""])[0]
        results.append({"title": plain(m[2]), "url": url, "site": urlsplit(url).hostname, "snippet": plain(snippet[1])})
    return results


_REPHRASE = [(re.compile(p + r"[?!. ]*$", re.I), r) for p, r in (
    (r"^who (?:won|win|is winning) (?:the )?(.{2,50}?) (?:game|match)( last night| yesterday| today| tonight)?", r"\1 game final score\2"),
    (r"^did (?:the )?(.{2,50}?) (?:win|lose)( last night| yesterday| today| tonight)?", r"\1 game final score\2"),
    (r"^(?:when|who|what time) (?:do|does|are|is) (?:the )?(.{2,50}?) play(?:ing)?(?: next| today| tonight| tomorrow)?", r"\1 schedule next game"),
    (r"^what time (?:do|does|will|is) (?:the )?(.{2,50}?) (?:open|close)s?( today| tonight| tomorrow)?", r"\1 hours\2"),
    (r"^how much (?:is|does|do|are) (?:an? |the )?(.{2,60}?)(?: cost)?", r"\1 price"),
)]


def engine_terms(q):
    """Common questions as the words result pages use. Bing reads "who won the Cowboys game" as the Korean won."""
    for pattern, words in _REPHRASE:
        m = pattern.match(q)
        if m:
            return " ".join(m.expand(words).split())
    return q


def snippets(web, q, deep):
    """Parallel, keyless public searches. Only snippets with evidence are shown to the model."""
    from concurrent.futures import wait
    query = web.search_terms(terms(q))
    fresh = web._needs_fresh_page(query) or bool(_CHANGES.search(query))
    query = engine_terms(query)
    jobs = [web.POOL.submit(web.bing, query), web.POOL.submit(_duck, web, query)]
    if fresh or deep:
        jobs.append(web.POOL.submit(web.news_results, query + (" when:2d" if fresh else ""), 4))
    if not fresh:
        jobs.append(web.POOL.submit(web.wiki_pages, query, 2))
    done, pending = wait(jobs, timeout=6 if deep else 4.5)
    for job in pending:
        job.cancel()
    sources, blocks, seen = [], [], set()
    for job in jobs:
        if job not in done or job.exception():
            continue
        for hit in job.result() or []:
            try:
                url = hit["url"]
                u = urlsplit(url)
                if u.scheme != "https" or not u.hostname or u.username or u.password or url in seen or len(url) > 2048:
                    continue
                snippet = (hit.get("_page") or {}).get("text") or hit.get("snippet") or ""
                title = " ".join(hit["title"].split())[:200]
                if (not title or not snippet or not web.relevant(dict(hit, snippet=snippet[:900]), query)
                        or (hit.get("_noread") and fresh and not re.search(r"\b(?:just now|\d+\s*(?:m|h|min|hour)s? ago|1\s*d ago)\b", snippet, re.I))):
                    continue
                seen.add(url)
                n = len(sources) + 1
                sources.append(dict(_source(u.hostname.removeprefix("www."), url, title), n=n))
                blocks.append(f"[{n}] {title} ({u.hostname})\n" + " ".join(snippet.split())[:750])
                if n >= (10 if deep else 5):
                    break
            except (ValueError, TypeError, AttributeError, KeyError):
                continue
        if len(sources) >= (10 if deep else 5):
            break
    return {"sources": sources, "context": "\n\n".join(blocks), "read": 0}


def add_sources(info):
    """Name structured feeds even when an answer was produced without a model."""
    if info.get("need") or info.get("sources") or not (info.get("context") or info.get("answer")):
        return
    if info["kind"] == "weather":
        info["sources"] = [_source("Open-Meteo", "https://open-meteo.com/", "Forecast and observations")]
    if info["kind"] == "markets":
        if any("ECB reference rate" in i.get("note", "") for c in info.get("cards", []) for i in c.get("items", [])):
            info["sources"] = [_source("Frankfurter", "https://frankfurter.dev/")]
        elif any("change" in i for c in info.get("cards", []) for i in c.get("items", [])):
            info["sources"] = [_source("Yahoo Finance", "https://finance.yahoo.com/")]
        else:
            info["sources"] = [_source("CoinGecko", "https://www.coingecko.com/")]
