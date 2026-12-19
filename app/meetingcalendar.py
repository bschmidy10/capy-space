"""Calendar-aware meeting notes: which calendar event was on when a recording started, and who was invited.

Read on this device only: Calendar (EventKit) on a Mac, classic Outlook (if it is already running) on Windows. Nothing
is written to the calendar and nothing is sent anywhere. The match is made from the recording's start time, so it
also works after the fact, for example once Calendar access was granted mid-meeting.
"""
from __future__ import annotations

import logging
import sys
import threading
import time

log = logging.getLogger("meetingcalendar")
EARLY = 15 * 60   # a recording that starts up to 15 min before an event belongs to it
LATE = 5 * 60     # ...or during it, up to 5 min before it ends
MAX_ATTENDEES = 40


def pick(events: list[dict], t: float, app: str = "") -> dict | None:
    """The event a recording that started at t belongs to. Prefers events with other people, then ones whose
    location or notes mention the call app ("zoom.us", "teams.microsoft.com"), then the closest start."""
    app_key = {"zoom": "zoom", "teams": "teams", "webex": "webex", "meet": "meet.google", "slack": "slack"}
    key = next((v for k, v in app_key.items() if k in (app or "").lower()), None)
    fits = [e for e in events if not e.get("all_day") and e["start"] - EARLY <= t <= e["end"] - min(LATE, (e["end"] - e["start"]) / 2)]
    if not fits:
        return None

    def score(e):
        where = f"{e.get('location', '')} {e.get('url', '')} {e.get('notes', '')}".lower()
        others = sum(1 for a in e.get("attendees") or [] if not a.get("me"))
        return (others > 0, bool(key and key in where), -abs(e["start"] - t))
    return max(fits, key=score)


def public(e: dict | None) -> dict | None:
    """What a meeting keeps: title, times, organizer and attendees (names and emails). No notes or links."""
    if not e:
        return None
    people = []
    for a in (e.get("attendees") or [])[:MAX_ATTENDEES]:
        name, email = (a.get("name") or "").strip()[:80], (a.get("email") or "").strip()[:120]
        if name or email:
            people.append({"name": name or email.split("@")[0], "email": email, **({"me": True} if a.get("me") else {})})
    return {"title": (e.get("title") or "").strip()[:120], "start": e["start"], "end": e["end"],
            "organizer": (e.get("organizer") or "").strip()[:80], "attendees": people, "source": e.get("source", "")}


def event_at(t: float, app: str = "") -> dict | None:
    """The calendar event a recording started at t belongs to, or None (no match, no access, unsupported)."""
    events: list[dict] = []
    try:
        if sys.platform == "darwin":
            events = _mac_events(t - 12 * 3600, t + 12 * 3600)
        elif sys.platform == "win32":
            events = _outlook_events(t - 12 * 3600, t + 12 * 3600)
        else:
            return None
    except Exception as e:
        log.info("calendar lookup: %s", e)
        return None
    return public(pick(events, t, app))


_next_cache: dict = {}
NEXT_CACHE_SECONDS = 60


def next_event(now: float | None = None, hours: float = 12) -> dict | None:
    """The meeting on now or coming up next within `hours`, for Ask Capy's Today strip, or None. Reads only a calendar
    Capy may already use (it never asks for access or starts Outlook) and keeps the answer for a minute."""
    now = time.time() if now is None else now
    cached = _next_cache.get("value")
    if cached is not None and now - cached[0] < NEXT_CACHE_SECONDS:
        events = cached[1]
    else:
        events = []
        try:
            if sys.platform == "darwin" and calendar_access() == "granted":
                events = _mac_events(now - 3 * 3600, now + hours * 3600)
            elif sys.platform == "win32":
                events = _outlook_events(now - 3 * 3600, now + hours * 3600)
        except Exception as e:
            log.info("calendar lookup: %s", e)
        _next_cache["value"] = (now, events)
    upcoming = [item for item in events if not item.get("all_day") and item["end"] > now and item["start"] <= now + hours * 3600]
    if not upcoming:
        return None
    event = min(upcoming, key=lambda item: item["start"])
    others = sum(1 for a in event.get("attendees") or [] if not a.get("me"))
    return {"title": (event.get("title") or "").strip()[:120] or "Untitled event", "start": event["start"],
            "end": event["end"], "people": others, "now": event["start"] <= now, "source": event.get("source", "")}


# --------------------------------------------------------------------------- macOS: EventKit

_store = None
_asked = False


def _mac_store():
    """The event store once Calendar access is granted. The first call asks macOS (in the background, so starting
    notes never waits on the prompt); until the person answers, lookups find nothing."""
    global _store, _asked
    import EventKit as EK
    status = EK.EKEventStore.authorizationStatusForEntityType_(EK.EKEntityTypeEvent)
    full = getattr(EK, "EKAuthorizationStatusFullAccess", 3)
    if status == full:
        if _store is None:
            _store = EK.EKEventStore.alloc().init()
        return _store
    if status == EK.EKAuthorizationStatusNotDetermined and not _asked:
        _asked = True
        store = EK.EKEventStore.alloc().init()
        done = lambda granted, error: log.info("Calendar access %s", "granted" if granted else "declined")
        if hasattr(store, "requestFullAccessToEventsWithCompletion_"):  # macOS 14+
            store.requestFullAccessToEventsWithCompletion_(done)
        else:
            store.requestAccessToEntityType_completion_(EK.EKEntityTypeEvent, done)
    return None


def calendar_access() -> str:
    """"granted", "denied", "ask" (not asked yet) or "unsupported", for Settings."""
    if sys.platform != "darwin":
        return "granted" if sys.platform == "win32" else "unsupported"
    try:
        import EventKit as EK
    except ImportError:
        return "unsupported"
    status = EK.EKEventStore.authorizationStatusForEntityType_(EK.EKEntityTypeEvent)
    if status == getattr(EK, "EKAuthorizationStatusFullAccess", 3):
        return "granted"
    return "ask" if status == EK.EKAuthorizationStatusNotDetermined else "denied"


def _mac_events(t0: float, t1: float) -> list[dict]:
    from Foundation import NSDate
    store = _mac_store()
    if store is None:
        return []
    predicate = store.predicateForEventsWithStartDate_endDate_calendars_(
        NSDate.dateWithTimeIntervalSince1970_(t0), NSDate.dateWithTimeIntervalSince1970_(t1), None)
    out = []
    for ev in store.eventsMatchingPredicate_(predicate) or []:
        people = []
        for p in ev.attendees() or []:
            url = str(p.URL().absoluteString()) if p.URL() else ""
            people.append({"name": str(p.name() or ""), "email": url[7:] if url.startswith("mailto:") else "",
                           "me": bool(p.isCurrentUser())})
        organizer = ev.organizer()
        out.append({"title": str(ev.title() or ""), "start": ev.startDate().timeIntervalSince1970(),
                    "end": ev.endDate().timeIntervalSince1970(), "all_day": bool(ev.isAllDay()),
                    "location": str(ev.location() or ""), "url": str(ev.URL().absoluteString()) if ev.URL() else "",
                    "notes": str(ev.notes() or "")[:2000], "attendees": people,
                    "organizer": str(organizer.name() or "") if organizer else "", "source": "Calendar"})
    return out


# --------------------------------------------------------------------------- Windows: classic Outlook, only if running


def _outlook_events(t0: float, t1: float) -> list[dict]:
    import comtypes
    import comtypes.client
    comtypes.CoInitialize()
    try:
        try:
            outlook = comtypes.client.GetActiveObject("Outlook.Application", dynamic=True)
        except OSError:
            return []  # not running: never launch Outlook just to look
        items = outlook.GetNamespace("MAPI").GetDefaultFolder(9).Items  # 9 = olFolderCalendar
        items.IncludeRecurrences = True
        items.Sort("[Start]")
        fmt = lambda t: time.strftime("%m/%d/%Y %I:%M %p", time.localtime(t))
        found = items.Restrict(f"[Start] <= '{fmt(t1)}' AND [End] >= '{fmt(t0)}'")
        me = str(outlook.Session.CurrentUser.Name or "")
        out: list[dict] = []
        item = found.GetFirst()
        while item is not None and len(out) < 50:
            people = []
            for i in range(1, min(item.Recipients.Count, MAX_ATTENDEES) + 1):
                r = item.Recipients.Item(i)
                people.append({"name": str(r.Name or ""), "email": str(r.Address or "") if "@" in str(r.Address or "") else "",
                               "me": bool(me) and str(r.Name or "") == me})
            out.append({"title": str(item.Subject or ""), "start": _com_time(item.Start), "end": _com_time(item.End),
                        "all_day": bool(item.AllDayEvent), "location": str(item.Location or ""), "attendees": people,
                        "organizer": str(item.Organizer or ""), "source": "Outlook"})
            item = found.GetNext()
        return out
    finally:
        comtypes.CoUninitialize()


def _com_time(value) -> float:
    return value.timestamp() if hasattr(value, "timestamp") else float(value)


def lookup_async(t: float, app: str, done):
    """Look the event up off the caller's thread; done(event_or_None) is called when it's known."""
    threading.Thread(target=lambda: done(event_at(t, app)), daemon=True, name="meeting-calendar").start()
