"""Click to Do's actions that don't depend on the OS: the prompts, the calendar event, the request to the model.

Windows' Tk overlay (clicktodo.py) and the Mac menu-bar app's overlay (macos/Sources/CapySpace/ClickToDo.swift, through
/api/clicktodo/action in myrecall.py) both use these, so the two platforms give the same answers.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta


PROMPTS = {
    "Summarize": "Summarize the following text in 3-5 short bullet points. Output only the bullets.",
    "Explain": "Explain the following text in plain, simple language for a non-expert. Be concise.",
    "Rewrite: more formal": "Rewrite the following text to be more formal and professional. Output only the rewritten text.",
    "Rewrite: more casual": "Rewrite the following text to be more casual and friendly. Output only the rewritten text.",
    "Rewrite: shorter": "Rewrite the following text to be about half as long, keeping the key points. Output only the rewritten text.",
    "Rewrite: fix grammar": "Fix spelling and grammar in the following text without changing its meaning. Output only the corrected text.",
}
LANGS = ["English", "Spanish", "French", "German", "Italian", "Portuguese", "Japanese", "Chinese", "Korean"]


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def resolve_dates(text: str, now: datetime | None = None) -> str:
    """Rewrite 'today', 'tomorrow', '(this|next) <weekday>' into explicit dates the model can copy."""
    now = now or datetime.now()

    def wd(m):
        target = [w[:3] for w in WEEKDAYS].index(m.group(2).lower()[:3])
        ahead = (target - now.weekday()) % 7 or 7  # always a future day
        d = now + timedelta(days=ahead)
        return f"{d:%A %Y-%m-%d}"

    text = re.sub(r"\btoday\b", f"{now:%A %Y-%m-%d}", text, flags=re.I)
    text = re.sub(r"\btomorrow\b", f"{now + timedelta(days=1):%A %Y-%m-%d}", text, flags=re.I)
    # leave weekdays alone when an explicit date follows (e.g. "Friday Dec 4")
    return re.sub(r"\b(next |this |on )?(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b"
                  r"(?!,?\s+(?:\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))", wd, text, flags=re.I)


def calendar_prompt() -> str:
    """Small models can't do date math, so hand them a lookup table of the coming days."""
    now = datetime.now()
    days = "\n".join(
        f"- {(now + timedelta(days=i)):%A %Y-%m-%d}" + (" (today)" if i == 0 else " (tomorrow)" if i == 1 else "")
        for i in range(15))
    return ("Extract one calendar event from the text. Current time: " + now.strftime("%A %Y-%m-%d %H:%M") + ".\n"
            "Use this table to turn weekday names into dates. 'This <weekday>' or just '<weekday>' means the first "
            "matching day after today; 'next <weekday>' means the same unless that day is tomorrow.\n" + days + "\n"
            'Reply with ONLY a JSON object: {"title": str, "start": "YYYY-MM-DDTHH:MM", '
            '"end": "YYYY-MM-DDTHH:MM" or null, "location": str or null, "notes": str or null}.')


def make_ics(ev: dict) -> str:
    def ts(s):
        return datetime.fromisoformat(s).strftime("%Y%m%dT%H%M%S")
    start = ev.get("start") or datetime.now().replace(minute=0, second=0, microsecond=0).isoformat()
    end = ev.get("end") or (datetime.fromisoformat(start) + timedelta(hours=1)).isoformat()
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MyRecall//Click to Do//EN", "BEGIN:VEVENT",
        f"UID:{int(time.time() * 1000)}@myrecall", f"DTSTAMP:{datetime.now().strftime('%Y%m%dT%H%M%S')}",
        f"DTSTART:{ts(start)}", f"DTEND:{ts(end)}", f"SUMMARY:{esc(ev.get('title') or 'Event')}",
        f"LOCATION:{esc(ev.get('location'))}", f"DESCRIPTION:{esc(ev.get('notes'))}", "END:VEVENT", "END:VCALENDAR", ""])

ACTIONS = set(PROMPTS) | {"Translate", "Ask", "Describe", "Calendar"}
PLAIN = " Write plain text only: no Markdown, no asterisks, no headings."


def request(action: str, text: str = "", question: str = "", language: str = "", image: str | None = None,
            table: str = ""):
    """(system, user content, max_tokens) for one action, or a ValueError the user can read.
    `image` is a data:image/... URL of the selection (Ask and Describe look at it).
    `table` is the table read from it, one row per line (Ask, Summarize and Explain)."""
    text = (text or "").strip()[:12000]
    if action not in ACTIONS:
        raise ValueError("Unknown action.")
    if action in ("Ask", "Describe"):
        if not image:
            raise ValueError("Select part of the screen first.")
        if action == "Ask":
            question = (question or "").strip()[:1000]
            if not question:
                raise ValueError("Type a question first.")
            system = "Answer the user's question about the part of their screen they selected (shown as an image). Be concise."
            words = f"Text read from the selection (may be empty):\n\"\"\"\n{text}\n\"\"\"\n\n"
            if table.strip():  # text recognition reads small numbers better than the model sees them
                words += f"The table in it, one row per line:\n\"\"\"\n{table.strip()[:6000]}\n\"\"\"\nTake names and numbers from this table.\n\n"
            words += f"Question: {question}"
        else:
            system = ("Describe what is shown in the image clearly and concisely: the main subject, notable details, and "
                      "any visible text. Two to four sentences.")
            words = "Describe this."
        return system + PLAIN, [{"type": "text", "text": words}, {"type": "image_url", "image_url": {"url": image}}], 700
    if not text:
        raise ValueError("No text selected. Edit the box above or select again.")
    if action == "Translate":
        if language not in LANGS:
            raise ValueError("Choose a language.")
        return f"Translate the following text into {language}. Output only the translation." + PLAIN, text, 700
    if action == "Calendar":
        return calendar_prompt(), resolve_dates(text), 200
    if table.strip() and action in ("Summarize", "Explain"):  # the text alone can list a table column by column
        text += f"\n\nThe table in it, one row per line:\n{table.strip()[:6000]}"
    return PROMPTS[action] + PLAIN, text, 700


def parse_event(raw: str) -> dict:
    """The model's calendar reply -> {"title", "start", ...}; ValueError when there is no usable event in it."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError("no event found")
    ev = json.loads(m.group(0))
    if not isinstance(ev, dict):
        raise ValueError("no event found")
    for key in ("start", "end"):
        if ev.get(key):
            datetime.fromisoformat(str(ev[key]))  # ValueError for a date the model made up
    return ev


def event_fields(ev: dict) -> dict:
    """The event as plain fields for the Mac app to save with EventKit: a start (this hour if the text had none)
    and an end (an hour later if none), as local "YYYY-MM-DDTHH:MM" times, the same defaults as make_ics."""
    start = datetime.fromisoformat(str(ev.get("start"))) if ev.get("start") else \
        datetime.now().replace(minute=0, second=0, microsecond=0)
    end = datetime.fromisoformat(str(ev["end"])) if ev.get("end") else start + timedelta(hours=1)
    if end <= start:
        end = start + timedelta(hours=1)
    text = lambda key, limit: str(ev.get(key) or "").strip()[:limit]
    return {"title": text("title", 200) or "Event", "start": start.strftime("%Y-%m-%dT%H:%M"),
            "end": end.strftime("%Y-%m-%dT%H:%M"), "location": text("location", 300), "notes": text("notes", 2000)}


def clean(text: str) -> str:
    """Strip the Markdown small models add anyway (bold, headings, * bullets)."""
    text = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), text)
    return re.sub(r"(?m)^#{1,6}\s+|^\s*\*\s+", lambda m: "" if "#" in m.group(0) else "• ", text)
