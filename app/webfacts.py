"""News, markets and facts for websearch: Google News RSS, Yahoo Finance / CoinGecko / Frankfurter, Wikipedia
and Wikidata.

This file is part of the websearch module (see moduleparts). Names shared with websearch are read through ``web``,
the websearch module that loaded this file, so a patch or assignment on websearch reaches every caller, as when this
was one file. That includes this file's own functions, classes and the EMBED/PREFS hooks; its constants are used
directly.
"""
from __future__ import annotations

import html as htmllib
import re
import time
from datetime import datetime, timezone

import moduleparts
import requests

web = moduleparts.owner(__name__)
__all__ = ["BROAD_MARKET_RE", "COIN_SYMBOL", "CRYPTO", "CURRENCIES", "INDEXES", "MARKET_RE", "NEWS_RE",
           "_FACT_PATTERNS", "_ROLES", "_ROLE_ALT", "_fx", "_quote", "_wd_current", "_wd_entity", "_wd_label",
           "_wd_year", "fact_question", "markets", "news", "wiki", "wikidata_fact"]


# --------------------------------------------------------------------------- news (Google News RSS)

NEWS_RE = re.compile(r"\b(news|headlines?|breaking|what'?s happening|what is happening|what happened|latest on|update on|updates on|"
                     r"stories|story about|reports? (on|about))\b")


def news(q: str) -> dict:
    s = re.sub(r"[^\w\s'&.-]", " ", q.lower())
    topic = " ".join(w for w in s.split() if w not in web.STOP and w not in
                     {"news", "headlines", "headline", "breaking", "happening", "happened", "stories", "story", "top", "update",
                      "updates", "anything", "going", "world", "me", "the", "whats", "what's", "on", "about", "latest"}).strip()
    if topic:
        x = web.fetch("https://news.google.com/rss/search", {"q": f"{topic} when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
                  ttl=web._ttl("news", 300), as_json=False, headers=web.BROWSER, timeout=5)
    else:
        x = web.fetch("https://news.google.com/rss", {"hl": "en-US", "gl": "US", "ceid": "US:en"}, ttl=web._ttl("news", 300), as_json=False,
                  headers=web.BROWSER, timeout=5)
    items = []
    for it in re.findall(r"<item>(.*?)</item>", x, re.S)[:10]:
        g = lambda tag: htmllib.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", it, re.S) or [None, ""])[1])).strip()  # noqa: E731
        title, src = g("title"), g("source")
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            dt = datetime.strptime(g("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc)
            age = web._ago(dt)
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
    j = web.fetch("https://api.frankfurter.app/latest", {"from": a, "to": b}, ttl=1800, timeout=4)
    rate = j["rates"][b]
    item = {"name": f"{a} → {b}", "symbol": f"{a}{b}", "price": round(amt * rate, 4 if amt * rate < 10 else 2), "currency": b,
            "note": f"{amt:g} {a} at {rate:.4f} (ECB reference rate, {j['date']})"}
    return {"cards": [{"type": "quote", "items": [item]}], "answer": f"{amt:g} {a} is {item['price']:,} {b} (ECB reference rate {rate:.4f}, {j['date']}).",
            "text": f"Exchange rate (ECB via Frankfurter, {j['date']}): {amt:g} {a} = {item['price']} {b} (rate {rate:.4f})."}


def _quote(symbol: str) -> dict | None:
    j = web.fetch(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}", {"range": "1d", "interval": "15m"}, ttl=30,
              headers=web.BROWSER, timeout=4)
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
    fx = web._fx(q)
    if fx:
        return fx
    items = []
    coins = list(dict.fromkeys(CRYPTO[w] for w in re.findall(r"[a-z]+", s) if w in CRYPTO))
    if coins:
        j = web.fetch("https://api.coingecko.com/api/v3/simple/price", {"ids": ",".join(coins), "vs_currencies": "usd",
                                                                     "include_24hr_change": "true"}, ttl=30, timeout=4)
        for c in coins:
            if c in j:
                items.append({"name": c.replace("-2", "").title(), "symbol": COIN_SYMBOL.get(c, c.upper()[:5]), "price": j[c]["usd"], "currency": "USD",
                              "pct": round(j[c].get("usd_24h_change") or 0, 2), "note": "24 h change"})
    for name, sym in INDEXES.items():
        if re.search(rf"(?<![\w&]){re.escape(name)}(?![\w&])", s) and all(i["symbol"] != sym for i in items):
            items.append(web._quote(sym))
            break
    if not items and BROAD_MARKET_RE.search(s):  # "how's the stock market doing?" -> the big three indexes
        items = list(web.POOL.map(web._quote, ("^GSPC", "^DJI", "^IXIC")))
    if not items:
        tick = re.findall(r"\$([A-Z]{1,5})\b", q) or re.findall(r"\b([A-Z]{2,5})\b(?=\s+(?:stock|shares|price))", q)
        name = None
        if not tick:
            m = re.search(r"(?:price of|how much is|how's|how is|stock price (?:of|for)|shares of|market cap of)\s+([\w .&'-]+?)(?:\s+(?:stock|shares|today|now|trading|doing|worth)\b|[?!.]|$)", s) \
                or re.search(r"([\w .&'-]+?)\s+(?:stock|shares|share price|stock price)\b", s)
            name = m and m.group(1).strip()
            name = name and re.sub(r"^(the|a|an|what is|what's|whats|how is|how's)\s+", "", name)
        if name:
            j = web.fetch("https://query1.finance.yahoo.com/v1/finance/search", {"q": name, "quotesCount": 3, "newsCount": 0}, ttl=86400,
                      headers=web.BROWSER, timeout=4, disk=True)
            tick = [x["symbol"] for x in j.get("quotes", []) if x.get("quoteType") in ("EQUITY", "ETF", "INDEX", "MUTUALFUND")][:1]
        for t in tick[:3]:
            try:
                items.append(web._quote(t))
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
    answer = web.templated("markets", "quote", facts) or (("; ".join(say(i) for i in items) + ".") if len(items) <= 3 else "")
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
    j = web.fetch("https://en.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": s, "format": "json",
                                                     "srlimit": 1}, ttl=86400, timeout=3, disk=True)
    hits = j.get("query", {}).get("search", [])
    if not hits:
        return None
    title = hits[0]["title"]
    sm = web.fetch("https://en.wikipedia.org/api/rest_v1/page/summary/" + title.replace(" ", "_"), ttl=86400, timeout=3, disk=True)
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
        if not ent or web.PERSONAL_RE.search(ent) or len(ent) > 60:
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
    return web.fetch(f"https://www.wikidata.org/wiki/Special:EntityData/{eid}.json", ttl=86400, timeout=5, disk=True)["entities"][eid]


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
    fq = web.fact_question(q)
    if not fq or re.search(r"\b(?:was|were|former|previous|before|after|as of|in (?:19|20)\d\d)\b", q, re.I):
        return None
    # Head of state/government and chair do not establish a more specific title.
    if fq["say"] in {"president", "governor", "mayor", "prime minister", "head of state"}:
        return None
    j = web.fetch("https://www.wikidata.org/w/api.php", {"action": "wbsearchentities", "search": fq["ent"], "language": "en",
                                                     "format": "json", "limit": 4, "type": "item"}, ttl=86400, timeout=4, disk=True)
    candidates = [c for c in j.get("search", []) if fq["ent"].casefold() in
                  {str(c.get("label", "")).casefold(), str((c.get("match") or {}).get("text", "")).casefold()}]
    if len(candidates) != 1:
        return None
    cand = candidates[0]
    try:
        e = web._wd_entity(cand["id"])
    except (KeyError, requests.RequestException):
        return None
    for prop in fq["props"]:
        claims = e.get("claims", {}).get(prop, [])
        eligible = [c for c in claims if c.get("rank") in ("preferred", "normal") and c.get("mainsnak", {}).get("datavalue")]
        if prop not in ("P1082", "P112"):
            today = datetime.now(timezone.utc).date().isoformat()
            dated = [(web._wd_current(c, today), c) for c in eligible]
            if any(active is None for active, _ in dated):
                return None
            eligible = [c for active, c in dated if active]
        best = [c for c in eligible if c["rank"] == "preferred"] or eligible
        if not best:
            continue
        name = web._wd_label(e) or cand.get("label") or fq["ent"].title()
        url = f"https://www.wikidata.org/wiki/{cand['id']}"
        src = [{"title": f"{name} - Wikidata", "url": url, "site": "wikidata.org", "snippet": cand.get("description", "")}]
        if prop == "P1082":
            c = sorted(best, key=lambda c: web._wd_year(c, "P585"))[-1]
            n = int(float(c["mainsnak"]["datavalue"]["value"]["amount"]))
            yr = web._wd_year(c, "P585")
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
                lab = web._wd_label(web._wd_entity(v["id"]))
            except Exception:
                lab = None
            if not lab:
                return None
            starts = {web._wd_year(x, "P580") for x in best if x["mainsnak"]["datavalue"]["value"] == v}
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
