"""People pages: everything about one person in one place, from what Capy already keeps.

Who counts as a person: the attendees of your meetings (from the calendar event a recording matched) and the
voices in a transcript that you or Capy named ("Speaker 2" -> "Dana"). There is no contact list to import and nothing
is looked up online.

What a person's page shows
  * Meetings they were in, newest first.
  * Promises: what you said you'd do that involves them (from a meeting they were in, or naming them, "send Dana the
    deck"), and the action items their meetings gave them.
  * Messages: mail and chat windows in your screen history that mention their name.

Everything here is computed when the page opens; nothing new is stored.
"""
from __future__ import annotations

import re
from datetime import datetime

import promises

GENERIC = re.compile(r"(?i)(?:speaker \d+|you|others|me|unknown|guest)")
MAX_MESSAGES = 30


def key(name: str) -> str:
    return " ".join(re.findall(r"\w+", (name or "").casefold()))


def _first(name: str) -> str:
    words = re.findall(r"\w+", name or "")
    return words[0].casefold() if words else ""


def clean_name(name) -> str:
    if not isinstance(name, str):
        raise ValueError("Choose a person.")
    name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", "", name)).strip()[:80]
    if len(key(name)) < 2:
        raise ValueError("Choose a person.")
    return name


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


def _same(name: str, other: str) -> bool:
    a, b = key(name), key(other)
    return bool(a and b) and (a == b or (len(a.split()) == 1 or len(b.split()) == 1) and a.split()[0] == b.split()[0])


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


def _mentions(text: str, name: str) -> bool:
    first = _first(name)
    return bool(first) and len(first) >= 3 and re.search(rf"(?i)\b{re.escape(first)}\b", text or "") is not None


def profile(name: str, meeting_list: list[dict], promise_items: list[dict], messages=None,
            now: datetime | None = None) -> dict:
    """One person's page. messages(name) -> [{id, ts, app, title, snippet}] reads screen history (may be None)."""
    name = clean_name(name)
    theirs_meetings = []
    owed_to_you = []
    email = ""
    for m in meeting_list:
        present = next((p for p in in_meeting(m) if _same(p["name"], name)), None)
        if not present:
            continue
        email = email or present["email"]
        n = m.get("notes") or {}
        theirs_meetings.append({"id": m["id"], "title": m.get("title") or n.get("title") or "Untitled meeting",
                                "started": m["started"], "duration": m.get("duration", 0), "summary": n.get("summary", ""),
                                "status": m.get("status")})
        for a in n.get("action_items") or []:
            if _same(str(a.get("owner") or ""), name):
                owed_to_you.append({"task": str(a.get("task") or "")[:200], "due": str(a.get("due") or "")[:40],
                                    "meeting": m["id"], "meeting_title": theirs_meetings[-1]["title"],
                                    "started": m["started"]})
    ids = {m["id"] for m in theirs_meetings}
    yours = []
    for item in promise_items:
        src = item.get("source") or {}
        if item.get("status") == "dismissed":
            continue
        if src.get("meeting") in ids or _mentions(item.get("task", "") + " " + item.get("quote", ""), name):
            yours.append(promises.public(item, now))
    yours.sort(key=lambda p: (p["status"] == "done", p.get("due") or "9999", -(p.get("found") or 0)))
    theirs_meetings.sort(key=lambda m: -m["started"])
    owed_to_you.sort(key=lambda a: -a["started"])
    found = messages(name) if messages else None
    return {"name": name, "email": email, "meetings": theirs_meetings, "promises": yours, "their_promises": owed_to_you,
            "messages": found, "messages_available": found is not None,
            "last": theirs_meetings[0]["started"] if theirs_meetings else None}


def fts_phrase(name: str) -> str:
    words = re.findall(r"\w+", name)
    return '"' + " ".join(words) + '"' if words else ""


def messages_from_history(c, name: str, since: float | None, historydb) -> list[dict]:
    """Mail and chat snapshots that mention the person, newest first (one per window title)."""
    phrase = fts_phrase(name)
    if not phrase:
        return []
    hits = historydb.rows(c, "matches", phrase, since)
    if not hits:
        return []
    snippets = {fid: snip for fid, snip in hits}
    meta = historydb.by_ids(c, "filter_meta", snippets)
    comm = [fid for fid, row in meta.items() if promises.is_comm({"app": row["app"], "site": row["site"]})]
    titles = historydb.by_ids(c, "search_meta", comm)
    out, seen = [], set()
    for fid in sorted(comm, key=lambda f: -meta[f]["ts"]):
        row = titles.get(fid) or {}
        title = (row.get("title") or "").strip()
        where = promises.app_label({"app": meta[fid]["app"], "site": meta[fid]["site"]})
        dedupe = (where, title)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        out.append({"id": fid, "ts": meta[fid]["ts"], "app": where, "title": title[:140],
                    "snippet": re.sub(r"\s+", " ", snippets[fid] or "")[:260]})
        if len(out) >= MAX_MESSAGES:
            break
    return out
