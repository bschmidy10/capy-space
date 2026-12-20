"""Promises: things you said you'd do ("I'll send the deck Friday"), picked up from meetings and from your screen.

Where they come from
  * Meetings: when the notes are written, action items whose owner is you, plus "I'll…" lines from your own
    microphone track on a call (never from what other people said).
  * Screen: the text Capy already reads from each snapshot of a mail or chat app (Mail, Outlook, Slack, Teams,
    Messages, Gmail and the like). Only first-person commitments with a real action ("I'll send…", "I can review it
    by Tuesday") count; Capy can't always tell who wrote a line on screen, so these are offered, never added alone.

What happens to them
  * They're listed in the morning briefing and when you ask "what did I promise?", each with Add to Reminders (Mac)
    or Add to To Do (Windows), Done and Not mine. Nothing reaches another app until you press Add.
  * Windows: Add makes an Outlook task (classic Outlook syncs it to Microsoft To Do). Without classic Outlook, the task
    is copied and Microsoft To Do opens so you can paste it.

Detection is plain pattern matching with no model call, so it is cheap enough to run on every snapshot. The list is
one file, encrypted like screen history, and nothing here goes online.
"""
from __future__ import annotations

import base64
import calendar
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta

from osenv import profile_root

log = logging.getLogger("promises")
PATH = profile_root() / "data" / "promises.dat"
_lock = threading.RLock()
_cache: dict = {}
MAX_ITEMS = 300
KEEP_CLOSED_DAYS = 60        # done / not-mine entries are kept this long so the same promise isn't offered again
SCREEN_PER_HOUR = 6          # at most this many new promises from the screen in an hour
NOTIFY_EVERY = 20 * 60       # at most one "Capy noticed a promise" notification in this many seconds
_screen_found: list[float] = []
_last_notice = [0.0]

# --------------------------------------------------------------------------- dates


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
_WD = r"(?P<wd>mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"
_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|" \
       r"nov(?:ember)?|dec(?:ember)?)"
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "a couple of": 2, "a couple": 2,
        "couple of": 2, "a few": 3, "few": 3}
_PREP = r"(?:(?:by|before|on|until|till|for|around|no later than|sometime|at the latest)\s+)?"
_DAYPART = r"(?:\s+(?:morning|afternoon|evening|night|am|pm|eod|end of day))?"

# Each entry: (pattern, kind). Tried in order; the first that matches in the clause wins.
_DUE = [
    (r"end of (?:the )?day|\beod\b|\bcob\b|close of business|end of today", "eod"),
    (r"day after tomorrow", "plus2"),
    (r"first thing tomorrow|tomorrow" + _DAYPART + r"|\btmrw\b|\btmr\b", "tomorrow"),
    (r"later today|first thing today|today|tonight|this (?:morning|afternoon|evening)|\basap\b|right away|"
     r"in a bit|shortly|in an hour|in a few hours|within the hour", "today"),
    (r"end of next week", "eonw"),
    (r"(?:the )?end of (?:the |this )?week\b|\beow\b|this week\b|by the weekend|before the weekend", "eow"),
    (r"(?:this|the|over the) weekend", "weekend"),
    (r"(?:early )?next week\b", "nextweek"),
    (r"(?:the )?end of (?:the |this )?month|\beom\b|this month", "eom"),
    (r"next month", "nextmonth"),
    (r"in (?P<n>\d{1,2}|a couple(?: of)?|couple of|a few|few|an?|one|two|three|four|five) (?P<unit>day|week)s?", "in"),
    (r"(?:(?:next|this|on|coming)\s+)?" + _WD + r"\b" + _DAYPART, "weekday"),
    (r"(?P<mon>" + _MON + r")\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b", "monthday"),
    (r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon>" + _MON + r")\b", "monthday"),
    (r"(?<![\d/])(?P<m>1[0-2]|0?[1-9])/(?P<d>3[01]|[12]\d|0?[1-9])(?![\d/])", "slash"),
    (r"the (?P<d>\d{1,2})(?:st|nd|rd|th)\b", "dom"),
]
_DUE_RE = [(re.compile(r"\b" + _PREP + "(?:" + p + ")", re.I), k) for p, k in _DUE]
_TIME_RE = re.compile(r"\b(?:(?:by|at|around|before|until|after)\s+)?(?:(?P<h>1[0-2]|0?[1-9])(?::(?P<mi>[0-5]\d))?\s*"
                      r"(?P<ap>a\.?m\.?|p\.?m\.?)|(?P<noon>noon|midday|lunch(?:time)?))(?![\w])", re.I)


def _month(name: str) -> int:
    name = name.lower()[:3]
    return [m[:3] for m in MONTHS].index(name) + 1


def _next_weekday(now: date, target: int) -> date:
    return now + timedelta(days=(target - now.weekday()) % 7 or 7)  # always a day after today, as Click to Do does


def _friday(now: date) -> date:
    return now + timedelta(days=(4 - now.weekday()) % 7) if now.weekday() <= 4 else _next_weekday(now, 4)


def _future(d: date, now: date) -> date:
    return d if d >= now else d.replace(year=d.year + 1)


def _when(kind: str, m: re.Match, now: datetime) -> tuple[date, int | None]:
    """(due date, minutes after midnight or None) for one matched phrase."""
    today = now.date()
    if kind == "eod":
        return today, 17 * 60
    if kind == "today":
        return today, None
    if kind == "tomorrow":
        return today + timedelta(days=1), None
    if kind == "plus2":
        return today + timedelta(days=2), None
    if kind == "eow":
        return _friday(today), None
    if kind == "eonw":
        return _friday(today) + timedelta(days=7), None
    if kind == "weekend":
        return today if today.weekday() == 5 else _next_weekday(today, 5), None
    if kind == "nextweek":
        return _next_weekday(today, 0), None
    if kind == "eom":
        return today.replace(day=calendar.monthrange(today.year, today.month)[1]), None
    if kind == "nextmonth":
        return (today.replace(day=1) + timedelta(days=32)).replace(day=1), None
    if kind == "in":
        raw = m.group("n").lower()
        n = int(raw) if raw.isdigit() else _NUM.get(raw, 1)
        return today + timedelta(days=n * (7 if m.group("unit").lower() == "week" else 1)), None
    if kind == "weekday":
        target = [w[:3] for w in WEEKDAYS].index(m.group("wd").lower()[:3])
        return _next_weekday(today, target), None
    if kind == "monthday":
        return _future(date(today.year, _month(m.group("mon")), int(m.group("d"))), today), None
    if kind == "slash":
        return _future(date(today.year, int(m.group("m")), int(m.group("d"))), today), None
    if kind == "dom":
        d = int(m.group("d"))
        if not 1 <= d <= 31:
            raise ValueError
        year, month = today.year, today.month
        for _ in range(3):  # this month if the day is still ahead, else the next month that has it
            if d <= calendar.monthrange(year, month)[1] and date(year, month, d) >= today:
                return date(year, month, d), None
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        raise ValueError
    raise ValueError(kind)


def parse_due(text: str, now: datetime | None = None) -> tuple[str, list[tuple[int, int]]]:
    """The due date in `text` as "YYYY-MM-DD" or "YYYY-MM-DDTHH:MM" ("" if none), and the spans that said it."""
    now = now or datetime.now()
    spans: list[tuple[int, int]] = []
    day, minutes = None, None
    for rx, kind in _DUE_RE:
        m = rx.search(text)
        if not m:
            continue
        try:
            day, minutes = _when(kind, m, now)
        except (ValueError, IndexError):
            continue
        spans.append(m.span())
        break
    t = _TIME_RE.search(text)
    if t and not any(a <= t.start() < b for a, b in spans):
        if t.group("noon"):
            minutes = 12 * 60
        else:
            h = int(t.group("h")) % 12 + (12 if t.group("ap").lower().startswith("p") else 0)
            minutes = h * 60 + int(t.group("mi") or 0)
        spans.append(t.span())
        if day is None:
            day = now.date() if minutes > now.hour * 60 + now.minute else now.date() + timedelta(days=1)
    if day is None:
        return "", []
    if minutes is None:
        return day.isoformat(), spans
    return f"{day.isoformat()}T{minutes // 60:02d}:{minutes % 60:02d}", spans


def due_label(due: str, now: datetime | None = None) -> str:
    """"today", "tomorrow", "Fri", "Fri Dec 26", "2:30 PM today", "overdue since Tue" for a due string."""
    if not due:
        return ""
    now = now or datetime.now()
    try:
        when = datetime.fromisoformat(due)
    except ValueError:
        return ""
    d = when.date()
    delta = (d - now.date()).days
    day = ("today" if delta == 0 else "tomorrow" if delta == 1 else f"{when:%a}" if 1 < delta < 7
           else f"{when:%a %b} {d.day}")
    if delta < 0:
        return f"overdue since {when:%a}" if delta > -7 else f"overdue since {when:%b} {d.day}"
    if "T" in due:
        return f"{when:%I:%M %p}".lstrip("0") + " " + day
    return day


# --------------------------------------------------------------------------- finding promises in text

_I = r"(?<![\w'’])[Ii]"
_COMMIT = (r"(?P<lead>" + _I + r"(?:['’]ll| will| shall|['’]m going to| am going to|['’]m gonna| am gonna|"
           r" promise(?: to| (?:I|i)['’]ll| (?:I|i) will)?| can(?!['’]?t|not)|['’]ll make sure to)"
           r"|\b[Ll]et me)\s+")
_FILLER = re.compile(r"^(?:(?:also|just|definitely|quickly|then|still|probably|personally|happily|gladly|"
                     r"go ahead and|try (?:and|to)|make sure (?:to|I|i)|be sure to|get around to|"
                     r"first|really|totally|certainly|absolutely|of course)\s+)+", re.I)
_COMMIT_RE = re.compile(_COMMIT)
VERBS = {
    "send", "share", "email", "e-mail", "mail", "forward", "follow", "circle", "reply", "respond", "write", "draft",
    "prepare", "prep", "put", "finish", "complete", "finalize", "finalise", "review", "read", "check", "double-check",
    "look", "investigate", "dig", "fix", "file", "submit", "pay", "order", "buy", "book", "schedule", "set",
    "call", "ring", "phone", "text", "message", "ping", "dm", "reach", "contact", "loop", "introduce", "intro",
    "confirm", "ask", "find", "update", "upload", "post", "publish", "deliver", "ship", "sign", "return", "bring",
    "drop", "pick", "grab", "print", "scan", "test", "deploy", "merge", "create", "make", "build", "organize",
    "organise", "plan", "add", "move", "cancel", "renew", "invite", "remind", "talk", "sync", "touch", "get",
    "let", "take", "handle", "sort", "cover", "run", "present", "demo", "walk", "clean", "wrap", "summarize",
    "summarise", "tell", "write up", "type", "edit", "proofread", "approve", "close", "open", "start", "resend",
    "reschedule", "arrange", "compile", "collect", "gather", "research", "dm", "slack", "nudge", "chase",
}
_NEEDS = {  # verbs that only count with one of these after them ("get back to you", not "get going")
    "get": re.compile(r"^get\s+(?:back|you|it|that|this|the|a|an|them|those|these|him|her|everyone|my|our|your|"
                      r"some|something|on|in touch|started on)\b", re.I),
    "let": re.compile(r"^let\s+(?:you|them|him|her|everyone|the team|\w+)\s+know\b", re.I),
    "take": re.compile(r"^take\s+(?:care of|a look|a stab|a pass|a crack|ownership|the lead|notes)\b", re.I),
    "look": re.compile(r"^look\s+(?:into|at|over|through|for)\b", re.I),
    "make": re.compile(r"^make\s+(?:a|an|the|sure|some|those|these|that|this|it|them)\b", re.I),
    "put": re.compile(r"^put\s+(?:together|up|in|out|it|that|this|the|a|an|them)\b", re.I),
    "set": re.compile(r"^set\s+(?:up|it up|that up|this up|a|an|the|up a)\b", re.I),
    "run": re.compile(r"^run\s+(?:the|a|an|it|that|this|them|those|these|some|through|by)\b", re.I),
    "start": re.compile(r"^start\s+(?:on|the|a|an|it|that|this|working)\b", re.I),
    "open": re.compile(r"^open\s+(?:a|an|the|it|that|this|up)\b", re.I),
    "close": re.compile(r"^close\s+(?:out|the|it|that|this|off)\b", re.I),
    "talk": re.compile(r"^talk\s+(?:to|with)\b", re.I),
    "walk": re.compile(r"^walk\s+(?:you|them|him|her|everyone|the team|\w+)\s+through\b", re.I),
    "read": re.compile(r"^read\s+(?:the|it|that|this|through|over|up|your|their|his|her)\b", re.I),
    "check": re.compile(r"^check\s+(?:on|in|with|the|it|that|this|if|whether|back|out)\b", re.I),
}
_STOP = re.compile(r"\s+(?:but|because|since|unless|if|when|once|so that|so we|so you|and then (?:we|you|they)|"
                   r"and (?:we|you|they|he|she)\b|though|although|while|which|cause)\b.*$|\s+[-–—]\s.*$", re.I)
_DANGLING = re.compile(r"(?:[\s,]+(?:by|before|on|until|till|for|at|around|no later than|sometime|in|the|and|or|"
                       r"too|as well|okay|ok|then|asap|latest|at the latest|today|for sure))+\s*$", re.I)
_PRONOUNS = [(re.compile(r"\byou all\b|\byou guys\b|\by['’]all\b|\byall\b", re.I), "everyone"),
             (re.compile(r"\byours\b", re.I), "theirs"), (re.compile(r"\byourself\b", re.I), "themselves"),
             (re.compile(r"\byour\b", re.I), "their"), (re.compile(r"\byou\b", re.I), "them"),
             (re.compile(r"\bu\b"), "them")]
MAX_TASK_WORDS = 14


def _clean_task(clause: str) -> str:
    task = _STOP.sub("", clause)
    task = re.sub(r"[\s,;:]+$", "", task)
    for rx, word in _PRONOUNS:
        task = rx.sub(word, task)
    task = re.sub(r"\b(send|email|e-mail|forward|text|get|share|ping|dm|message)\s+them\s+(?=(?:the|a|an|my|our|this|"
                  r"that|those|these|some)\b)", r"\1 ", task, flags=re.I)  # "send them the deck" -> "send the deck"
    task = re.sub(r"\s{2,}", " ", task).strip(" ,;:-–—\"“”'")
    words = task.split()
    if len(words) > MAX_TASK_WORDS:
        task = " ".join(words[:MAX_TASK_WORDS]) + "…"
    return task[:1].upper() + task[1:]


def _sentences(text: str):
    """Lines of `text`, a line joined with the next when it plainly runs on (no end punctuation, next starts lower-case)."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    i = 0
    while i < len(lines):
        line = lines[i]
        while (i + 1 < len(lines) and line and lines[i + 1] and line[-1] not in ".!?:;" and lines[i + 1][0].islower()
               and len(line) < 400):
            i += 1
            line += " " + lines[i]
        i += 1
        for part in re.split(r"(?<=[.!?])\s+|\s*;\s*", line):
            if part:
                yield part


def find(text: str, now: datetime | None = None) -> list[dict]:
    """First-person commitments in `text`: [{"task", "due", "quote"}], in order, without repeats."""
    now = now or datetime.now()
    out, seen = [], set()
    for sentence in _sentences(text[:20000]):
        if len(sentence) > 600 or sentence.rstrip().endswith("?"):
            continue
        for m in _COMMIT_RE.finditer(sentence):
            lead = m.group("lead").lower()
            rest = _FILLER.sub("", sentence[m.end():])
            word = re.match(r"[A-Za-z][A-Za-z-]*", rest)
            if not word:
                continue
            verb = word.group(0).lower()
            if verb not in VERBS or (verb in _NEEDS and not _NEEDS[verb].match(rest)):
                continue
            clause = re.split(r"[.!?;]\s|[.!?;]$|\s(?:[Ii]['’]ll|[Ii] will|and then [Ii])\s", rest + " ")[0].strip()
            due, spans = parse_due(clause, now)
            if lead.startswith("let me") or re.search(r"\bcan$", lead):
                if not due:  # "let me check", "I can look" are offers; with a date they're promises
                    continue
            for a, b in sorted(spans, reverse=True):
                clause = clause[:a] + " " + clause[b:]
            clause = _DANGLING.sub("", re.sub(r"\s{2,}", " ", clause).strip())
            task = _clean_task(clause)
            if len(task.split()) < 2 or len(task) < 6:
                continue
            k = key(task)
            if k in seen:
                continue
            seen.add(k)
            out.append({"task": task, "due": due, "quote": sentence.strip()[:240]})
    return out


_KEY_STOP = {"the", "a", "an", "to", "it", "them", "their", "that", "this", "over", "up", "out", "back", "on", "for",
             "of", "and", "my", "our", "some", "with", "you", "your", "me", "i"}


def key(task: str) -> str:
    words = re.findall(r"[a-z0-9]+", (task or "").lower())
    return " ".join(sorted({w for w in words if w not in _KEY_STOP})) or " ".join(words)


def _same(a: str, b: str) -> bool:
    x, y = set(a.split()), set(b.split())
    if not x or not y:
        return a == b
    return len(x & y) / len(x | y) >= 0.7


# --------------------------------------------------------------------------- the list (encrypted on disk)


def _crypto(data: bytes, protect: bool) -> bytes:
    import capyplatform
    crypto = capyplatform.current().crypto
    return crypto.protect(data, capyplatform.HISTORY) if protect else crypto.unprotect(data, capyplatform.HISTORY)


def load() -> dict:
    with _lock:
        if _cache.get("v") is not None:
            return _cache["v"]
        v: dict = {"items": []}
        try:
            v = json.loads(_crypto(base64.b64decode(PATH.read_bytes()), False))
            if not isinstance(v, dict) or not isinstance(v.get("items"), list):
                v = {"items": []}
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("promises file unreadable - starting empty (the old file is kept as .bad)")
            try:
                PATH.replace(PATH.with_suffix(".bad"))
            except OSError:
                pass
        _cache["v"] = v
        return v


def save(v: dict):
    with _lock:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_bytes(base64.b64encode(_crypto(json.dumps(v).encode("utf-8"), True)))
        os.replace(tmp, PATH)
        _cache["v"] = v


def clear():
    """Forget every promise (used when you delete your history)."""
    with _lock:
        _cache["v"] = {"items": []}
        for p in (PATH, PATH.with_suffix(".tmp")):
            try:
                p.unlink()
            except FileNotFoundError:
                pass


def _prune(items: list[dict], now: float) -> list[dict]:
    keep = [i for i in items if i.get("status") in ("new", "added", "waiting") or now - i.get("closed", i.get("found", now)) <
            KEEP_CLOSED_DAYS * 86400]
    return keep[-MAX_ITEMS:]


def _secret(text: str) -> bool:
    try:
        import redact
        return bool(redact.PRIVATE_KEY.search(text) or redact.find(text))
    except Exception:
        return False


def record(found: list[dict], source: dict, now: float | None = None) -> list[dict]:
    """Add newly found promises, skipping ones already on the list (open or closed). Returns the new entries."""
    now = now or time.time()
    new = []
    with _lock:
        v = load()
        items = v["items"]
        for f in found:
            task = str(f.get("task") or "").strip()[:200]
            if not task or _secret(task) or _secret(str(f.get("quote") or "")):
                continue
            k = key(task)
            if any(_same(k, i.get("key", "")) for i in items):
                continue
            item = {"id": secrets.token_hex(6), "task": task, "due": str(f.get("due") or ""),
                    "quote": str(f.get("quote") or "")[:240], "source": source, "found": now, "status": "new", "key": k}
            items.append(item)
            new.append(item)
        if new:
            v["items"] = _prune(items, now)
            save(v)
    return new


def get(pid: str) -> dict | None:
    return next((i for i in load()["items"] if i["id"] == pid), None)


def set_status(pid: str, status: str, **extra) -> dict | None:
    if status not in ("new", "added", "done", "dismissed"):
        raise ValueError(status)
    with _lock:
        v = load()
        for i in v["items"]:
            if i["id"] == pid:
                i["status"] = status
                i.update(extra)
                if status in ("done", "dismissed"):
                    i["closed"] = time.time()
                save(v)
                return i
    return None


def public(item: dict, now: datetime | None = None) -> dict:
    src = item.get("source") or {}
    return {"id": item["id"], "task": item["task"], "due": item.get("due", ""), "due_label": due_label(item.get("due", ""), now),
            "overdue": bool(item.get("due")) and due_label(item["due"], now).startswith("overdue"),
            "quote": item.get("quote", ""), "status": item.get("status", "new"), "added_to": item.get("added_to", ""),
            "source": {"kind": src.get("kind", ""), "label": src.get("label", ""), "meeting": src.get("meeting", "")},
            "found": item.get("found")}


def _sort_key(item: dict):
    return (0 if item.get("due") else 1, item.get("due") or "", -(item.get("found") or 0))


def waiting():
    rows = [i for i in load()["items"] if i.get("status") == "waiting"]
    return [public(i) for i in sorted(rows, key=_sort_key)]


def follow_up(body, check=lambda: None):
    task = str(body.get("task") or "").strip()
    owner = str(body.get("owner") or "").strip()
    due = str(body.get("due") or "").strip()
    if due:
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", due):
            raise ValueError("Choose a valid date.")
        date.fromisoformat(due)
    with _lock:
        v = load()
        pid = body.get("id")
        if pid:
            item = next((i for i in v["items"] if i["id"] == pid and i["status"] == "waiting"), None)
            if not item:
                raise ValueError("This follow-up is no longer open.")
            updated = dict(item)
            if body.get("done") is True:
                updated.update(status="done", closed=time.time())
            elif due:
                updated.update(due=due)
            else:
                raise ValueError("Choose the next follow-up date.")
            rows = [updated if i is item else i for i in v["items"]]
        else:
            if not 1 <= len(owner) <= 80 or not 1 <= len(task) <= 200 or _secret(task) or _secret(owner):
                raise ValueError("Enter a name and a short task without secrets.")
            if len(v["items"]) >= MAX_ITEMS and all(i["status"] in ("new", "waiting", "added") for i in v["items"]):
                raise ValueError("Finish an existing task first.")
            updated = {"id": secrets.token_hex(6), "task": task, "due": due, "status": "waiting",
                       "source": {"kind": "waiting", "label": owner}, "found": time.time(), "key": ""}
            rows = list(v["items"]) + [updated]
            if len(rows) > MAX_ITEMS:
                rows.remove(next(i for i in rows if i["status"] not in ("new", "added", "waiting")))
        check()
        save({**v, "items": rows})
        return public(updated)


def open_items(limit: int = 50, now: datetime | None = None) -> list[dict]:
    """Promises still to keep, soonest due first: new ones (not yet added anywhere) and ones in Reminders / To Do."""
    items = [i for i in load()["items"] if i.get("status") in ("new", "added")]
    return [public(i, now) for i in sorted(items, key=_sort_key)[:limit]]


def for_briefing(now: datetime | None = None, limit: int = 6) -> list[dict]:
    """The briefing's list: anything overdue or due within a week, then undated new ones from the last two weeks."""
    now = now or datetime.now()
    horizon = (now + timedelta(days=7)).date().isoformat()
    recent = now.timestamp() - 14 * 86400
    out = []
    for i in sorted((i for i in load()["items"] if i.get("status") in ("new", "added")), key=_sort_key):
        due = i.get("due") or ""
        if (due and due[:10] <= horizon) or (not due and i.get("status") == "new" and (i.get("found") or 0) >= recent):
            out.append(public(i, now))
    return out[:limit]


# --------------------------------------------------------------------------- sources: meetings and the screen


def from_meeting(m: dict, cfg: dict, me: tuple[str, ...] = ()) -> list[dict]:
    """Promises from a meeting whose notes were just written: your action items and your own "I'll…" lines."""
    if not cfg.get("promises", True) or not cfg.get("promises_meetings", True):
        return []
    started = datetime.fromtimestamp(float(m.get("started") or time.time()))
    names = {"you", "me", "myself", "i"} | {n.strip().lower() for n in me if n and n.strip()}
    you_label = ((m.get("speakers") or {}).get("You") or {}).get("name")
    if you_label:
        names.add(you_label.lower())
    found = []
    for a in (m.get("notes") or {}).get("action_items") or []:
        owner = str(a.get("owner") or "").strip().lower()
        if not owner or not (owner in names or any(owner.split()[0] == n.split()[0] for n in names if n)):
            continue
        task = _clean_task(str(a.get("task") or ""))
        if len(task) < 4:
            continue
        due_text = str(a.get("due") or "")
        due, _ = parse_due(due_text, started) if due_text else ("", [])
        if not due:
            due, spans = parse_due(task, started)
            for s, e in sorted(spans, reverse=True):
                task = _clean_task(_DANGLING.sub("", (task[:s] + " " + task[e:]).strip()))
        found.append({"task": task, "due": due, "quote": f"Action item: {a.get('task')}"[:240]})
    if m.get("sources", "both") == "both":  # only then is the microphone track you alone
        for seg in m.get("segments") or []:
            src = seg.get("src") or {"You": "mic", "Others": "system"}.get(seg.get("who"))
            if src != "mic":
                continue
            when = started + timedelta(seconds=float(seg.get("t") or 0))
            for f in find(str(seg.get("text") or ""), when):
                if not any(_same(key(f["task"]), key(x["task"])) for x in found):
                    found.append(f)
    label = m.get("title") or "a meeting"
    new = record(found, {"kind": "meeting", "label": label[:80], "meeting": m.get("id", "")})
    if new:
        announce(new, cfg)
    return new


COMM_APPS = ("slack", "teams", "ms-teams", "msteams", "outlook", "olk", "mail", "messages", "discord", "telegram",
             "whatsapp", "signal", "thunderbird", "spark", "superhuman", "airmail", "mimestream", "webex", "skype",
             "messenger", "beeper", "element", "zulip", "mattermost", "chat", "hey")
COMM_SITES = ("mail.google.com", "outlook.live.com", "outlook.office.com", "outlook.office365.com", "app.slack.com",
              "teams.microsoft.com", "teams.live.com", "chat.google.com", "web.whatsapp.com", "discord.com",
              "messages.google.com", "web.telegram.org", "mail.yahoo.com", "app.fastmail.com", "mail.proton.me",
              "app.hey.com", "linkedin.com", "messenger.com")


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


def from_screen(cfg: dict, text: str, fg: dict, now: float | None = None) -> list[dict]:
    """Promises in a snapshot's text, for mail and chat windows only. Cheap: no model call."""
    if not cfg.get("promises", True) or not cfg.get("promises_screen", True) or not text or not is_comm(fg):
        return []
    now = now or time.time()
    _screen_found[:] = [t for t in _screen_found if now - t < 3600]
    if len(_screen_found) >= SCREEN_PER_HOUR:
        return []
    found = find(text, datetime.fromtimestamp(now))[:SCREEN_PER_HOUR - len(_screen_found)]
    if not found:
        return []
    new = record(found, {"kind": "screen", "label": app_label(fg)[:60]}, now)
    _screen_found.extend([now] * len(new))
    if new:
        announce(new, cfg)
    return new


def announce(new: list[dict], cfg: dict):
    """One gentle notification for newly found promises (at most every 20 minutes)."""
    if not new or not cfg.get("promises_notify", True) or not cfg.get("nudges", True) or cfg.get("dnd"):
        return
    now = time.time()
    if now - _last_notice[0] < NOTIFY_EVERY:
        return
    try:
        if sys.platform == "darwin":
            import activity
            if activity.allowed(cfg):  # Do not disturb and quiet hours, like the other Mac notifications
                _last_notice[0] = now
                activity.announce("promise-found")  # a fixed event name: the task itself never leaves the server
        else:
            _last_notice[0] = now
            import briefing
            first = new[0]
            due = due_label(first.get("due", ""))
            more = f" (and {len(new) - 1} more)" if len(new) > 1 else ""
            briefing.nudge("Capy noticed a promise", f"“{first['task']}”{' - ' + due if due else ''}{more}. Ask Capy "
                           f"“what did I promise?” to add it to {target_name() or 'your tasks'}.", "promise")
    except Exception as e:
        log.info("promise notice: %s", e)


# --------------------------------------------------------------------------- Reminders (Mac) and To Do (Windows)


def target_name() -> str:
    return "Reminders" if sys.platform == "darwin" else "To Do" if sys.platform == "win32" else ""


_REMINDERS_SCRIPT = """on run argv
	set taskName to item 1 of argv
	set taskNotes to item 2 of argv
	set dueKind to item 3 of argv
	set dueDate to missing value
	if dueKind is not "none" then
		set dueDate to current date
		set day of dueDate to 1
		set year of dueDate to (item 4 of argv) as integer
		set month of dueDate to (item 5 of argv) as integer
		set day of dueDate to (item 6 of argv) as integer
		set time of dueDate to ((item 7 of argv) as integer) * 60
	end if
	tell application "Reminders"
		set newReminder to make new reminder with properties {name:taskName, body:taskNotes}
		if dueKind is "day" then
			set allday due date of newReminder to dueDate
		else if dueKind is "time" then
			set due date of newReminder to dueDate
			set remind me date of newReminder to dueDate
		end if
		return id of newReminder
	end tell
end run
"""


def _notes(item: dict) -> str:
    src = item.get("source") or {}
    where = {"meeting": f"From the meeting “{src.get('label')}”", "screen": f"Seen in {src.get('label')}"}.get(
        str(src.get("kind") or ""), "Found by Capy Space")
    quote = item.get("quote") or ""
    return f"{where}: {quote}" if quote else where


def _due_parts(due: str) -> tuple[str, list[str]]:
    if not due:
        return "none", ["0", "0", "0", "0"]
    when = datetime.fromisoformat(due)
    minutes = when.hour * 60 + when.minute if "T" in due else 9 * 60
    return ("time" if "T" in due else "day"), [str(when.year), str(when.month), str(when.day), str(minutes)]


def _to_reminders(item: dict) -> dict:
    kind, parts = _due_parts(item.get("due", ""))
    try:
        done = subprocess.run(["/usr/bin/osascript", "-", item["task"][:200], _notes(item)[:1000], kind, *parts],
                              input=_REMINDERS_SCRIPT, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Reminders didn't answer. Open Reminders and try again.") from None
    if done.returncode:
        err = done.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            raise RuntimeError("Allow Capy Space to control Reminders in System Settings → Privacy & Security → Automation.")
        raise RuntimeError("Couldn't add the reminder." + (f" ({err[:160]})" if err else ""))
    return {"to": "Reminders", "ref": done.stdout.strip(), "message": f"Added “{item['task']}” to Reminders."}


TODO_APP = "shell:AppsFolder\\Microsoft.Todos_8wekyb3d8bbwe!App"


def _outlook_task(item: dict) -> bool:
    """An Outlook task (classic Outlook syncs tasks to Microsoft To Do). False when classic Outlook isn't there."""
    try:
        import comtypes
        import comtypes.client
    except ImportError:
        return False
    comtypes.CoInitialize()
    try:
        try:
            outlook = comtypes.client.GetActiveObject("Outlook.Application", dynamic=True)
        except OSError:
            try:
                outlook = comtypes.client.CreateObject("Outlook.Application", dynamic=True)
            except OSError:
                return False  # the new Outlook and Outlook on the web have no local automation
        task = outlook.CreateItem(3)  # olTaskItem
        task.Subject = item["task"][:200]
        task.Body = _notes(item)[:1000]
        if item.get("due"):
            when = datetime.fromisoformat(item["due"])
            task.DueDate = when.replace(hour=0, minute=0) if "T" not in item["due"] else when
            if "T" in item["due"]:
                task.ReminderSet = True
                task.ReminderTime = when
        task.Save()
        return True
    finally:
        comtypes.CoUninitialize()


def _to_todo(item: dict) -> dict:
    if _outlook_task(item):
        return {"to": "To Do", "message": f"Added “{item['task']}” to your Outlook tasks. It shows up in Microsoft To Do "
                                          "once Outlook syncs."}
    due = due_label(item.get("due", ""))
    line = item["task"] + (f" ({due})" if due else "")
    import clipboard
    copied = clipboard.restore_entry("text", line, None)
    try:
        getattr(os, "startfile")(TODO_APP)  # Windows only; a fixed Store app id, nothing from the page
    except OSError:
        raise RuntimeError("Install Microsoft To Do or classic Outlook to add tasks." +
                           (" The task is copied, so you can paste it anywhere." if copied else "")) from None
    return {"to": "To Do", "copied": copied, "message": "Microsoft To Do is open. " +
            ("The task is copied: paste it into a list." if copied else f"Add “{line}” to a list.")}


def add_to_tasks(pid: str) -> dict:
    """Hand one promise to Reminders (Mac) or To Do (Windows) and mark it added. RuntimeError has a message to show."""
    item = get(pid)
    if not item:
        raise KeyError(pid)
    import shieldpolicy
    if shieldpolicy.enabled():
        raise RuntimeError("Capy Shield blocks sending this to another app.")
    platform = str(sys.platform)  # (a plain string, so type checks on one OS still read the other OS's branch)
    if platform == "darwin":
        result = _to_reminders(item)
    elif platform == "win32":
        result = _to_todo(item)
    else:
        raise RuntimeError("Adding tasks works on a Mac (Reminders) or Windows (To Do).")
    set_status(pid, "added", added_to=result["to"], added=time.time())
    return {"ok": True, **result}


# --------------------------------------------------------------------------- "what did I promise?"

ASK_RE = re.compile(r"^\s*(?:hey,?\s+)?(?:capy,?\s+)?(?:what (?:did|have) i (?:promise|commit(?:ted)? to|say i(?:'|’)?d do|"
                    r"agree(?:d)? to do)|(?:show |list )?(?:me )?my (?:promises|commitments|open promises)|"
                    r"promises|what do i owe (?:people|anyone|everyone))\b", re.I)


def is_request(q: str) -> bool:
    return bool(ASK_RE.match(q or ""))


def reply_text(items: list[dict]) -> str:
    if not items:
        return ("I haven't noticed any open promises. When you say something like “I'll send the deck Friday” in a "
                "meeting or a message, I'll list it here.")
    n = len(items)
    overdue = sum(1 for i in items if i["overdue"])
    head = f"You have {n} open promise{'s' if n > 1 else ''}" + (f", {overdue} overdue" if overdue else "") + "."
    return head + "\n" + "\n".join(f"• {i['task']}" + (f" ({i['due_label']})" if i["due_label"] else "") for i in items[:10])
