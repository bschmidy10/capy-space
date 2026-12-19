"""Day in review: an end-of-day recap of one day, from what Capy already keeps on this computer.

  * What you worked on: the windows you spent the most time in (from screen history).
  * Where the time went: active time per app and website (the same counting as Where my time went).
  * Meetings you had, and the promises you made that day, plus anything still due or overdue.

It can come as an optional evening notification (Settings › Briefings & notifications, off unless you turn it on,
at 6 PM unless you choose another time). The notification only says the recap is ready, with counts; the page shows
the rest, and only while Capy is unlocked. Nothing here goes online or calls a model.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import timereport
from branding import HUB_TITLES

TOP_WINDOWS = 6
TOP_APPS = 6
MIN_WINDOW_MINUTES = 2
DEFAULT_TIME = "18:00"


def _minutes(seconds: float) -> int:
    return int(round(seconds / 60))


def fmt(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return (f"{h}h {m}m" if m else f"{h}h") if h else f"{m}m"


def worked_on(rows, bounds) -> list[dict]:
    """The windows with the most time, from History rows of (app, title, ts) in time order within one day."""
    spent: dict[tuple[str, str], dict] = {}
    for current, following in zip(rows, [*rows[1:], None]):
        app, title, ts = current
        seconds = min(timereport.AWAY, following[2] - ts) if following else min(timereport.LAST, max(0.0, bounds[-1] - ts))
        title = " ".join(str(title or "").split())
        name = timereport.briefing.app_name(app)
        if (seconds <= 0 or timereport._skipped(app) or not title or title == name
                or any(t in title for t in HUB_TITLES) or name in HUB_TITLES):
            continue
        entry = spent.setdefault((name, title), {"app": name, "raw_app": app, "title": title[:140], "seconds": 0.0, "first": ts})
        entry["seconds"] += seconds
    top = sorted(spent.values(), key=lambda e: -e["seconds"])
    return [{"app": e["app"], "raw_app": e["raw_app"], "title": e["title"], "minutes": _minutes(e["seconds"]),
             "first": e["first"]}
            for e in top[:TOP_WINDOWS] if _minutes(e["seconds"]) >= MIN_WINDOW_MINUTES]


def build(c, day: date | None, *, historydb, meeting_list: list[dict], promise_items: list[dict],
          now: datetime | None = None) -> dict:
    """The recap for `day` (default today). `c` is an open History connection inside a grant."""
    import promises
    now = now or datetime.now()
    day = day or now.date()
    bounds = timereport.day_bounds(day, 1)
    start, end = bounds
    day_rows = historydb.rows(c, "time_spent", start, end)
    spent = timereport.summarize(day_rows, bounds)
    windows = worked_on(historydb.rows(c, "day", start, end), bounds)
    apps = sorted(spent["apps"].values(), key=lambda a: -a["seconds"])
    shown = [a for a in apps[:TOP_APPS] if _minutes(a["seconds"]) >= 1]
    meetings = []
    for m in meeting_list:
        if start <= float(m.get("started") or 0) < end:
            n = m.get("notes") or {}
            meetings.append({"id": m["id"], "title": m.get("title") or n.get("title") or "Untitled meeting",
                             "started": m["started"], "duration": m.get("duration", 0), "summary": n.get("summary", ""),
                             "actions": len(n.get("action_items") or []), "status": m.get("status")})
    meetings.sort(key=lambda m: m["started"])
    made = [promises.public(i, now) for i in promise_items
            if start <= float(i.get("found") or 0) < end and i.get("status") != "dismissed"]
    made.sort(key=lambda p: p.get("found") or 0)
    made_ids = {p["id"] for p in made}
    today = day == now.date()
    due = []
    if today:
        horizon = (day + timedelta(days=1)).isoformat()
        due = [promises.public(i, now) for i in promise_items
               if i.get("status") in ("new", "added") and i.get("due") and i["due"][:10] < horizon and i["id"] not in made_ids]
        due.sort(key=lambda p: p["due"])
    total = _minutes(spent["total"])
    out = {
        "date": day.isoformat(), "today": today,
        "since": start, "until": end,
        "previous": (day - timedelta(days=1)).isoformat(),
        "next": (day + timedelta(days=1)).isoformat() if day < now.date() else None,
        "minutes": total,
        "first": day_rows[0][2] if day_rows else None,
        "last": day_rows[-1][2] if day_rows else None,
        "apps": [{"name": a["name"], "app": a["raw"].most_common(1)[0][0], "minutes": _minutes(a["seconds"])} for a in shown],
        "other_apps_minutes": max(0, total - sum(_minutes(a["seconds"]) for a in shown)),
        "sites": [{"site": s, "minutes": _minutes(sec)} for s, sec in spent["sites"].most_common(TOP_APPS)
                  if _minutes(sec) >= 1],
        "worked_on": windows,
        "meetings": meetings,
        "promises_made": made,
        "promises_due": due,
    }
    out["headline"] = headline(out)
    return out


def headline(r: dict) -> str:
    """One line for the notification: counts and app names only, never window titles or promise text."""
    if not r["minutes"] and not r["meetings"] and not r["promises_made"]:
        return "A quiet day: nothing in screen history, meetings or promises yet."
    bits = []
    if r["minutes"]:
        top = [a["name"] for a in r["apps"][:2]]
        bits.append(f"{fmt(r['minutes'])} active" + (f", mostly in {' and '.join(top)}" if top else "") + ".")
    if r["meetings"]:
        bits.append(f"{len(r['meetings'])} meeting{'s' if len(r['meetings']) != 1 else ''}.")
    if r["promises_made"]:
        bits.append(f"{len(r['promises_made'])} new promise{'s' if len(r['promises_made']) != 1 else ''}.")
    return " ".join(bits)


def due_now(cfg: dict, now: datetime, last_sent: str | None) -> bool:
    """Is the evening recap notification due? Once a day, from the chosen time until three hours after it."""
    if not cfg.get("recap_evening"):
        return False
    today = now.strftime("%Y-%m-%d")
    if last_sent == today:
        return False
    raw = str(cfg.get("recap_time") or DEFAULT_TIME)
    try:
        hh, mm = (int(x) for x in raw.split(":"))
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError
    except ValueError:
        hh, mm = 18, 0
    at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return at <= now <= at + timedelta(hours=3)

