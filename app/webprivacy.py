"""What Capy Shield keeps out of a web search. Shield doesn't stop a search: it removes the private details from it.

A question about your own things (your inbox, this window) has no answer on the web, so it stays here. Contact details,
addresses, account numbers, people from your meetings and your Always hide list are taken out of the words that are
sent. When nothing useful is left, or the question holds a password or card number, nothing is sent.
"""
from collections import deque
import logging
import re
import threading
import time
from urllib.parse import unquote, urlsplit

log = logging.getLogger("web")
NAMES = None  # set by myrecall: the people from your meetings
MAX_QUESTION = 400
UNREADABLE = "Your Always hide list or meeting names couldn't be read, so I didn't search the web."
OWN = "That's about something on this computer, so I didn't search the web for it."
NOTHING_LEFT = "That question is mostly private details, so I didn't search the web. Try it without them."
TOO_LONG = "That's too long for a web search. Ask a shorter question and I'll look it up."

_DATA = (r"(?:inbox|e-?mails?|messages?|texts?|calendar|meetings?|files?|documents?|folders?|notes?|screen(?:shots?)?|clipboard|"
         r"history|photos?|transcripts?|invoices?|receipts?|statements?|contacts?|passwords?|passcodes?|pin|accounts?|"
         r"bank account|account number|phone number|(?:home )?address|social security(?: number)?|chats?|conversations?)")
# "my last invoice" and "what's in my inbox", but not "where can I print my photos".
_MINE = re.compile(r"(?:(?:what|where|when|who|which|find|show|check|open|read|in|on|for|from|through|about|the|latest|last|newest|is|are|was|were|"
                   r"what['’]s|where['’]s)\s+){0,4}(?:my|our)\s+(?:[\w'’-]+\s+){0,2}?" + _DATA + r"\b(?!\s+is\b)", re.I)
_HERE = re.compile(
    r"\b(?:this|that|these|the attached|attached|selected|the selected|current|active|the open)\s+(?:page|window|document|file|"
    r"screen|selection|image|attachment|chat|conversation|e-?mail|message|thread)\b|\bthe (?:attachment|clipboard)\b|"
    r"\b(?:screen|browsing|clipboard) history\b|\bsaved (?:chats?|notes?|files?)\b|"
    r"\b(?:did|have|had) (?:i|we)\b|\b(?:i|we) (?:saw|read|wrote|said|opened|visited|worked|sent|received|saved)\b", re.I)
_TASK = re.compile(r"^(?:(?:can|could|would) you )?(?:please )?(?:draft|write|rewrite|rephrase|edit|translate|compose|"
                   r"summari[sz]e|remember|forget|respond to|reply to|send|create|make|open(?! (?:now|today|late))|turn (?:on|off))\b", re.I)
_OFFLINE = re.compile(r"\b(?:without (?:searching|browsing|the web)|(?:do not|don't|never) (?:search|browse|go online|use the web)|"
                      r"offline only)\b", re.I)
# Statements about work ("the client is cancelling today's meeting") never start a search by themselves.
_WORK = re.compile(r"\b(?i:the|this|that|a|his|her|their|today['’]?s|tomorrow['’]?s) (?:(?:\w+ )?(?i:clients?|customers?|"
                   r"co-?workers?|colleagues?|boss)|(?:[a-z]+ )?(?:meetings?|messages?|e-?mails?|invoices?|calendar|transcripts?))\b"
                   r"|\b(?i:confidential|internal only)\b")

_STREET = re.compile(
    r"\b\d{1,6}[a-z]?\s+(?:(?!(?:in|on|the|of|at|to|for|and|near|best|top|open|people|things|days?|years?|hours?)\b)[\w’'.-]{1,24}\s+){1,4}?"
    r"(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|court|ct|circle|cir|terrace|boulevard|blvd|trail|trl|parkway|pkwy)\b\.?"
    r"(?:,?\s*(?:(?:apt|apartment|unit|suite|ste|flat)\.?\s*|#)[\w-]{1,8})?", re.I)
_SELF = re.compile(
    r"\bmy\s+(?:full |first |last |middle |maiden )?(?:name|birthday|birth ?date|date of birth|dob|employer|address|username|"
    r"account(?: number)?|member(?:ship)? (?:id|number)|policy number)\s*(?:is|'s|’s|:|=)\s*"
    r"[^,.;?!\n]{1,60}?(?=[,.;?!\n]|\s+(?:and|but|what|how|who|when|where|which|is|can)\b|$)", re.I)
_LONG_NUMBER = re.compile(r"(?<![\w-])\d(?:-?\d){8,}(?![\w-])")
_PATH = re.compile(r"(?:\b[a-z]:[\\/]users[\\/]|/(?:users|home)/|~/)\S+", re.I)
_LOCAL_HOST = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.(?:local|internal|intranet|lan|corp)\b", re.I)
_LEFTOVER = frozenset("phone number email mail address call called calling text password name named person contact account "
                      "details info information street house home live lives belongs belong owner whose".split())


def local(q, topic, requested=False):
    """Why this question stays on this computer, or None. `topic` is the question without "search the web for", and
    `requested` means the person asked for a web search."""
    s = " ".join(q.split())
    if _HERE.search(s) or _MINE.match(topic):
        return OWN
    if len(s) > MAX_QUESTION:
        return TOO_LONG
    if _OFFLINE.search(s) or (not requested and (_TASK.search(s) or _WORK.search(s) or "\n" in q.strip())):
        return OWN
    return None


_names_lock = threading.Lock()
_names = (0.0, None, ())


def _people():
    """Full names only: a first name alone is as likely a city or a country (Austin, Jordan)."""
    global _names
    if NAMES is None:
        return ()
    with _names_lock:
        made, source, names = _names
        if source is not NAMES or time.monotonic() - made > 60:
            names = tuple(n for n in NAMES() if len(n.split()) > 1)
            _names = (time.monotonic(), NAMES, names)
        return names


def _spans(text):
    import redact
    import shieldlabels
    import shieldredaction
    yield from (span[:2] for span in redact.find(text) if span[2] != "app name")
    yield from shieldredaction._patterns(text)
    yield from (span[:2] for span in shieldlabels.always_hide_spans(text))
    for name in _people():
        yield from (m.span() for m in re.finditer(shieldlabels._loose(name), text, re.I))
    for pattern in (_STREET, _LONG_NUMBER, _LOCAL_HOST, _PATH, _SELF):
        yield from (m.span() for m in pattern.finditer(text))


_LEAD = re.compile(r"\bmy\s+(?:(?:[\w'’-]+\s+){1,3}(?:is|are)|(?:cell |mobile |home |work )?(?:phone|number|e-?mail|address|account)(?: number| address)?)"
                   r"\s*[:=]?\s*$", re.I)


def withhold(q, stop=frozenset()):
    """(the words to send, how many details were taken out). The words are "" when nothing useful is left.

    Raises ValueError when the lists of what to hide can't be read, so that nothing is sent without them."""
    text = " ".join(q.split())
    try:
        spans = []
        for start, end in _spans(text):
            if end > start:
                lead = _LEAD.search(text[:start])  # "my phone is" goes with the number
                spans.append((lead.start() if lead else start, end))
        spans.sort()
    except Exception as e:
        log.warning("web search stopped, private details not checked: %s", type(e).__name__)
        raise ValueError(UNREADABLE) from None
    if not spans:
        return text, 0
    out, pos, count = [], 0, 0
    for start, end in spans:
        if start >= pos:
            out.append(text[pos:start])
            count += 1
        pos = max(pos, end)
    kept = " ".join((" ".join(out) + " " + text[pos:]).split())
    kept = re.sub(r"[\"'“”(\[]\s*[\"'“”)\]]", "", kept)
    kept = re.sub(r"\s+([,.;?!])", r"\1", kept)
    kept = re.sub(r"\b(at|for|of|from|near|in|on),", r"\1", kept, flags=re.I)
    kept = re.sub(r"(?:[\s,]+(?:at|for|of|from|with|by|to|near|on|and|or|is|named|called))+(?=[\s?.!,]*$)", "", kept, flags=re.I)
    kept = re.sub(r"^[\s,.;:]+|[\s,;:]+$", "", kept)
    words = set(re.findall(r"[a-z0-9][a-z0-9'-]+", kept.lower())) - _LEFTOVER - set(stop)
    return (kept if words else ""), count


_shown_lock = threading.Lock()
_shown: deque[str] = deque(maxlen=1000)  # the pages this run's searches returned


def remember(urls):
    with _shown_lock:
        _shown.extend(urls)


def may_open(url):
    """With Shield on: a page a search returned, or a plain address. Anything after "?" or "#" in another link, which a
    model may have written, could carry private words to that site."""
    with _shown_lock:
        if url in _shown:
            return True
    try:
        u = urlsplit(url)
        if u.scheme != "https" or u.query or u.fragment:
            return False
        words = re.sub(r"[-_/+]+", " ", unquote(u.path))
        return not any(_spans(unquote(url))) and not any(_spans(words))
    except Exception:
        return False
