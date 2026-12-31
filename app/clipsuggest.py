"""Offer to keep text you copy again and again as a snippet.

Only a count and a time are kept for each clip, in the clipboard database, and they go when the clip does. The offer
shows in the clipboard list (Mac) and on the Clipboard page while Capy is unlocked; "Not now" ends it for that clip.
"""
from __future__ import annotations

import re
import time

import redact

TIMES = 3                 # copied on this many separate occasions
APART = 120               # seconds: copies closer than this are one occasion
RECENT = 14 * 86400
MIN_LEN, MAX_LEN = 8, 2000

_EMAIL_OR_LINK = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+|(?:https?://|www\.)\S+", re.I)


def initialize(c):
    c.execute("""CREATE TABLE IF NOT EXISTS clip_repeats(clip_id INTEGER PRIMARY KEY, copies INTEGER NOT NULL,
                 last REAL NOT NULL, declined INTEGER NOT NULL DEFAULT 0)""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS clip_repeat_delete AFTER DELETE ON clips BEGIN
                 DELETE FROM clip_repeats WHERE clip_id=old.id; END""")


def note(c, clip_id, now: float):
    """Count one copy of a clip."""
    c.execute("""INSERT INTO clip_repeats(clip_id,copies,last) VALUES(?,1,?) ON CONFLICT(clip_id) DO UPDATE SET
                 copies=copies+(excluded.last-last>=?), last=excluded.last""", (clip_id, now, APART))


def worth_offering(text: str) -> bool:
    """Text someone would type again. One word that isn't an address or a link is as likely a password or a code."""
    text = text.strip()
    if not MIN_LEN <= len(text) <= MAX_LEN or redact.unsafe_copy(text):
        return False
    return bool(_EMAIL_OR_LINK.fullmatch(text)) or (len(text.split()) > 1 and any(ch.isalpha() for ch in text))


def suggestion(c, snippets: list, now: float | None = None) -> dict | None:
    """{"id", "text", "copies"} for the clip most worth keeping, or None. `snippets` are the ones already saved."""
    since = (time.time() if now is None else now) - RECENT
    kept = {s["body"].strip().replace("{{", "{").replace("}}", "}") for s in snippets}
    for row in c.execute("""SELECT id,text,copies FROM clip_repeats JOIN clips ON id=clip_id
                            WHERE copies>=? AND declined=0 AND last>=? AND kind IN ('text','rich') AND length(text)<=?
                            ORDER BY copies DESC,last DESC LIMIT 20""", (TIMES, since, MAX_LEN + 100)):
        text = row["text"].replace("\r\n", "\n").strip()
        if text not in kept and worth_offering(text):
            return {"id": row["id"], "text": text, "copies": row["copies"]}
    return None


def decline(c, clip_id):
    c.execute("UPDATE clip_repeats SET declined=1 WHERE clip_id=?", (clip_id,))
