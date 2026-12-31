"""Weather for websearch: which place a weather question is about, and the morning briefing's forecast (Open-Meteo, no
key). Weather questions themselves are answered from an ordinary web search.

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
__all__ = ["WEATHER_RE", "WMO", "_MONTH_DAY", "_US_REGIONS", "geocode", "place_reply", "weather",
           "weather_place"]


# --------------------------------------------------------------------------- weather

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


def weather(city: str, units: str = "us") -> dict | None:
    """The forecast card for the morning briefing and the rain reminder, or None without a current observation."""
    place = web.geocode(city)
    if not place:
        return None
    f = units != "metric"
    j = web.fetch("https://api.open-meteo.com/v1/forecast",
              {"latitude": place["lat"], "longitude": place["lon"], "timezone": "auto", "forecast_days": 6,
               "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
               "hourly": "temperature_2m,precipitation_probability,weather_code",
               "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,uv_index_max",
               "temperature_unit": "fahrenheit" if f else "celsius", "wind_speed_unit": "mph" if f else "kmh", "forecast_hours": 12},
              ttl=600, timeout=4)
    cur, d, hr = j.get("current") or {}, j.get("daily") or {}, j.get("hourly") or {}
    try:
        observed = datetime.fromisoformat(cur["time"])
        offset = j.get("utc_offset_seconds")
        if observed.tzinfo is None and offset is not None:
            observed = observed.replace(tzinfo=timezone(timedelta(seconds=int(offset))))
        if (observed.tzinfo is None or not -1800 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 7200
                or d["time"][0] != observed.date().isoformat()):
            return None
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return None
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
    return {"type": "weather", "place": where, "temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
            "cond": cond, "icon": icon, "wind": round(cur["wind_speed_10m"]), "humidity": cur["relative_humidity_2m"], "deg": deg,
            "windu": wind, "days": days, "hours": hours, "uv": (d.get("uv_index_max") or [None])[0]}
