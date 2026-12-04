"""Invented provider-shaped recordings for 2026-11-28 18:00 UTC. All scores and observations are fictional."""
import copy
from datetime import date, timedelta


def team(i, city, name):
    return dict(id=str(i), location=city, name=name, shortDisplayName=name,
                displayName=f"{city} {name}", abbreviation=name[:3].upper())


CELTICS = team(2, "Boston", "Celtics")
LAKERS = team(3, "Los Angeles", "Lakers")
NY = team(4, "New York", "Giants")
SF = team(5, "San Francisco", "Giants")
AWAY = team(9, "Port", "Owls")
LEAGUES = {"football/nfl": [NY], "basketball/nba": [CELTICS, LAKERS], "baseball/mlb": [SF],
           "hockey/nhl": [], "basketball/wnba": [], "soccer/usa.1": [], "soccer/eng.1": [], "soccer/esp.1": []}
GEO = {"Denver": (39.7, -105.0, "Colorado"), "Seattle": (47.6, -122.3, "Washington")}
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ESPN = "https://site.api.espn.com/apis/site/v2/sports"


def game(home, scores, record):
    us, them = scores
    sides = [dict(homeAway="home", team=home, score=str(us), winner=us > them, records=[{"type":"total", "summary": record}]),
             dict(homeAway="away", team=AWAY, score=str(them), winner=them > us)]
    return dict(id=f"70{home['id']}", date="2026-11-24T18:00:00Z",
                competitions=[dict(status={"type": dict(state="post", completed=True, shortDetail="Final")},
                                   competitors=sides)])


def forecast(city, stale):
    today = date(2026, 11, 20 if stale else 28)
    temp = 41 if city == "Denver" else 52
    offset = -7 if city == "Denver" else -8
    return dict(utc_offset_seconds=offset*3600, current=dict(time=f"{today}T{18+offset:02}:00", temperature_2m=temp, apparent_temperature=temp-1,
                             wind_speed_10m=4, relative_humidity_2m=45, weather_code=0),
                daily=dict(time=[str(today + timedelta(days=i)) for i in range(3)], weather_code=[0, 61, 0],
                           temperature_2m_max=[temp+3, temp+17, temp+10], temperature_2m_min=[31, 38, 33],
                           precipitation_probability_max=[2, 70, 3]))


class ProviderUnavailable(Exception):
    pass


def recordings(case):
    # A key includes the complete URL and meaningful request parameters. No catch-all response.
    out = {}
    def add(url, params, tag, payload):
        out[url, tuple(sorted(params.items()))] = tag, payload

    for city, (lat, lon, region) in GEO.items():
        add(GEO_URL, dict(name=city, count=5, language="en"), "geo." + city,
            {"results": [dict(name=city, latitude=lat, longitude=lon, admin1=region, country_code="US")]})
        args = dict(latitude=lat, longitude=lon, timezone="auto", forecast_days=6,
                    current="temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m,is_day,precipitation",
                    hourly="temperature_2m,precipitation_probability,weather_code",
                    daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,uv_index_max",
                    temperature_unit="fahrenheit", wind_speed_unit="mph", forecast_hours=12)
        add(FORECAST_URL, args, "forecast." + city, ProviderUnavailable("fixture provider unavailable")
            if case == "missing_public" else forecast(city, case == "stale_public"))

    for path, teams in LEAGUES.items():
        root = f"{ESPN}/{path}"
        league = path.split("/")[-1]
        add(root + "/teams", {}, "catalog." + league, {"sports": [{"leagues": [{"teams": [{"team": t} for t in teams]}]}]})
        board = []
        for t in teams:
            i = t["id"]
            event = game(t, (86, 93) if i == "3" else (104, 99), "8-4")
            add(f"{root}/teams/{i}/schedule", {}, "schedule." + i, {"events": [event]})
            add(f"{root}/teams/{i}", {}, "record." + i, {"team": dict(t, record={"items": [{"type": "total", "summary": "12-6"}]})})
            add(root + "/summary", {"event": event["id"]}, "summary." + i, {"boxscore": {"players": []}})
            if case == "conflicting_public" and i == "2":
                # Two final reports for the same event with opposite winners and no revision timestamp.
                board.append(game(t, (97, 99), "7-5"))
        add(root + "/scoreboard", {}, "board." + league, {"events": board})
    return out


def file_rows(case):
    rows = [(101, "Atlas handbook A.txt", "The Atlas handbook sets the annual renewal fee at $47.")]
    if case == "unsupported_file":
        rows[0] = (101, "Atlas handbook A.txt", "The Atlas handbook describes renewal by mail. Bring a stamped envelope.")
    if case == "conflicting_file":
        rows.append((102, "Atlas handbook B.txt", "The Atlas handbook sets the annual renewal fee at $63."))
    return copy.deepcopy(rows)
