"""People pages: everything about one person in one place, from what Capy already keeps.

Who counts as a person: the attendees of your meetings (from the calendar event a recording matched) and the
voices in a transcript that you or Capy named ("Speaker 2" -> "Dana"). There is no contact list to import and nothing
is looked up online.

What a person's page shows
  * Meetings they were in, newest first.
  * The action items their meetings gave them.
  * Messages: mail and chat windows in your screen history that mention their name.

Everything here is computed when the page opens; nothing new is stored.
"""
from __future__ import annotations

import re

GENERIC = re.compile(r"(?i)(?:speaker \d+|you|others|me|unknown|guest)")
MAX_MESSAGES = 30
COMM_APPS = ("slack", "teams", "ms-teams", "msteams", "outlook", "olk", "mail", "messages", "discord", "telegram",
             "whatsapp", "signal", "thunderbird", "spark", "superhuman", "airmail", "mimestream", "webex", "skype",
             "messenger", "beeper", "element", "zulip", "mattermost", "chat", "hey")
COMM_SITES = ("mail.google.com", "outlook.live.com", "outlook.office.com", "outlook.office365.com", "app.slack.com",
              "teams.microsoft.com", "teams.live.com", "chat.google.com", "web.whatsapp.com", "discord.com",
              "messages.google.com", "web.telegram.org", "mail.yahoo.com", "app.fastmail.com", "mail.proton.me",
              "app.hey.com", "linkedin.com", "messenger.com")


def key(name: str) -> str:
    return " ".join(re.findall(r"\w+", (name or "").casefold()))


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


def profile(name: str, meeting_list: list[dict], messages=None) -> dict:
    """One person's page. messages(name) -> [{id, ts, app, title, snippet}] reads screen history (may be None)."""
    name = clean_name(name)
    theirs_meetings = []
    actions = []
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
                actions.append({"task": str(a.get("task") or "")[:200], "due": str(a.get("due") or "")[:40],
                                "meeting": m["id"], "meeting_title": theirs_meetings[-1]["title"],
                                "started": m["started"]})
    theirs_meetings.sort(key=lambda m: -m["started"])
    actions.sort(key=lambda a: -a["started"])
    found = messages(name) if messages else None
    return {"name": name, "email": email, "meetings": theirs_meetings, "actions": actions,
            "messages": found, "messages_available": found is not None,
            "last": theirs_meetings[0]["started"] if theirs_meetings else None}


def is_comm(fg: dict) -> bool:
    """Is this window a mail or chat app (or a mail or chat site in a browser)?"""
    site = str(fg.get("site") or "").lower()
    if site and any(site == s or site.endswith("." + s) or site.startswith(s + "/") for s in COMM_SITES):
        return True
    app = re.sub(r"(?i)\.(exe|app)$", "", str(fg.get("app") or "")).lower()
    words = set(re.findall(r"[a-z-]+", app))
    return bool(words & set(COMM_APPS)) or app in COMM_APPS


def app_label(fg: dict) -> str:
    site = str(fg.get("site") or "")
    if site and is_comm({"site": site}):
        return {"mail.google.com": "Gmail", "app.slack.com": "Slack", "teams.microsoft.com": "Teams",
                "teams.live.com": "Teams", "web.whatsapp.com": "WhatsApp", "chat.google.com": "Google Chat"}.get(
            site.split("/")[0].lower(), site.split("/")[0])
    try:
        import briefing
        return briefing.app_name(str(fg.get("app") or ""))
    except Exception:
        return str(fg.get("app") or "")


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
    comm = [fid for fid, row in meta.items() if is_comm({"app": row["app"], "site": row["site"]})]
    titles = historydb.by_ids(c, "search_meta", comm)
    out, seen = [], set()
    for fid in sorted(comm, key=lambda f: -meta[f]["ts"]):
        row = titles.get(fid) or {}
        title = (row.get("title") or "").strip()
        where = app_label({"app": meta[fid]["app"], "site": meta[fid]["site"]})
        dedupe = (where, title)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        out.append({"id": fid, "ts": meta[fid]["ts"], "app": where, "title": title[:140],
                    "snippet": re.sub(r"\s+", " ", snippets[fid] or "")[:260]})
        if len(out) >= MAX_MESSAGES:
            break
    return out
