"""Web results for websearch: Bing, Brave, Wikipedia search, page reading and passage ranking.

This file is part of the websearch module (see moduleparts). Names shared with websearch are read through ``web``,
the websearch module that loaded this file, so a patch or assignment on websearch reaches every caller, as when this
was one file. That includes this file's own functions, classes and the EMBED/PREFS hooks; its constants are used
directly.
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import html as htmllib
import logging
import math
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

import moduleparts
import requests
import shieldpolicy

web = moduleparts.owner(__name__)
log = logging.getLogger("web")
__all__ = ["EMBED", "JUNK", "PREFS", "SKIP_SITES", "_Text", "_bing_url", "_fast_search", "_lines_together", "_plain_change", "age_note", "lacks_answer", "one_forecast", "other_words", "page_date", "used_note", "for_days", "without_old", "_needs_fresh_page", "_wordings", "bing",
           "brave", "gather", "instant", "news_results", "page_text", "passages", "personalize", "read", "_about_days", "_with_unit", "exact_first", "fewer_words", "only_days", "forecasts_first", "relevant", "search_all",
           "search_terms", "wiki_pages"]


_WEEKDAYS = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?"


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
    def ask():
        return web.fetch("https://www.bing.com/search", {"q": q, "setlang": "en", "cc": "US", "count": 15}, ttl=600, as_json=False,
                         headers=web.BROWSER, timeout=4)
    try:
        page = ask()
    except requests.RequestException:  # one dropped request shouldn't lose the answer
        page = ask()
    out = []
    for blk in page.split('<li class="b_algo"')[1:]:
        a = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not a:
            continue
        p = re.search(r'<p[^>]*>(.*?)</p>', blk, re.S) or re.search(r'class="b_lineclamp\d?"[^>]*>(.*?)</', blk, re.S)
        clean = lambda t: re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", t))).replace(" ", " ").strip()  # noqa: E731
        url = web._bing_url(a.group(1))
        if not url.startswith("http"):
            continue
        out.append({"title": clean(a.group(2)), "url": url, "site": urlparse(url).netloc.removeprefix("www."),
                    "snippet": clean(p.group(1)) if p else ""})
        if len(out) >= n:
            break
    return out


# Words for what is asked, not about what: "ps5 price" is about the PS5, and Priceline isn't.
_ASKED = frozenset("price prices cost costs hours open opens close closes closed specs specifications msrp battery life".split())
_LOOSE = frozenset("last next night tonight yesterday tomorrow week weekend win won lose lost beat play plays playing played game final score schedule".split())


def relevant(r: dict, q: str) -> bool:
    """Keep a result only if it's actually about the question (engines sometimes answer a looser query)."""
    terms = [w.replace("’", "'").removesuffix("'s") for w in web._words(q) if w not in web.STOP]
    # "did the Cowboys win last night": a result says "beat" and a date, not the words of the question
    terms = [w for w in terms if w not in _LOOSE | _ASKED] or terms
    if not terms:
        return True
    hay = (r.get("title", "") + " " + r.get("snippet", "") + " " + r.get("url", "")).lower().replace("’", "'")
    hits = sum(1 for t in terms if re.search(rf"(?<![a-z0-9]){re.escape(t)}" if len(t) < 4 or t.isdigit() else re.escape(t), hay))
    return hits >= max(1, math.ceil(0.6 * len(terms)))


_PRICE = re.compile(r"\b(?:prices?|costs?|how much (?:is|does|do|are))\b", re.I)


def exact_first(results: list[dict], q: str) -> list[dict]:
    """A number in the question is part of the name (iPhone 17, Model 3): results without it go last. For a price, results
    that show one go first."""
    if _PRICE.search(q):
        results = sorted(results, key=lambda r: not re.search(r"[$€£]\s?\d", r.get("snippet", "")))
    numbers = re.findall(r"(?<![\w$.])\d{1,4}(?![\w%°.,:/-]*\d)", q)
    if not numbers:
        return results
    def missing(r):
        text = f"{r.get('title', '')} {r.get('snippet', '')} {r.get('url', '')}"
        return any(not re.search(rf"(?<!\d){n}(?!\d)", text) for n in numbers)
    return sorted(results, key=missing)


def brave(q: str, key: str, n: int = 10) -> list[dict]:
    """Brave Search API (optional; your own free key in Preferences). Comes with extra snippets, so fewer pages to read."""
    j = web.fetch("https://api.search.brave.com/res/v1/web/search", {"q": q, "count": n, "extra_snippets": "true"}, ttl=600,
              headers={"X-Subscription-Token": key, "Accept": "application/json"}, timeout=4)
    out = []
    for r in j.get("web", {}).get("results", [])[:n]:
        snip = re.sub(r"<[^>]+>", "", " ".join([r.get("description", "")] + (r.get("extra_snippets") or [])[:3]))
        out.append({"title": htmllib.unescape(r.get("title", "")), "url": r["url"], "site": urlparse(r["url"]).netloc.removeprefix("www."),
                    "snippet": htmllib.unescape(snip)[:900] + (f" ({r['age']})" if r.get("age") else "")})
    return out


def news_results(q: str, n: int = 6) -> list[dict]:
    """Google News search as plain results: titles, outlets and times for anything recent (links aren't readable pages)."""
    x = web.fetch("https://news.google.com/rss/search", {"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"}, ttl=600, as_json=False,
              headers=web.BROWSER, timeout=4)
    out = []
    for it in re.findall(r"<item>(.*?)</item>", x, re.S)[:n]:
        g = lambda tag: htmllib.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", it, re.S) or [None, ""])[1])).strip()  # noqa: E731
        title, src = g("title"), g("source")
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            age = web._ago(datetime.strptime(g("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc))
        except ValueError:
            age = ""
        out.append({"title": title, "url": g("link"), "site": src or "news", "snippet": f"News headline, {age}.", "_noread": True})
    return out


def wiki_pages(q: str, n: int = 2) -> list[dict]:
    """Wikipedia articles through its API: search, then the plain text of the top articles (readable, no scraping)."""
    j = web.fetch("https://en.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": q, "format": "json",
                                                     "srlimit": n}, ttl=86400, timeout=3, disk=True)
    titles = [h["title"] for h in j.get("query", {}).get("search", [])][:n]
    if not titles:
        return []
    k = web.fetch("https://en.wikipedia.org/w/api.php", {"action": "query", "prop": "extracts", "explaintext": 1, "exlimit": n,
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
    j = web.fetch("https://api.duckduckgo.com/", {"q": q, "format": "json", "no_html": 1, "skip_disambig": 1}, ttl=86400, timeout=3, disk=True)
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
    CELL_PART = {"p", "div", "br", "section", "h4"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.blocks, self.cur, self.title, self.in_title = 0, [], [], "", False
        self.row, self.heads, self.cells = False, [], []  # the open table row, the table's column names, the row's cells

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in ("td", "th"):  # a table row stays together: "Regular | $2.95", "Sunday | 10 AM - 6 PM"
            if not self.row:
                self._flush()
            self.row = True
            self._cell()
            self.cells.append([tag, ""])
        elif self.row and tag in self.CELL_PART and len("".join(self.cur)) < 200:
            self.cur.append(" ")  # a box inside a cell is still that cell
        elif tag in self.BLOCK:
            if tag == "table":
                self.heads = []
            self._flush()
        if tag in ("h1", "h2", "h3"):
            self.cur.append("## ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self.in_title = False
        elif self.row and tag in self.CELL_PART and len("".join(self.cur)) < 200:
            self.cur.append(" ")
        elif tag in self.BLOCK and tag not in ("td", "th"):
            self._flush()

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.cur.append(data)

    def _cell(self):
        text = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        self.cur = []
        if self.cells:
            self.cells[-1][1] = text

    def _flush(self):
        if self.row:
            self._cell()
            cells, names = self.cells, [text for _, text in self.cells]
            self.row, self.cells = False, []
            if len(cells) > 1 and all(tag == "th" for tag, _ in cells):
                self.heads = names
            elif len(cells) > 2 and len(cells) == len(self.heads):
                # Each figure keeps its column's name: "Energy | YTD: +37.28% | Daily: -0.71%"
                names = names[:1] + [f"{h}: {x}" if h and x and len(h) < 40 else x for h, x in zip(self.heads[1:], names[1:])]
            t = " | ".join(x for x in names if x)
        else:
            t = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        self.cur = []
        if t and t != "##":
            self.blocks.append(t)


JUNK = re.compile(r"(?i)(cookie|subscribe|sign up|sign in|log in|newsletter|advertisement|all rights reserved|©|privacy policy|"
                  r"terms of (use|service)|accept all|enable javascript|skip to (main )?content|share this|follow us)")


_DAY_LABEL = re.compile(rf"(?:{_WEEKDAYS}|to(?:day|night|morrow)|this (?:morning|afternoon|evening)|now)\b", re.I)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_DATE = re.compile(rf"\b(?P<mon>{'|'.join(_MONTHS)})[a-z]*\.? (?P<d>\d{{1,2}})(?!\d)|\b(?P<d2>\d{{1,2}}) (?P<mon2>{'|'.join(_MONTHS)})[a-z]*\b|"
                   r"(?<![\d/])(?P<m>\d{1,2})/(?P<d3>\d{1,2})(?![\d/])", re.I)
_LEAD = re.compile(rf"(?:(?:{_WEEKDAYS}|to(?:day|night|morrow)|this (?:morning|afternoon|evening)|night|{_DATE.pattern.replace('?P<', '?P<_')}|20\d\d)"
                   r"(?:[\s|,:.\u2013\u2014-]+|$))+", re.I)


def _about_days(label, days, today):
    """Whether a label ("Tomorrow", "Fri 01/01") names one of the days: True, False, or None when it names no day. "Tomorrow"
    wins over a date beside it: Weather Underground writes the next day's date there each evening."""
    said = []
    if re.search(r"\b(?:today|tonight|this (?:morning|afternoon|evening))\b", label, re.I):
        said.append(today in days)
    if re.search(r"\btomorrow\b", label, re.I):
        said.append(today + timedelta(days=1) in days)
    if said:
        return any(said)
    for m in _DATE.finditer(label):
        month = int(m["m"]) if m["m"] else _MONTHS.index((m["mon"] or m["mon2"]).lower()) + 1
        said.append(any((d.month, d.day) == (month, int(m["d"] or m["d2"] or m["d3"])) for d in days))
    said += [any(f"{d:%a}".lower() == m[0][:3].lower() for d in days) for m in re.finditer(rf"\b{_WEEKDAYS}\b", label, re.I)]
    return all(said) if said else None


def only_days(text: str, days, today) -> str:
    """A forecast page without the sections and lines about other days, so the wrong day's figures can't be quoted."""
    kept, section, skip = [], True, 0
    for line in text.split("\n"):
        if line.startswith("## "):
            section, skip = web._about_days(line, days, today) is not False, 0
            if section:
                kept.append(line)
            continue
        lead = _LEAD.match(line)
        about = web._about_days(lead[0], days, today) if lead else None
        # The sentence or two under a day's figures describe that day.
        skip = 3 if about is False else 0 if about else max(0, skip - 1)
        if about:  # Weather Underground writes "Tonight | Fri 01/01" on a Thursday
            line = re.sub(r"^(today|tonight|tomorrow)[ |,]+[A-Za-z]{3} \d\d/\d\d\b", r"\1", line, flags=re.I)
        if section and not skip and "Almanac for" not in line:  # averages and records beside the forecast's own figures
            kept.append(line)
    return "\n".join(kept)


def _plain_change(text: str) -> str:
    """"-3.44 (-2.46%)" as "down 3.44 in value, which is 2.46 percent", so the two can't be swapped."""
    def words(m):
        value, percent = (x.lstrip("+-\u2212$") for x in m.groups())
        return f"{'down' if m[1][0] != '+' else 'up'} {value} in value, which is {percent}%"
    return re.sub(r"(?<![\w.,])([+\u2212-]\$?\d[\d,]*\.\d+)\s*\(([+\u2212-]?\d+(?:\.\d+)?)\s?%\)", words, text)


def _with_unit(text: str) -> str:
    """Write the unit on bare degrees when the rest of the page shows which one it uses, or shows both ("8° 46°")."""
    def both(m):
        a, b = int(m[1]), int(m[2])
        c, f = (a, b) if round(a * 1.8 + 32) == b else (b, a) if round(b * 1.8 + 32) == a else (None, None)
        return m[0] if c is None else f"{c}°C ({f}°F)"
    if not re.search(r"°\s?F\b", text) or re.search(r"celsius|°\s?C\b", text, re.I):
        text = re.sub(r"(?<![\d.])(-?\d{1,3})\s?°[ |/]*(-?\d{1,3})\s?°(?!\s?[CF]\b)", both, text)
    metric = re.search(r"celsius|°\s?C\b|\bkm/h\b", text, re.I)
    us = re.search(r"fahrenheit|°\s?F\b|\bmph\b", text, re.I)
    if bool(metric) == bool(us):
        return text
    return re.sub(r"(\d)\s?°(?!\s?(?:[CFNSEW]\b|cels|fahr|north|south|east|west))", r"\1°C" if metric else r"\1°F", text, flags=re.I)


def _lines_together(blocks):
    """Pages lay out a forecast or a price as many tiny boxes ("Fri", "Jan 1", "77°", "51°"). Put neighbours on one line,
    starting a new one at each day, so a figure stays beside the label it belongs to."""
    out, run = [], []

    def close():
        # A menu is short lines too, but few of them hold a number.
        together = sum(bool(re.search(r"\d", x)) for x in run) * 4 >= len(run)
        out.extend([" | ".join(run)] if run and together else run)
        run.clear()
    for b in blocks:
        if len(b) > 40 or b.startswith("## ") or " | " in b:
            close()
            out.append(b)
            continue
        if run and (sum(map(len, run)) > 240 or _DAY_LABEL.match(b) and any(re.search(r"\d", x) for x in run)):
            close()
        run.append(b)
    close()
    return out


def _needs_fresh_page(q):
    return bool(web.LIVE_RE.search(q.lower()) or web.fact_question(q))


def read(url: str, timeout: float = 3.0, *, fresh=False) -> dict | None:
    """Fetch a page and keep only its readable text (cached 6 h locally)."""
    shieldpolicy.require_unprotected()
    hit = None if fresh else web.STORE.page(url, 6 * 3600)
    if hit:
        return hit
    host = urlparse(url).netloc
    headers = web.BOT if host.endswith("wikipedia.org") else web.BROWSER
    r = web._S.get(url, headers=headers, timeout=timeout, stream=True)
    ctype = r.headers.get("Content-Type", "")
    if r.status_code >= 400 or not ("html" in ctype or "text/plain" in ctype):
        r.close()
        return None
    raw = r.raw.read(1_500_000, decode_content=True)
    r.close()
    page = web.page_text(url, raw.decode(r.encoding or "utf-8", "ignore"), "text/plain" in ctype)
    if page:
        web.STORE.add_page(url, page["title"], page["text"])
    return page


def page_text(url: str, text: str, plain: bool = False) -> dict | None:
    """The readable part of a page: paragraphs, headings and short lines with a number (prices, hours, scores)."""
    if plain:
        title, blocks = url, text.splitlines()
    else:
        p = web._Text()
        try:
            p.feed(text)
            p.close()
        except Exception:
            pass
        title, blocks = p.title.strip() or url, web._lines_together(p.blocks)
    dated = "" if plain else page_date(text)
    keep = [b for b in blocks if (len(b) > 60 or b.startswith("## ") or (len(b) > 5 and re.search(r"\d", b))) and not (len(b) < 200 and JUNK.search(b))]
    body = _plain_change("\n".join(dict.fromkeys(keep))[:60000])
    body = web._with_unit(re.sub(r"°([FC])(?=-?\d)", r"°\1 / ", body, flags=re.I))  # "76°f55°f": the high and the low run together
    if len(body) < 200:
        return None
    return {"url": url, "title": title[:200], "text": body, "date": dated or ("" if plain else _said_date(body))}


_PUBLISHED = re.compile(
    r"""(?:dateModified|datePublished)["']\s*:\s*["'](?P<a>20\d\d-\d\d-\d\d)|"""
    r"""<meta[^>]+(?:article:(?:published|modified)_time|og:updated_time|itemprop=["']date(?:Published|Modified))[^>]*?content=["'](?P<b>20\d\d-\d\d-\d\d)|"""
    r"""<meta[^>]+content=["'](?P<c>20\d\d-\d\d-\d\d)[^>]*(?:article:(?:published|modified)_time|og:updated_time)""", re.I)


def page_date(raw: str) -> str:
    """The latest day the page itself says it was published or changed (2026-04-20), or ""."""
    today = f"{datetime.now():%Y-%m-%d}"
    return max((d for m in _PUBLISHED.finditer(raw) if (d := m["a"] or m["b"] or m["c"]) <= today), default="")


def _said_date(text: str) -> str:
    """The day a page's own text says it was updated ("Last updated: April 10, 2025"), for pages that give no other date."""
    m = re.search(r"\bupdated(?: on)?:? ([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}), (20\d\d)", text[:20000], re.I)
    try:
        return f"{datetime.strptime(' '.join(m.groups()), '%b %d %Y'):%Y-%m-%d}" if m else ""
    except ValueError:
        return ""


def used_note(q: str, text: str) -> str:
    """", mostly used ones" for a price question's source that sells those."""
    said = len(re.findall(r"\b(?:used|pre-?owned|second-?hand|resale|trade-?in)\b", text, re.I))
    return ", mostly used ones" if _PRICE.search(q) and said >= 5 and said > len(text) / 1500 else ""


def without_old(q: str, sources: list[dict], blocks: list[str]) -> tuple[list[dict], list[str]]:
    """For a question about now, leave out pages from last year when at least two newer ones were read. For a price, leave out
    used ones when another source gives a price, unless used ones are asked for."""
    if _PRICE.search(q) and not re.search(r"\b(?:used|refurbished|second-?hand|resale|trade-?in)\b", q, re.I):
        used = [", mostly used ones" in b.partition("\n")[0] for b in blocks]
        if any(used) and any(re.search(r"[$€£]\s?\d[\d,]+", b) for b, u in zip(blocks, used) if not u):
            sources, blocks = _keep(sources, blocks, [not u for u in used])
    if not (web._needs_fresh_page(q) or web.publicweb._VENUE.search(q)):
        return sources, blocks
    old = [bool(re.search(r", from [\d-]+, (?:1\d|2\d) months old|, from [\d-]+, \d+ years? old", b.partition("\n")[0])) for b in blocks]
    if not any(old) or sum(1 for b, o in zip(blocks, old) if not o and "\n...\n" in b) < 2:
        return sources, blocks
    return _keep(sources, blocks, [not o for o in old])


def _keep(sources, blocks, wanted):
    kept = [(s, b) for s, b, w in zip(sources, blocks, wanted) if w]
    return ([dict(s, n=n) for n, (s, _) in enumerate(kept, 1)], [f"[{n}]" + b.partition("]")[2] for n, (_, b) in enumerate(kept, 1)])


def age_note(date: str = "", snippet: str = "") -> str:
    """", 8 months old" for a source's heading, from the page's own date or the one in front of a search result's text."""
    try:
        if not date:
            m = re.match(r"([A-Z][a-z]{2} \d{1,2}, 20\d\d) ·", snippet)
            date = f"{datetime.strptime(m[1], '%b %d, %Y'):%Y-%m-%d}" if m else ""
        days = (datetime.now() - datetime.strptime(date, "%Y-%m-%d")).days
    except ValueError:
        return ""
    if days < 45:
        return f", from {date}"
    old = f"{round(days / 30.4)} months" if days < 700 else f"{round(days / 365)} years"
    return f", from {date}, {old} old and maybe out of date"


SKIP_SITES = re.compile(r"(weather\.com|accuweather\.com|youtube\.com|youtu\.be|tiktok\.com|facebook\.com|instagram\.com|twitter\.com|x\.com|pinterest\.|"
                        r"linkedin\.com|reddit\.com|quora\.com|\.pdf($|\?))")


EMBED = None  # set by Capy Space: texts -> unit vectors (the local nomic embedder), for meaning-based re-ranking
PREFS = None  # set by Capy Space: -> current settings (home city) for "at home"


def personalize(q: str, prefs: dict | None = None) -> str:
    """'weather at home' -> 'weather in Denver'. Only used to pick a forecast city - the rewritten question itself is never sent to a search engine."""
    prefs = prefs if prefs is not None else (web.PREFS() if web.PREFS else {})
    s = q
    city = prefs.get("web_home_city")
    if city and web.WEATHER_RE.search(s.lower()):
        s = re.sub(r"(?i)\b(at home|back home|where i live|my area|around here|here)\b", f"in {city}", s)
    return s


def passages(q: str, pages: list[dict], k: int, size: int = 650, per_page: int = 3, rerank: bool = False) -> list[tuple[int, str]]:
    """The k chunks that best match the question (BM25-ish, then re-ranked by meaning when the embedder is up),
    at most per_page from one page, in page order."""
    terms = [w for w in web._words(q) if w not in web.STOP] or web._words(q)
    chunks = []
    for i, p in enumerate(pages):
        buf = head = ""
        for para in p["text"].split("\n"):
            section = para.startswith("## ")
            if buf and (len(buf) + len(para) > size or section and len(buf) > size / 3):
                chunks.append((i, buf.strip()))
                # The rest of a section keeps its heading, which is often the only place that names the day or period.
                buf = "" if section or not head else head + "\n"
            if section:
                head = para[:120]
            buf += para + "\n"
        if buf.strip():
            chunks.append((i, buf.strip()))
    if not chunks:
        return []
    # A page's title belongs to its first lines: "Federal Funds Rate" over "2026-12-30: 4.14".
    toks = [Counter(web._words(c) + (web._words(pages[i].get("title") or "") if not j or chunks[j - 1][0] != i else [])) for j, (i, c) in enumerate(chunks)]
    n = len(chunks)
    idf = {t: math.log(1 + n / (1 + sum(1 for c in toks if t in c))) for t in set(terms)}
    avg = sum(sum(c.values()) for c in toks) / n
    wants_num = re.search(r"\b(how (many|much|old|long|tall|far)|when|what time|score|price|cost|date|year|percent|rates?|population)\b", q.lower())
    wants_price = _PRICE.search(q)
    scored = []
    for j, ((i, c), tf) in enumerate(zip(chunks, toks)):
        ln = sum(tf.values())
        s = sum(idf[t] * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * ln / avg)) for t in idf if tf[t])
        if not s:
            continue  # Numbers and source rank alone are not evidence about the subject.
        s += 0.15 / (1 + i)  # better-ranked results first on ties
        if wants_num and re.search(r"\d", c):
            s += 0.3
        if wants_price and re.search(r"[$€£]\s?\d|\b\d+\.\d\d\b", c):
            s += 1
        if re.search(r"\brates?\b", q, re.I) and re.search(r"\d\.\d+(?:\s?%| \| percent|\b.{0,3}percent)", c, re.I):
            s += 2
        if wants_price and " in value, which is " in c:
            s += 2  # the quote itself, which holds few of the question's words
        if wants_num and (not j or chunks[j - 1][0] != i):
            s += 0.5  # a page about one thing states its main figure at the top
        scored.append((s, j, i, c))
    scored.sort(reverse=True)
    if rerank and web.EMBED and len(scored) > k:
        try:  # meaning beats word overlap for paraphrases ("battery life" vs "lasts 14 hours")
            pool = [x for x in scored if x[0] > 0.2][: max(3 * k, 24)]
            vecs = web.EMBED([f"search_query: {q}"] + [f"search_document: {c[:1200]}" for _, _, _, c in pool])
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
    jobs = {"ia": web.POOL.submit(web.instant, q), "wiki": web.POOL.submit(web.wiki_pages, q, 2),
            "news": web.POOL.submit(web.news_results, q, 6 if deep else 4), "bing": web.POOL.submit(web.bing, q)}
    if brave_key:
        jobs["brave"] = web.POOL.submit(web.brave, q, brave_key)
    got = {}
    for name, f in jobs.items():
        try:
            got[name] = f.result(timeout=5) or []
        except Exception as e:
            log.info("engine %s: %s", name, type(e).__name__)  # (the error text can contain the question)
            got[name] = []
    ia = got["ia"] if isinstance(got["ia"], dict) else None
    web_hits = got.get("brave") or [r for r in got["bing"] if web.relevant(r, q)]
    web_hits += [] if got.get("brave") else web.fewer_words(q, web_hits)
    wiki_hits = [r for r in got["wiki"] if web.relevant({"title": r["title"], "snippet": r["_page"]["text"][:3000]}, q)]
    recent = web.LIVE_RE.search(q.lower()) or len(web_hits) < 3
    out = ([ia] if ia else []) + web_hits[:6] + wiki_hits[:1 if web_hits else 2] + (got["news"] if recent else got["news"][:2]) + wiki_hits[1:]
    seen, res = set(), []
    for r in out:
        if r["url"] not in seen:
            seen.add(r["url"])
            res.append(r)
    return exact_first(res, q)


def _fast_search(q: str, brave_key: str, n_pages: int, t0: float) -> tuple[list[dict], dict]:
    """Quick path: start reading the main engine's top results the moment it answers, while Wikipedia, news and
    instant answers are still coming in. Returns (results in search_all order, {future: result} of page reads)."""
    jobs = {"ia": web.POOL.submit(web.instant, q), "wiki": web.POOL.submit(web.wiki_pages, q, 2), "news": web.POOL.submit(web.news_results, q, 4)}
    prim = web.POOL.submit(web.brave, q, brave_key) if brave_key else web.POOL.submit(web.bing, q)
    try:
        raw = prim.result(timeout=1.4) or []
    except Exception as e:
        log.info("engine %s: %s", "brave" if brave_key else "bing", type(e).__name__)
        raw = []
    web_hits = raw if brave_key else [r for r in raw if web.relevant(r, q)]
    web_hits += [] if brave_key else web.fewer_words(q, web_hits)
    reads = {}
    for r in [r for r in web_hits if not SKIP_SITES.search(r["url"])][:n_pages]:
        reads[web.POOL.submit(web.read, r["url"], 2.5, fresh=web._needs_fresh_page(q))] = r
    done, _ = cf.wait(jobs.values(), timeout=max(0.15, 1.4 - (time.perf_counter() - t0)))
    got = {k: (f.result() if f in done and not f.exception() else []) or [] for k, f in jobs.items()}
    ia = got["ia"] if isinstance(got["ia"], dict) else None
    wiki_hits = [r for r in got["wiki"] if web.relevant({"title": r["title"], "snippet": r["_page"]["text"][:3000]}, q)]
    recent = web.LIVE_RE.search(q.lower()) or len(web_hits) < 3
    out = ([ia] if ia else []) + web_hits[:6] + wiki_hits[:1 if web_hits else 2] + (got["news"] if recent else got["news"][:2]) + wiki_hits[1:]
    seen, res = set(), []
    for r in out:
        if r["url"] not in seen:
            seen.add(r["url"])
            res.append(r)
    return exact_first(res, q), reads


_WHEN = re.compile(rf"\b(?:{_WEEKDAYS}|today|tonight|tomorrow|yesterday|this|next|last|week(?:end)?|morning|afternoon|evening|now)s?\b", re.I)


def fewer_words(q: str, hits: list[dict]) -> list[dict]:
    """Bing answers only the first word of a question it finds too specific ("costco hours on sunday" finds costco.com,
    "costco hours" finds the hours). When few results fit, ask again without the day and without the last word."""
    if len([h for h in hits if not h.get("_noread")]) >= 3:
        return []
    short = _WHEN.sub(" ", web.publicweb.engine_terms(q)).strip(" ?!.")
    words = [w for w in short.split() if w.lower().strip(",") not in web.STOP]
    placed = re.search(r"\b(?:in|near|at|around)\s+\S+$", short)  # "best tacos in Austin" is nothing without Austin
    tries = [" ".join(words[:n]) for n in (len(words), len(words) - 1) if n >= 2 and not (placed and n < len(words))]
    return web._wordings([x for x in dict.fromkeys(tries) if x.lower() != q.lower()])


_TIME_OF_DAY = r"\b\d{1,2}(?::\d\d)?\s?[ap]\.?m\b|\b24 hours\b|\b(?:is|are|be) (?:open|closed)\b"
_SHOWS = (  # what an answer to such a question has to contain
    (_PRICE, r"[$€£]\s?\d|\b\d[\d,]*\.\d\d\b"),
    (re.compile(r"\bhours\b|\b(?:open|close)s?\b", re.I), _TIME_OF_DAY),
)


def lacks_answer(q: str, found: dict) -> bool:
    """Whether the results can't hold the answer: a price question without an amount, opening hours without a time."""
    pages = "\n\n".join(b for b in found["context"].split("\n\n") if "news.google.com" not in b.partition("\n")[0])  # not headlines
    return not found["read"] or any(asked.search(q) and not re.search(shown, pages, re.I) for asked, shown in _SHOWS)


def other_words(q: str) -> list[str]:
    """The same question for a second search, most likely wording first."""
    plain = web.publicweb.engine_terms(q)
    named = re.search(r"\b([A-Za-z]{2,}) ([A-Za-z]{0,2}\d{1,4}[A-Za-z]{0,2})\b", plain)
    if named and not _PRICE.search(q):  # Bing answers "galaxy s26 battery life" with galaxies, and "s26 battery life" with the phone
        return list(dict.fromkeys([plain[named.start(2):] if re.search("[A-Za-z]", named[2]) else named[0], named[0]]))
    words = [w for w in _WHEN.sub(" ", plain).strip(" ?!.").split() if w.lower().strip(",'") not in web.STOP]
    about = " ".join(w for w in words if w.lower() not in _ASKED)
    if not about or not any(asked.search(q) for asked, _ in _SHOWS):
        return []
    return [f"{about} current price", about] if _PRICE.search(q) else [f"{about} hours", f"{about} store hours today"]


def _day_temps(text: str, days, today) -> int:
    """How many temperatures a page gives under or beside the name of an asked day. A page about now needs no name for today."""
    n, section, under = 0, today in days, 0
    for line in text.split("\n"):
        if line.startswith("## ") or line == "...":
            section, under = web._about_days(line, days, today) or today in days, 0
            continue
        lead = _LEAD.match(line)
        under = 4 if lead and web._about_days(lead[0], days, today) else max(0, under - 1)
        if section or under:
            n += len(re.findall(r"\d\s?°|\b(?:high|low)\b\D{0,12}\d", line, re.I))
    return n


def one_forecast(blocks: list[str], days, today) -> int | None:
    """The index of the source to take the asked days from: one that gives the temperatures, preferably with a chance of rain
    close to what the other sources give, so that one odd forecast isn't the one that is quoted."""
    chances, full = {}, []
    for i, block in enumerate(blocks):
        read = block.partition("\n...\n")[2]
        found = [int(n) for n in re.findall(r"(\d{1,3})\s?%", read)]
        if found:
            chances[i] = max(found)
        temps = _day_temps(read, days, today)
        if temps >= 2 * len(days):
            full.append((i, min(temps, 4 * len(days))))
    if not full:
        return None
    usual = sorted(chances.values())[(len(chances) - 1) // 2] if chances else 0
    return min(full, key=lambda f: (f[0] not in chances, abs(chances.get(f[0], 0) - usual) > 25, -f[1], f[0]))[0]


def for_days(block: str, days) -> str:
    """The chosen forecast as source 1, its heading saying which dates it is quoted for ("Friday" alone names no date)."""
    head, _, rest = block.partition("]")[2].partition("\n")
    return f"[1]{head}, the forecast for {' and '.join(f'{d:%A, %B} {d.day}, {d.year}' for d in days)}\n{rest}"


def _wordings(more) -> list[dict]:
    """Bing results for other wordings of the same question."""
    out = []
    for x, job in [(x, web.POOL.submit(web.bing, x)) for x in more]:
        try:
            out += [r for r in job.result(timeout=3) if web.relevant(r, x)]
        except Exception as e:
            log.info("engine bing: %s", type(e).__name__)
    return out


def forecasts_first(results: list[dict], ahead: bool = False) -> list[dict]:
    """Weather results, one per address: forecast pages, then headlines and the rest, then sites that can't be read here.
    For a day past tomorrow (ahead), pages that list many days come first."""
    def rank(r):
        words = r["title"] + " " + r["url"]
        if SKIP_SITES.search(r["url"]):
            return 3
        if r.get("_noread") or "wikipedia" in r["url"] or not re.search(r"weather|forecast", words, re.I):
            return 2
        return 0 if not ahead or re.search(r"\b(?:5|7|8|10|14|15)[- ]?day|extended", words, re.I) else 1
    return sorted({r["url"]: r for r in results}.values(), key=rank)


def gather(q: str, deep: bool = False, queries: list[str] | None = None, brave_key: str = "", more=(), look_for: str = "",
           days=(), today=None) -> dict:
    """Search, read the best pages in parallel within a time budget, keep the matching passages. `more` is other wordings
    of the search, `look_for` words that mark the right passage, and `days` the only dates a forecast may be quoted for."""
    t0 = time.perf_counter()
    q = web.search_terms(q)
    queries = [web.search_terms(x) for x in queries] if queries else [q]
    budget = 7.0 if deep else 1.9
    n_pages = 8 if deep else 5
    results, seen, futs = [], set(), {}
    if not deep and len(queries) == 1:
        results, futs = web._fast_search(q, brave_key, n_pages, t0)
        seen = {r["url"] for r in results}
    else:
        for f in [web.POOL.submit(web.search_all, x, brave_key, deep) for x in queries]:
            try:
                for r in f.result(timeout=8):
                    if r["url"] not in seen:
                        seen.add(r["url"])
                        results.append(r)
            except Exception as e:
                log.warning("search: %s", type(e).__name__)
    if more:
        results = forecasts_first(results + _wordings(more), "10 day" in " ".join(more))
        seen = {r["url"] for r in results}
        budget += time.perf_counter() - t0
    local = [] if web._needs_fresh_page(q) else web.STORE.find_pages(q, 6 * 3600, 2)
    for p in local:
        if p["url"] not in seen:
            results.append({"title": p["title"], "url": p["url"], "site": urlparse(p["url"]).netloc, "snippet": "", "_page": p})
            seen.add(p["url"])
    reading = {id(r) for r in futs.values()}
    to_read = [r for r in results if "_page" not in r and id(r) not in reading and not r.get("_noread")
               and not SKIP_SITES.search(r["url"])][:max(0, n_pages - len(futs))]
    futs.update({web.POOL.submit(web.read, r["url"], 2.5 if not deep else 6, fresh=web._needs_fresh_page(q)): r for r in to_read})
    pending = set(futs)
    enough = 2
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
    about = [dict(p, text=web.only_days(p["text"], days, today)) for p in pages] if days else pages
    picks = web.passages(f"{q} {look_for}".strip(), about, k=14 if deep else 5, per_page=3 if deep else 2,
                     rerank=deep)
    by_page: dict[int, list[str]] = {}
    for i, c in picks:
        by_page.setdefault(i, []).append(c)
    cited = []
    cap = 15000 if deep else 5600
    page_ix = {id(p): n for n, p in enumerate(pages)}
    blocks = []
    for r in sources:
        pi = page_ix.get(id(r.get("_page")))
        evidence = "\n...\n".join(filter(None, [(r.get("snippet") or "").strip(), *by_page.get(pi, [])]))
        if not evidence:
            continue
        n = len(cited) + 1
        header = f"[{n}] {r['title']} - {r['site']}{web.age_note((r.get('_page') or {}).get('date', ''), r.get('snippet') or '')}{web.used_note(q, (r.get('_page') or {}).get('text', ''))}\n"
        if cap <= len(header):
            break
        block = header + evidence[:cap - len(header)]
        blocks.append(block)
        cited.append({"n": n, "title": r["title"], "url": r["url"], "site": r["site"]})
        cap -= len(block) + 2
    if not deep:
        cited, blocks = web.without_old(q, cited, blocks)
    best = web.one_forecast(blocks, days, today) if days and not deep else None
    if best is not None:
        cited, blocks = [dict(cited[best], n=1)], [web.for_days(blocks[best], days)]
    return {"sources": cited, "context": "\n\n".join(blocks), "read": len(pages),
            "ms": round(1000 * (time.perf_counter() - t0))}
