"""Where my time went: active time per app and website for one week, from screen History.

History saves a snapshot whenever the screen changes, so the time until the next snapshot is time spent in the
snapshot's app (and website, for a browser). A gap longer than AWAY counts as AWAY at most: you were probably
reading, or away from the computer. The last snapshot in the week counts LAST. Lock screens, screen savers and
system shells are left out. Nothing leaves the computer; this only reads History.
"""
from __future__ import annotations

import bisect
import collections
from datetime import date, datetime, timedelta

import briefing
import history as historydb

AWAY = 600.0
LAST = 60.0
TOP = 10
# Windows and macOS plumbing, not apps you spent time in. Compared in lowercase without ".exe".
SKIP = frozenset({
    "lockapp", "logonui", "searchhost", "searchapp", "shellexperiencehost", "startmenuexperiencehost", "textinputhost",
    "applicationframehost", "screensaverengine", "loginwindow", "dock", "systemuiserver", "controlcenter",
    "notificationcenter", "windowmanager", "usernotificationcenter",
})


def week_start(day: date) -> date:
    """The Monday that starts the week holding `day`."""
    return day - timedelta(days=day.weekday())


def day_bounds(monday: date, days: int = 7) -> list[float]:
    """Local midnights from `monday` through the day after the last one (a daylight-saving day is 23 or 25 hours)."""
    return [datetime.combine(monday + timedelta(days=i), datetime.min.time()).timestamp() for i in range(days + 1)]


def _skipped(app: str) -> bool:
    base = (app or "").strip().lower()
    return not base or base.removesuffix(".exe") in SKIP


def summarize(rows, bounds) -> dict:
    """Seconds per day, app and website for History rows of (app, site, ts) in time order inside `bounds`."""
    per_day = [0.0] * (len(bounds) - 1)
    apps: dict[str, dict] = {}
    sites: collections.Counter = collections.Counter()
    for current, following in zip(rows, [*rows[1:], None]):
        app, site, ts = current
        spent = min(AWAY, following[2] - ts) if following else min(LAST, max(0.0, bounds[-1] - ts))
        if spent <= 0 or _skipped(app) or not bounds[0] <= ts < bounds[-1]:
            continue
        day = bisect.bisect_right(bounds, ts) - 1
        name = briefing.app_name(app)
        entry = apps.setdefault(name.lower(), {"name": name, "raw": collections.Counter(), "seconds": 0.0,
                                               "days": [0.0] * len(per_day)})
        entry["raw"][app] += spent
        entry["seconds"] += spent
        entry["days"][day] += spent
        per_day[day] += spent
        if site:
            sites[site] += spent
    return {"days": per_day, "apps": apps, "sites": sites, "total": sum(per_day)}


def _minutes(seconds: float) -> int:
    return int(round(seconds / 60))


def week(c, day: date | None = None, *, top: int = TOP) -> dict:
    """The week holding `day` (default today), Monday to Sunday, with last week's total for comparison."""
    monday = week_start(day or date.today())
    bounds = day_bounds(monday)
    previous = day_bounds(monday - timedelta(days=7))
    now = summarize(historydb.rows(c, "time_spent", bounds[0], bounds[-1]), bounds)
    before = summarize(historydb.rows(c, "time_spent", previous[0], previous[-1]), previous)
    apps = sorted(now["apps"].values(), key=lambda a: -a["seconds"])
    sites = now["sites"].most_common()
    shown_apps = [a for a in apps[:top] if _minutes(a["seconds"]) >= 1]
    shown_sites = [(s, sec) for s, sec in sites[:top] if _minutes(sec) >= 1]
    total = now["total"]
    return {
        "start": monday.isoformat(),
        "end": (monday + timedelta(days=6)).isoformat(),
        "since": bounds[0], "until": bounds[-1],
        "this_week": monday == week_start(date.today()),
        "minutes": _minutes(total),
        "previous_minutes": _minutes(before["total"]),
        "days": [{"date": (monday + timedelta(days=i)).isoformat(), "minutes": _minutes(s)} for i, s in enumerate(now["days"])],
        "apps": [{"name": a["name"], "app": a["raw"].most_common(1)[0][0], "minutes": _minutes(a["seconds"]),
                  "days": [_minutes(s) for s in a["days"]]} for a in shown_apps],
        "other_apps_minutes": _minutes(total - sum(a["seconds"] for a in shown_apps)),
        "sites": [{"site": s, "minutes": _minutes(sec)} for s, sec in shown_sites],
        "site_minutes": _minutes(sum(now["sites"].values())),
    }
