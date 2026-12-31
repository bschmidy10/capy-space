"""Routing and read-only transport for web searches while Shield is on.

Only explicitly scoped answer lookups can reach these fixed endpoints, plus the few result pages
that the same lookup's search returned (see open_page). Requests use fresh connections without
cookies, proxies, authentication or persistent caches. Only a page may redirect, within its own site.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable
from datetime import datetime, timedelta
import http.client
import json
import logging
import re
import ssl
import time
from threading import Event
from urllib.parse import quote, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests

import shieldpolicy
import webprivacy


log = logging.getLogger("web")
_STATUS = {"github": ("GitHub", "www.githubstatus.com"), "cloudflare": ("Cloudflare", "www.cloudflarestatus.com")}
_PATHS = {
    **{host: r"/api/v2/status\.json" for _, host in _STATUS.values()},
    "www.bing.com": r"/search",
    "support.apple.com": r"/en-us/100100",
    "html.duckduckgo.com": r"/html/",
    "api.duckduckgo.com": r"/",
    "news.google.com": r"/rss(?:/search)?",
    "en.wikipedia.org": r"/w/api\.php",
    "www.wikidata.org": r"/w/api\.php|/wiki/Special:EntityData/Q\d{1,12}\.json",
    "geocoding-api.open-meteo.com": r"/v1/search",
}
_CLOCK = re.compile(r"(?:(?:what(?:'s| is) (?:the )?(?:local |current )?time(?: is it)?|what time is it|"
                    r"(?:local |current )?time) (?:in|at) )([\w.' ,\-]{2,64}?)(?: right now| now| today)?[?!.]*$", re.I)
_EXPLICIT = re.compile(r"^(?:(?:hey[, ]+)?capy[, ]+)?(?:(?:can|could|would|will) you )?(?:please )?"
                       r"(?:search (?:the )?(?:web|internet|online)|web search|look (?:it |this |that )?up|"
                       r"check (?:the )?(?:web|internet)|google|browse (?:the )?(?:web|internet)|"
                       r"(?:deep )?research|find (?:on the web|online))\b", re.I)
_CHANGES = re.compile(r"\b(?:outages?|downtime|service status|service disruptions?|experiencing (?:issues|problems)|"
                      r"having (?:issues|problems)|new version|new release|still supported|end of (?:life|support)|"
                      r"in stock|live updates?|breaking news|next game|trading at|(?:is|are) .+ (?:working|online|offline|down))\b", re.I)
_SPORT = re.compile(r"\b(?:scores?|standings|playoffs?|next (?:home )?game|last game|play(?:ing)? (?:next|tonight|tomorrow|today)|"
                    r"(?:when (?:do|does)|who (?:do|does|are)|what time (?:do|does)) .{1,60} play(?:ing)?\b|"
                    r"(?:next|last) [\w.' -]{2,42} game|(?:what(?:'s| is) (?:the )?[\w.' -]{2,42} (?:season )?record)|"
                    r"(?:game|season) (?:start|record)|(?:do|will|are) .{1,52} play(?:ing)? (?:tonight|today|tomorrow)|(?:did .+ (?:win|lose)|how did .+ do (?:last night|today|yesterday))|(?:won|win|lost|beat|playing|game).*(?:game|night|today|tonight|yesterday)|"
                    r"(?:nhl|nba|nfl|mlb|wnba|mls) (?:schedule|games?|results?))\b", re.I)

# Opening hours, what's next, a named product's details, and picks for a named place ("best pizza in Dallas").
_HOLIDAY = (r"(?:new year['’]?s?|christmas|thanksgiving|easter|(?:labor|memorial|independence|presidents['’]?|mlk|veterans|columbus) day|"
            r"juneteenth|(?:the )?(?:4th|fourth) of july|july 4(?:th)?|black friday)")
_VENUE = re.compile(
    r"^(?!how many|.*\b(?:office|work(?:ing)?|sleep|screen|billable|credit|meeting) hours)(?:what(?:['’]s| are| is)? )?(?:the )?[\w.'’& -]{2,50}? hours"
    r"(?: (?:on|for|today|tonight|tomorrow|this|over|in|near)\b.{0,40})?[?.! ]*$|"
    rf"\b(?:open|opens|close|closes|closed)\b.{{0,24}}\b{_HOLIDAY}|"
    r"^(?!.*\b(?:this|that|his|her|its|their|asking|total)\b)(?:the )?[\w.'’-]+(?: [\w.'’-]+){1,6} (?:price|msrp)[?. ]*$|"
    r"^when(?:['’]s| is| are) (?:the )?next (?!.*\b(?:meeting|appointment|call|event|reminder|alarm|backup|stand-?up|class|shift|flight|task|deadline)\b)|"
    r"\b[a-z]{2,} ?[a-z]?\d{1,4}\b.{0,20}\b(?:battery life|specs?|price|cost|weight|dimensions|release date|warranty|features)\b|"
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


def stays_local(q, requested=False):
    """Why a question isn't searched, or None. Private details in a public question are removed, not refused."""
    return webprivacy.local(q, terms(q), requested or explicit(q))


def private(q):
    return stays_local(q) is not None


def _about_you(q, web):
    """A question about you ("will I be late today") starts a search only when you ask for one, as with Shield off."""
    return not explicit(q) and web.PERSONAL_RE.search(re.sub(r"\bUS\b", "", terms(q)).lower()) is not None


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
    if web.NEWS_RE.search(s):
        return "news"
    if _about_you(q, web):
        return None
    if _SPORT.search(s) and not re.search(r"\b(?:credit score|test scores?|exam score|game theory|video game)\b", s):
        return "web"
    if _VENUE.search(s):
        return "web"
    if (explicit(q) or web.RESEARCH_RE.search(q) or _CHANGES.search(s) or web.LIVE_RE.search(s)
            or web.FACT_RE.search(s) or web.live_public_kind(text)):
        return "web"
    return web.classify(text)


def preferred_route(q):
    """Explicit public lookups and dated public questions take priority over broad local keyword shortcuts."""
    if private(q):
        return False
    if explicit(q):
        return True
    if re.search(r"\b(?:i|i'm|i've|my|mine|we|our)\b", terms(q), re.I):
        return False
    return bool(_CLOCK.fullmatch(terms(q)) or _CHANGES.search(q)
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
    automatic = prefs.get("web_auto", True)
    closed = Event()
    deadline = time.monotonic() + 20
    def check():
        state = shieldpolicy.status()
        if (closed.is_set() or not state["enabled"] or not state["healthy"] or shieldpolicy.revision() != revision
                or prefs.get("config_recovery_required")
                or prefs.get("web_auto", True) != automatic
                or time.monotonic() >= deadline):
            raise PermissionError("Public search permission expired or was turned off.")
    check.pages = set()  # the result pages this lookup may open
    check()
    token = _active.set(check)
    try:
        yield
        check()
    finally:
        closed.set()
        _active.reset(token)


def allow_pages(urls):
    """Let the current lookup open these pages."""
    _active.get().pages.update(urls)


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
    """Authorize one fixed GET. Revalidate the Shield revision, DNS and TLS peer when sending."""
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
             if u.netloc in ("en.wikipedia.org", "www.wikidata.org") else "CapySpace/1.0 (public search)")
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


class _ReadPage(_Read):
    purpose = "Page from your web search"


_HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
_PRIVATE_HOST = re.compile(r"(?:^|\.)(?:localhost|local|internal|intranet|lan|home|corp|arpa|test|invalid|onion)$")
_PAGE_BYTES = 1_500_000


def page_address(url):
    """(host, target) of an ordinary public HTTPS page, or None."""
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        if (u.scheme != "https" or u.username is not None or u.password is not None or u.port not in (None, 443)
                or len(url) > 2048 or not _HOST.fullmatch(host) or _PRIVATE_HOST.search(host)):
            return None
    except ValueError:
        return None
    target = quote(u.path or "/", safe="/%:@!$&'()*+,;=~-._") + ("?" + quote(u.query, safe="/%:@!$&'()*+,;=~-._?") if u.query else "")
    return host, target


def _same_site(a, b):
    a, b = a.removeprefix("www."), b.removeprefix("www.")
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def open_page(web, url, timeout=3.0):
    """Read one result page of the current lookup. The address comes from the search results, never from page text or
    the model. DNS, the peer and the certificate get the same checks as a search provider. Nothing is stored."""
    check = _active.get()
    if (not check or url not in check.pages or getattr(shieldpolicy._local, "provider", None)
            or getattr(shieldpolicy._local, "off_only", False)):
        raise PermissionError("Only a result of the current search can be opened.")
    import certifi
    stop = time.monotonic() + timeout
    address, first = page_address(url), None
    for _ in range(3):
        left = stop - time.monotonic()
        if not address or left <= 0 or (first and not _same_site(first, address[0])):
            return None
        check()
        host, target = address
        first = first or host
        conn = http.client.HTTPSConnection(host, timeout=left, context=ssl.create_default_context(cafile=certifi.where()))
        headers = {"Host": host, "Accept-Encoding": "identity", "Accept": "text/html, text/plain;q=0.8", "Accept-Language": "en-US,en;q=0.8",
                   "User-Agent": "Mozilla/5.0 (compatible; CapySpace/1.0; +https://github.com/bschmidy10/capy-space)", "Connection": "close"}
        payload = ("GET " + target + " HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n").encode("ascii")
        try:
            with shieldpolicy._pinned_connection(_ReadPage(conn, check, payload)):
                conn.connect()
                conn.auto_open = False
                conn.request("GET", target, headers=headers)
                with conn.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308):
                        address = page_address(urljoin(f"https://{host}{target}", response.getheader("Location") or ""))
                        continue
                    kind = (response.getheader("Content-Type") or "").lower()
                    if response.status != 200 or not ("html" in kind or "text/plain" in kind):
                        return None
                    data = bytearray()
                    while len(data) < _PAGE_BYTES and time.monotonic() < stop:
                        part = response.read1(65536)
                        if not part:
                            break
                        data += part
            check()
        except PermissionError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            return None
        charset = re.search(r"charset=[\"']?([\w-]{2,20})", kind)
        try:
            text = data.decode(charset[1] if charset else "utf-8", "replace")
        except LookupError:
            text = data.decode("utf-8", "replace")
        return web.page_text(url, text, "text/plain" in kind)
    return None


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
    (r"^who (?:won|win|is winning) (?:the )?(?:last )?(.{2,50}?) (?:game|match)( last night| yesterday| today| tonight)?", r"\1 game final score\2"),
    (r"^did (?:the )?(.{2,50}?) (?:win|lose)( last night| yesterday| today| tonight)?", r"\1 game final score\2"),
    (r"^(?:when|who|what time) (?:do|does|are|is) (?:the )?(.{2,50}?) play(?:ing)?(?: next| today| tonight| tomorrow)?", r"\1 schedule next game"),
    (r"^(?:what time|when) (?:do|does|will|is) (?:the )?(.{2,50}?) (?:open|close)s?( today| tonight| tomorrow| (?:on|in) [\w'’., ]{3,40})?", r"\1 hours\2"),
    (r"^who won (?:the )?(?:most recent|latest|last) (.{2,50}?)", r"\1 winner"),
    (r"^who(?:['’]s| is| are) (?:the )?(?:current )?([a-z ]{3,40} of .{2,40}?)(?: now| today| right now)?", r"\1"),
    (r"^when (?:do|does|will|is|are) (?:the )?next (.{2,50}?) (?:start|begin)s?", r"when do the \1 start"),
    (r"^(?:what(?:['’]s| is) )?(?:the )?(?:current )?average (?:price of )?([a-z]+)(?: price| cost)s?\b(?: (?:in|for) (?:the )?(?:us|usa|united states|america))?(?: today| now| right now)?", r"\1 prices average"),
    (r"^what (?:are|is) (?:the )?(.{2,50}?)(?:['’]s?)? hours(?: (?:on|for) (.{3,40}?))?", r"\1 \2 hours"),
    (r"^(?:is|are|will) (?:the )?(.{2,50}?) (?:be )?open(?: on)? ((?:today|tonight|tomorrow|new|christ|thanks|easter|labor|memorial|independence|july|sun|mon|tue|wed|thu|fri|sat)[\w'’ ]{0,30}?)", r"\1 \2 hours"),
    (r"^(?:the )?([a-z]+) (?:opening )?hours in (?!the |january|february|march|april|may|june|july|august|sept|octo|nove|dece)([\w'’., ]{3,40}?)", r"\2 \1 hours"),
    (r"^when did (.{2,40}?) (?:become|take over as|start as) (?:the )?(.{2,60}?)", r"\1 \2"),
    (r"^how much (?:is|does|do|are) (?:an? |the )?(.{2,60}?)(?: cost)?", r"\1 price"),
)]


def engine_terms(q):
    """Common questions as the words result pages use. Bing reads "who won the Cowboys game" as the Korean won."""
    for pattern, words in _REPHRASE:
        m = pattern.match(q)
        if m:
            q = " ".join(m.expand(words).split())
            break
    if re.search(r"\bhours\b", q):  # "Costco hours tomorrow" finds the usual ones when tomorrow is a holiday
        day = datetime.now() + timedelta(days=bool(re.search(r"\btomorrow\b", q, re.I)))
        holiday = {(1, 1): "new year's day", (7, 4): "july 4", (12, 24): "christmas eve", (12, 25): "christmas day",
                   (12, 31): "new year's eve"}.get((day.month, day.day))
        q = re.sub(r"\b(?:today|tomorrow)\b", holiday, q, flags=re.I) if holiday else re.sub(r" (today|tomorrow) hours$", r" hours \1", q)
    return q


def _add_pages(web, query, sources, blocks, deep, days=(), today=None):
    """Open the top results and add their matching passages to the source blocks. Returns how many were read."""
    from concurrent.futures import wait
    check = _active.get()
    wanted = [i for i, s in enumerate(sources) if urlsplit(s["url"]).hostname not in ("news.google.com", "en.wikipedia.org")
              and not web.SKIP_SITES.search(s["url"]) and page_address(s["url"])][:6 if deep else 5]
    if not check or not wanted:
        return 0
    allow_pages(sources[i]["url"] for i in wanted)
    jobs = {web.POOL.submit(open_page, web, sources[i]["url"], 5.0 if deep else 3.0): i for i in wanted}
    done, pending = wait(jobs, timeout=5.5 if deep else 3.3)
    for job in pending:
        job.cancel()
    read = [(jobs[job], job.result()) for job in done if not job.exception() and job.result()]
    read.sort(key=lambda r: r[0])
    if days:
        read = [(i, dict(page, text=web.only_days(page["text"], days, today))) for i, page in read]
    for i, page in read:
        head, _, rest = blocks[i].partition("\n")
        if page.get("date"):
            head = head.partition(", from 20")[0] + web.age_note(page["date"])
        blocks[i] = head + web.used_note(query, page["text"]) + "\n" + rest
    for n, passage in web.passages(query, [page for _, page in read], k=10 if deep else 5, per_page=2):
        blocks[read[n][0]] += "\n...\n" + passage[:1000]
    return len(read)


def _search(web, query, deep):
    """The engines used with Shield off, plus DuckDuckGo's result page and, when it differs, Bing in result-page words."""
    from concurrent.futures import wait
    words = engine_terms(query)
    extra = [(words, web.POOL.submit(web.bing, words))] if words != query else []
    extra.append((words, web.POOL.submit(_duck, web, words)))
    hits = web.search_all(query, "", deep)
    wait([job for _, job in extra], timeout=1.5)
    found = []
    for q, job in extra:
        error = job.exception() if job.done() else "timeout"
        raw = [] if error else job.result() or []
        found.append([h for h in raw if web.relevant(h, q)])
        log.info("extra search: %d of %d results kept%s", len(found[-1]), len(raw),
                 "" if not error else f" ({error if isinstance(error, str) else type(error).__name__})")
    return web.exact_first((found[0][:5] if len(found) > 1 else []) + hits + found[-1], query)


def snippets(web, q, deep, more=(), look_for="", days=(), today=None):
    """Parallel, keyless public searches, then the passages of the top pages that match the question."""
    query = web.search_terms(terms(q))
    limit = 10 if deep else 6
    sources, blocks, seen = [], [], set()
    hits = _search(web, query, deep)
    if more:
        hits = web.forecasts_first(hits + web._wordings(more), "10 day" in " ".join(more))
    for hit in hits:
        try:
            url = hit["url"]
            u = urlsplit(url)
            if u.scheme != "https" or not u.hostname or u.username or u.password or url in seen or len(url) > 2048:
                continue
            snippet = (hit.get("_page") or {}).get("text") or hit.get("snippet") or ""
            title = " ".join(hit["title"].split())[:200]
            if not title or not snippet:
                continue
            seen.add(url)
            n = len(sources) + 1
            sources.append(dict(_source(u.hostname.removeprefix("www."), url, title), n=n))
            blocks.append(f"[{n}] {title} ({u.hostname}){web.age_note(snippet=snippet)}\n" + " ".join(snippet.split())[:750])
            if n >= limit:
                break
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    read = _add_pages(web, f"{query} {look_for}".strip(), sources, blocks, deep, days, today)
    if not deep:
        sources, blocks = web.without_old(q, sources, blocks)
    best = web.one_forecast(blocks, days, today) if days and not deep else None
    if best is not None:  # one forecast, so that two that disagree can't be blended
        sources, blocks = [dict(sources[best], n=1)], [web.for_days(blocks[best], days)]
    return {"sources": sources, "context": "\n\n".join(blocks), "read": read}
