"""Ask Capy's Today strip: the next meeting, open promises and the last few moments from screen history.

Everything here is already on this device and locked with the rest of your personal data. The route only answers
while Capy is unlocked; nothing is sent anywhere and no model runs.
"""
from __future__ import annotations

import time

import history as historydb

MOMENT_HOURS = 24
MOMENTS = 3
PROMISES = 3


def moments(c, now: float, limit: int = MOMENTS) -> list[dict]:
    """The newest snapshots from different windows in the last day: one per app and title, newest first."""
    seen, out = set(), []
    for row in historydb.timeline(c, now + 1, 60):
        if row["ts"] < now - MOMENT_HOURS * 3600:
            break
        key = ((row.get("app") or "").casefold(), (row.get("title") or "").casefold())
        if key in seen or not (row.get("app") or row.get("title")):
            continue
        seen.add(key)
        out.append({"id": row["id"], "ts": row["ts"], "app": row.get("app") or "",
                    "title": (row.get("title") or "")[:140]})
        if len(out) == limit:
            break
    return out


def build(c, cfg: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    import meetingcalendar
    import promises
    meeting = meetingcalendar.next_event(now) if cfg.get("meetings_calendar", True) else None
    open_promises = []
    if cfg.get("promises", True):
        open_promises = [{"id": p["id"], "task": p["task"], "due_label": p["due_label"], "overdue": p["overdue"]}
                         for p in promises.for_briefing(limit=PROMISES)]
    return {"meeting": meeting, "promises": open_promises, "moments": moments(c, now)}
