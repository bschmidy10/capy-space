"""Bounded dining lookups. Use only the requested place and public listings."""
from concurrent.futures import wait
from datetime import datetime
from html import unescape
import re
from urllib.parse import quote, urlsplit

import requests

_FOOD = r"italian|mexican|thai|indian|french|chinese|japanese|korean|vietnamese|greek|mediterranean|vegan|vegetarian|pizza|sushi|barbecue|bbq|burgers?|steak|seafood|tacos?|ramen|coffee|brunch|breakfast"
_DINING = re.compile(r"\b(?:restaurants?|pizzerias?|caf[eé]s?|coffee shops?|steakhouses?|places? (?:to eat|to get dinner|for dinner|for lunch)|"
                     r"where (?:to|should we|can we|can i|should i) (?:eat|dine|go for (?:lunch|dinner|brunch))|"
                     rf"(?:{_FOOD})(?: (?:places?|spots?|food|joints?|options?))? (?:in|near|around|on)|(?:dinner|lunch|food) (?:recommendations?|suggestions?|spots?|options?))\b", re.I)
_DAY = r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
HOURS = re.compile(rf"(?:(?:which|are|what about) (?:ones?|of (?:those|them|these)|those|they|any|any of them)(?: are)? (?:still )?open|"
                   rf"(?:what are )?(?:their |the )?hours)(?: (?:on |for )?({_DAY})s?)?[?.! ]*", re.I)
_CITY = re.compile(r"[^\W\d_][\w.'’ -]{1,45}(?:, *[a-zA-Z .]{2,23})?")


def request(q):
    if len(q) > 230 or not _DINING.search(q) or re.search(
            r"\b(?:write|draft|summari[sz]e|translate|remember|reservation|reserve|recipe|cook|make|delivery|order|"
            r"opened|closed down|history|menu design|business plan|review of|screen|clipboard|inbox|my|our|"
            r"explain|meaning|definition|why do|how do|calculate|how much|tipping|tip|sales|expenses?|jobs?|policies|reviews? for)\b", q, re.I):
        return None
    text = q.strip(" ?.!")
    food = re.search(rf"\b({_FOOD})\b", text, re.I)
    count = re.search(r"\b(one|two|three|four|five|[1-5])\b", text, re.I)
    n = "one two three four five".split().index(count[1].lower()) + 1 if count and not count[1].isdigit() else int(count[1]) if count else 3
    text = re.split(r"\s+(?:for (?:a |an )?(?:dinner|lunch|date|breakfast|brunch)(?!\s+(?:in|near|around))|that (?:are|serve)|open (?:now|on|late)|tonight|please|under \$|this weekend|with )\b", text, flags=re.I)[0]
    parts = re.split(r"\s+(?:in|near|around|on)\s+", text, flags=re.I)
    city = parts[-1].strip(" .") if len(parts) > 1 else ""
    area = parts[-2].strip() if len(parts) == 3 else ""
    if not city:
        suffix = re.search(r"\brestaurants?\s+((?:The |[A-Z][a-z]+ )[A-Z][a-z]+ )?((?:St\.? |San |New |Los )?[A-Z][A-Za-z'.-]+)$", text)
        if suffix:
            area, city = (suffix[1] or "").strip(), suffix[2]
    if not city:
        match = re.match(r"^(.+?)\s+(?:(?:" + _FOOD + r") )?restaurants?$", text, re.I)
        if match and not re.search(r"\b(?:best|top|recommend|good|find|suggest|" + _FOOD + r")\b", match[1], re.I):
            city = match[1]
    if (not _CITY.fullmatch(city) or re.search(r"\b(?:me|here|nearby|this|there|you|town|the area|my|us|it|I|today|monday|weekend)\b", city, re.I)
            or len(parts) > 3 or (area and not _CITY.fullmatch(area)) or any(c.isdigit() for c in city + area)):
        city = ""
    if city.islower() or city.isupper():
        city = city.title()
    city = re.sub(r"^St +", "St. ", city)
    city = re.sub(r"(?<![, ]) +([A-Z]{2})$", r", \1", city)
    if city.lower() in ("now", "nearby", "please", "options", "recommendations", "suggestions", "tonight"):
        city = ""
    return {"city": city, "area": area, "food": food[1].lower() if food else "", "limit": n, "dinner": "dinner" in q.lower()}


def clarify():
    return "Which city should I search? Try “pizza in Chicago” or include a neighborhood and city. I won’t use your device location."


def _words(s):
    return " " + " ".join(re.findall(r"[^\W_]+", s.casefold().replace("saint ", "st "))) + " "


def _plain(s):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _field(block, name):
    m = re.search(r'<(?:span|b|a)\b[^>]*class="[^"]*\b(?:listing-|listing\s+)?' + name +
                  r'\b[^"]*"[^>]*>(.*?)</(?:span|b|a)>', block, re.S | re.I)
    return _plain(m[1]) if m else ""


def _guide(web, city):
    name, _, location = city.partition(",")
    title = name
    if location:
        state = web._US_REGIONS.get(location.strip().upper(), location.strip().title())
        title = f"{name} ({state})"
    try:
        data = web.fetch("https://en.wikivoyage.org/w/api.php", {
            "action": "parse", "page": title, "prop": "text", "redirects": 1, "format": "json", "formatversion": 2
        }, timeout=3)["parse"]
        if _words(data["title"]) not in (_words(title), _words(name)):
            return []
        return guide_rows(data["text"], data["title"])
    except (KeyError, TypeError, ValueError, requests.RequestException):
        url = "https://en.wikivoyage.org/wiki/" + quote(title.replace(" ", "_"), safe="()")
        return guide_rows(web.fetch(url, as_json=False, timeout=2.5), title)


def guide_rows(raw, title):
    """Read the Eat section only. Never visit destinations embedded in the guide."""
    rows = []
    sections = re.split(r'<h([2-4])\b[^>]*>(.*?)</h[2-4]>', raw, flags=re.S | re.I)
    active, area = False, ""
    for level, head, body in zip(sections[1::3], sections[2::3], sections[3::3]):
        heading = _plain(head).split("[")[0].strip()
        if level == "2":
            active = heading.lower() in ("eat", "food and drink", "eat and drink", "dining")
            area = ""
        elif level == "3":
            area = heading
        if not active:
            continue
        for block in re.findall(r"<li\b[^>]*>(.*?)</li>", body, re.S | re.I)[:80]:
            name = _field(block, "name") or _field(block, "fn")
            address = _field(block, "address") or _field(block, "street-address")
            if not name or not address:
                continue
            address = address.strip(",. ")
            rows.append(dict(name=name, address=address, area=area,
                             text=_plain(block)[:750], url="https://en.wikivoyage.org/wiki/" +
                             quote(title.replace(" ", "_"), safe="") + "#" + quote((area or "Eat").replace(" ", "_"), safe="")))
    return rows


def _matches(row, params):
    area, food = params["area"], params["food"]
    if area and _words(area) not in _words(row["area"] + " " + row["text"]):
        return False
    if params["dinner"] and re.search(r"not open for dinner|no dinner|lunch only|breakfast only|closed for dinner", row["text"], re.I):
        return False
    if not food:
        return True
    pattern = {"italian": r"italian|pasta|sicilian|trattoria|ristorante|pizzeria", "pizza": "pizza|pizzeria",
               "barbecue": "bbq|barbecue", "bbq": "bbq|barbecue", "coffee": "coffee|caf[eé]"}.get(food, re.escape(food))
    return bool(re.search(r"\b(?:" + pattern + r")\b", row["text"], re.I))


def _search_rows(hits, params):
    """A general results page or out-of-town hit is not a verified restaurant."""
    for hit in hits:
        title = hit.get("title") or ""
        snippet = hit.get("snippet") or ""
        text = title + " " + snippet
        u = urlsplit(hit.get("url") or "")
        if (u.scheme != "https" or not u.hostname or u.username or u.password or len(u.geturl()) > 1800
                or _words(params["city"].split(",")[0]) not in _words(text)
                or re.search(r"\b(?:top \d+|best|directory|guide to|list of|restaurants in|reviews of|near me)\b", title, re.I)):
            continue
        name = re.split(r" (?:[|–—:-]|in )", title)[0].strip()
        address = re.search(r"\b\d{1,5} +(?:[a-zA-Z.'-]+ +){1,5}(?:st(?:reet)?|ave(?:nue)?|blvd|boulevard|rd|road|dr(?:ive)?|way|pkwy|ln|lane|plaza|place)\b", snippet, re.I)
        if address and 2 <= len(name) <= 65:
            yield dict(name=name, address=address[0], text=text, area="", url=u.geturl())


def _safe(s):
    return re.sub(r"[\[\]<>*_\x00-\x1f]", "", s).strip()


def _hours_for(hours, day):
    """Read a single published day range. Missing hours do not mean closed."""
    names = "mon tue wed thu fri sat sun".split()
    i = names.index(day[:3].lower())
    days = "|".join(names)
    for m in re.finditer(rf"\b({days})[a-z]*(?:\s*(?:[-–—]|to)\s*({days})[a-z]*)?\s*[:·]?\s*"
                         r"(closed|\d{1,2}(?::\d\d)?\s*(?:am|pm)\s*[-–—]\s*(?:\d{1,2}(?::\d\d)?\s*(?:am|pm)|midnight))\b", hours, re.I):
        start = names.index(m[1].lower())
        end = names.index((m[2] or m[1]).lower())
        if (i - start) % 7 <= (end - start) % 7:
            return m[3]
    return ""


def _times(web, row, city, day):
    # Travel guides are useful for discovery, but their opening hours may be years out of date.
    if not day:
        return "", ""
    brand = re.split(r"['’]s\b|\s+", row["name"])[0]
    street = " ".join(row["address"].split()[:2])
    if len(brand) < 3 or not re.fullmatch(r"\d{1,6}\s[\w.'-]+", street):
        return "", ""
    query = f'"{brand}" "{street}" "{city}" {day} hours'
    for hit in web.bing(query, 6):
        u = urlsplit(hit["url"])
        text = hit["title"] + " " + hit["snippet"]
        if (u.scheme != "https" or not u.hostname or u.username or u.password or len(hit["url"]) > 1800
                or _words(brand) not in _words(hit["title"])
                or _words(city.split(",")[0]) not in _words(text)
                or _words(street) not in _words(text)):
            continue
        result = _hours_for(hit["snippet"], day)
        if result:
            return result, u.geturl()
    return "", ""


def _done(jobs):
    done, pending = wait(jobs, timeout=6)
    for job in pending:
        job.cancel()
    return [job.result() if job in done and not job.cancelled() and not job.exception() else None for job in jobs]


def answer(web, params, prior=None, day=""):
    city, area, food = params["city"], params["area"], params["food"]
    if not city:
        return {"need": clarify(), "reason": "ambiguous_identity"}
    if prior and not day:
        return {"need": "Which day of the week should I check?", "reason": "ambiguous_identity"}
    if prior:
        rows = prior["rows"]
        times = _done([web.POOL.submit(_times, web, r, city, day) for r in rows])
    else:
        query = " ".join(x for x in (food, "restaurants", f'"{area}"' if area else "", f'"{city}"') if x)
        guide, bing, duck = _done([web.POOL.submit(_guide, web, city),
                                   web.POOL.submit(web.bing, query), web.POOL.submit(web.publicweb._duck, web, query)])
        rows, seen = [], set()
        for row in [*(guide or []), *_search_rows((bing or []) + (duck or []), params)]:
            name, address = _safe(row["name"]), _safe(row["address"])
            if (not 2 <= len(name) <= 80 or not 4 <= len(address) <= 110 or _words(name) in seen or
                    _words(address) in seen or not _matches(row, params) or
                    not re.fullmatch(r"[\w &’.,'()!+-]+", name) or _words(name) == " "):
                continue
            rows.append(dict(name=name, address=address, url=row["url"]))
            seen.update((_words(name), _words(address)))
            if len(rows) >= params["limit"]:
                break
        if not rows:
            return {"need": "I couldn't verify matching restaurants in that area. Try a city and cuisine or a nearby neighborhood.",
                    "reason": "absent_evidence"}
        times = []
    sources, lines = [], []
    for i, row in enumerate(rows):
        hours, url = (times[i] or ("", "")) if prior else ("", "")
        url = url or row["url"]
        if url not in [s["url"] for s in sources]:
            site = urlsplit(url).hostname or ""
            sources.append({"n": len(sources) + 1, "title": "Dining in " + city if site == "en.wikivoyage.org" else row["name"],
                            "site": site.removeprefix("www."), "url": url})
        num = next(s["n"] for s in sources if s["url"] == url)
        detail = (hours or "hours unconfirmed") if prior else row["address"]
        lines.append(f"- {row['name']} · {detail} [{num}]")
    place = ", ".join(x for x in (area, city) if x)
    intro = (f"Listed hours{(' for ' + day.title()) if day else ''} in {place}" if prior else f"Options in {place}")

    note = "These are search listings. Confirm with the restaurant before heading out." if prior else "I haven’t verified current hours or availability."
    answer_text = intro + "\n\n" + "\n".join(lines) + "\n\n" + note
    if prior and not any(item and item[0] for item in times):
        return {"need": f"I couldn't verify {day.title()} hours for those restaurants. Check their sites before heading out.",
                "reason": "absent_evidence"}
    checked = datetime.now().astimezone().isoformat(timespec="seconds")
    return {"answer": answer_text, "text": answer_text, "sources": sources, "intent": "dining",
            "dining": {"kind": "dining", "params": params, "rows": rows}, "freshness": checked}
