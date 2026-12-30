"""The names of the people in your meeting notes, for Capy Shield to hide.

Who counts as a person: the attendees of your meetings (from the calendar event a recording matched) and the
voices in a transcript that you or Capy named ("Speaker 2" -> "Dana"). Nothing is looked up online or stored.
"""
from __future__ import annotations

import re

GENERIC = re.compile(r"(?i)(?:speaker \d+|you|others|me|unknown|guest)")


def key(name: str) -> str:
    return " ".join(re.findall(r"\w+", (name or "").casefold()))


def in_meeting(m: dict) -> list[dict]:
    """The other people in one meeting: calendar attendees (not you) and named voices, each once."""
    out: dict[str, dict] = {}
    for a in (m.get("calendar") or {}).get("attendees") or []:
        if a.get("me"):
            continue
        name = (a.get("name") or "").strip() or (a.get("email") or "").split("@")[0]
        k = key(name)
        if len(k) >= 2 and not GENERIC.fullmatch(name):
            out.setdefault(k, {"name": name, "email": (a.get("email") or "").strip()})
    for label, voice in (m.get("speakers") or {}).items():
        name = ((voice or {}).get("name") or "").strip()
        if label == "You" or not name or GENERIC.fullmatch(name):
            continue
        k = key(name)
        # "Dana" said in a call is the same person as the invited "Dana Lee".
        match = next((x for x in out if x == k or x.split()[0] == k or k.split()[0] == x), None) if k else None
        if match is None and len(k) >= 2:
            out[k] = {"name": name, "email": ""}
    return list(out.values())


def directory(meeting_list: list[dict]) -> list[dict]:
    """Everyone you've met with, most recent first: {name, email, meetings, last}."""
    people: dict[str, dict] = {}
    for m in meeting_list:
        started = float(m.get("started") or 0)
        for p in in_meeting(m):
            k = key(p["name"])
            # A first name alone joins the full name it belongs to, when there is exactly one.
            if k not in people and len(k.split()) == 1:
                full = [x for x in people if x.split()[0] == k]
                if len(full) == 1:
                    k = full[0]
            entry = people.setdefault(k, {"name": p["name"], "email": p["email"], "meetings": 0, "last": 0.0})
            if len(p["name"]) > len(entry["name"]) and len(key(p["name"]).split()) > len(k.split()):
                entry["name"] = p["name"]
            entry["email"] = entry["email"] or p["email"]
            entry["meetings"] += 1
            entry["last"] = max(entry["last"], started)
    # A full name seen later absorbs the first-name-only entry made earlier.
    for k in [k for k in people if len(k.split()) == 1]:
        full = [x for x in people if x != k and x.split()[0] == k]
        if len(full) == 1:
            entry, into = people.pop(k), people[full[0]]
            into["meetings"] += entry["meetings"]
            into["last"] = max(into["last"], entry["last"])
    return sorted(people.values(), key=lambda p: (-p["last"], p["name"].casefold()))
