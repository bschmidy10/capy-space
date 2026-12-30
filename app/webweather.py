"""Weather for websearch: Open-Meteo forecasts and observations (no key).

This file is part of the websearch module (see moduleparts). Names shared with websearch are read through ``web``,
the websearch module that loaded this file, so a patch or assignment on websearch reaches every caller, as when this
was one file. That includes this file's own functions, classes and the EMBED/PREFS hooks; its constants are used
directly.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import moduleparts

web = moduleparts.owner(__name__)
__all__ = ["WEATHER_INTENTS", "WEATHER_RE", "WMO", "_MONTH_DAY", "_US_REGIONS", "geocode", "weather", "weather_intent",
           "place_reply", "weather_place"]


# --------------------------------------------------------------------------- weather (Open-Meteo, no key)

WEATHER_INTENTS = [
    {"name": "advice", "mode": "llm", "pattern": r"\b(should|need|wear|umbrella|jacket|coat|good (day|time)|can i|ok to|safe|walk|run|bike|golf|beach|plan)\b"},
    {"name": "tomorrow", "mode": "template", "pattern": r"\btomorrow\b"},
    {"name": "weekend", "mode": "template", "pattern": r"\b(weekend|saturday|sunday)\b"},
    {"name": "week", "mode": "template", "pattern": r"\b(week|next few days|forecast)\b"},
]


def weather_intent(q: str) -> dict:
    s = q.lower()
    for it in WEATHER_INTENTS:
        if re.search(it["pattern"], s):
            return it
    return {"name": "now", "mode": "template"}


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


_REGION_WORDS = frozenset(x.lower() for x in (*_US_REGIONS, *_US_REGIONS.values())) | frozenset(
    "usa|uk|united kingdom|canada|mexico|france|germany|spain|italy|portugal|ireland|netherlands|belgium|switzerland|austria|"
    "greece|poland|sweden|norway|denmark|finland|turkey|india|china|japan|south korea|thailand|vietnam|philippines|indonesia|"
    "singapore|australia|new zealand|brazil|argentina|chile|colombia|peru|egypt|morocco|kenya|nigeria|south africa|israel".split("|"))


def geocode(name: str) -> dict | None:
    # Older region-qualified cache entries could silently point to a different state.
    k = web.Store.key("geo.timezone", name.lower().strip())
    hit = None if web.publicweb.active() else web.STORE.get(k, 90 * 86400, disk=True)
    if hit:
        return hit
    parts = [p.strip() for p in name.split(",")]
    j = web.fetch("https://geocoding-api.open-meteo.com/v1/search", {"name": parts[0], "count": 5, "language": "en"}, timeout=4)
    res = j.get("results") or []
    if not res and len(parts) == 1:  # "Dallas TX", "Paris France", "Albany New York": the region came without a comma
        words = name.split()
        for n in (1, 2):
            if len(words) > n and " ".join(words[-n:]).strip(".").lower() in _REGION_WORDS:
                place = web.geocode(" ".join(words[:-n]) + ", " + " ".join(words[-n:]))
                if place:
                    return place
        return None
    if len(parts) > 1:  # "Portland, Maine" / "Paris, TX"
        wants = {p.casefold() for p in parts[1:] if p}
        def matches_region(r):
            labels = {str(r.get(k, "")).casefold() for k in ("admin1", "country", "country_code")}
            if r.get("country_code") == "US":
                labels.update(code.lower() for code, state in _US_REGIONS.items() if state.casefold() == str(r.get("admin1")).casefold())
                labels.add("usa")
            if r.get("country_code") == "GB":
                labels.add("uk")
            return wants <= labels
        res = [r for r in res if matches_region(r)]
    if not res:
        return None
    r = res[0]
    place = {"name": r["name"], "region": r.get("admin1") or "", "country": r.get("country_code") or "", "lat": r["latitude"],
             "lon": r["longitude"], "timezone": r.get("timezone")}
    if not web.publicweb.active():
        web.STORE.put(k, place, disk=True)
    return place


_MONTH_DAY = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(\d{4}))?\b", re.I)


_NAME = r"[^\W\d_][\w.'’-]*(?:,? +[^\W\d_][\w.'’-]*){0,3}"
_BESIDE = re.compile(rf"(?:.*\b(?:weather|forecast|temperature)\s+(?P<after>{_NAME})|(?P<before>{_NAME})\s+(?:weather|forecast|temperature)\b.*)", re.I)
# Words that sit beside "weather" or answer "Which city?" without naming a place.
_NOT_PLACE = frozenset("""a about advisory alert alerts all am an and any app are bad be bot call can cancel channel check city climate
could cold color colour cool current currently daily data day days degrees did do does don't dry evening extended extreme feel
feels fine for forget forecast from get getting give going good great guess has have hello help here hey hi high history hot
hourly how how's humid i i'm in inside is it it's its just later let like live local look looking low map maybe me mind month
morning my near need never next nice night no none nope not nothing now of ok okay on or our out outdoor outside please
probably radar rain rainy real really report right room sales same severe should show sky skip snow so somewhere station stop
storm sunny sure temp temperature tell terrible thank thanks that that's the there these think this time to today tomorrow
tonight tv unknown up update us vs wait warm warning warnings was wear week weekend were wet what whats what's when where
wherever which who why widget will wind windy with work would write yeah year yes yesterday you your""".split())


def _names_place(name: str) -> bool:
    return not any(w.strip(",.'’").replace("’", "'") in _NOT_PLACE for w in name.lower().split())


def place_reply(q: str) -> str | None:
    """The place in a short reply to "Which city?": "Dallas", "in dallas tx", "I'm in Austin, Texas", "75201"."""
    s = re.sub(r"^(?:(?:i'?m|i am|i live|we'?re|it'?s|try|use|check|for|in|at|near)\s+)+|\s+please$", "", q.strip(" .?!").replace("’", "'"), flags=re.I)
    if re.fullmatch(r"\d{5}", s):
        return s
    if len(s) < 2 or len(s) > 60 or not re.fullmatch(_NAME, s) or not _names_place(s):
        return None
    return s.title() if s.islower() else s


def weather_place(q: str) -> str | None:
    q = web.WEATHER_PERIOD_RE.sub(" ", _MONTH_DAY.sub(" ", q)).strip()
    code = re.search(r"\b(?:in|at|for|near|around)\s+(\d{5})\b", q, re.I)
    if code:
        return code[1]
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
    # "weather dallas", "Dallas weather tomorrow", "what's the Austin forecast"
    s = re.sub(r"\b(?:right now|now|tonight|please|this (?:morning|afternoon|evening)|like)\b", " ", q, flags=re.I)
    s = re.sub(r"^(?:(?:hey|ok|capy|show|me|give|get|check|tell|what(?:['’]?s| is)|how(?:['’]?s| is)|the|current|local)\b[, ]*)+", "", s.strip(" ?!.,"), flags=re.I)
    m = _BESIDE.fullmatch(re.sub(r"\s+", " ", s))
    name = m and (m["after"] or m["before"])
    if name and _names_place(name):
        return name.title() if name.islower() else name
    return None


def weather(q: str, home: str = "", units: str = "us") -> dict | None:
    # This provider supplies a current observation and forecasts, not historical observations.
    if web.historical_weather_route(q) == "weather":
        return {"need": "The weather feed doesn't provide historical observations for that question.",
                "reason": "absent_evidence"}
    name = web.weather_place(q) or home
    if not name and web.publicweb.active():
        return {"need": "Which city should I check? You can reply with just its name. Shield keeps your saved city private.", "ask": "place"}
    if not name:
        return {"cards": [], "text": "", "need": "Which city? (Tip: set your home city in Preferences → Web answers.)", "ask": "place"}
    place = web.geocode(name)
    if not place:
        return {"cards": [], "text": "", "need": f"I couldn't find a place called {name}. Which city should I check?", "ask": "place"}
    f = units != "metric"
    j = web.fetch("https://api.open-meteo.com/v1/forecast",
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
    intent = web.weather_intent(q)
    answer = ""
    # which day is the question about? (Gemma otherwise tends to answer for today)
    names = {"mon": "monday", "tue": "tuesday", "wed": "wednesday", "thu": "thursday", "fri": "friday", "sat": "saturday", "sun": "sunday"}
    if ask_i >= len(days):
        return unavailable
    ask_day = days[ask_i]
    ask_label = ("today" if ask_i == 0 else "tomorrow" if ask_i == 1 else "on " + names.get(ask_day["day"].lower()[:3], ask_day["day"]).title()) if ask_day else ""
    if ask_day and re.search(r"\b(umbrella|rain ?(coat|jacket|boots|gear)|will it (rain|snow)|is it going to (rain|snow))\b", ql):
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
    if not answer and intent.get("mode") != "llm":
        if intent["name"] == "tomorrow" and len(days) > 1:
            t = days[1]
            answer = f"Tomorrow in {place['name']}: {t['cond'].lower()}, high {t['hi']}{deg}, low {t['lo']}{deg}, {t['rain']}% chance of {facts['tomorrow.wet']}."
        elif intent["name"] == "weekend" and ("sat.hi" in facts or "sun.hi" in facts):
            answer = f"This weekend in {place['name']}: " + "; ".join(
                f"{nm} {facts[k + '.cond']}, high {facts[k + '.hi']}{deg}, low {facts[k + '.lo']}{deg}, {facts[k + '.rain']}% chance of {facts[k + '.wet']}"
                for nm, k in (("Saturday", "sat"), ("Sunday", "sun")) if k + ".hi" in facts) + "."
        elif intent["name"] == "week":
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
