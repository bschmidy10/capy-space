"""Send meeting notes or a chat answer somewhere useful in one step: Apple Notes on a Mac.

Markdown and the clipboard are handled in the hub itself. Apple Notes takes simple HTML, so the Markdown Capy
writes (headings, bullets, to-dos, bold, links) is turned into that here and handed to Notes through AppleScript,
into a "Capy Space" folder of the default account. The text is passed as script arguments, never pasted into the
script, so nothing in a note can change what the script does. macOS asks once before Capy may control Notes.
"""
from __future__ import annotations

import html
import re
import subprocess
import sys

FOLDER = "Capy Space"
MAX_CHARS = 400_000

_SCRIPT = """on run argv
  set theFolder to item 1 of argv
  set theBody to item 2 of argv
  tell application "Notes"
    set theAccount to default account
    if not (exists folder theFolder of theAccount) then make new folder at theAccount with properties {name:theFolder}
    set theNote to make new note at folder theFolder of theAccount with properties {body:theBody}
    return id of theNote
  end tell
end run"""


def available() -> bool:
    return sys.platform == "darwin"


def targets() -> dict:
    return {"apple_notes": available()}


def _inline(text: str) -> str:
    t = html.escape(text, quote=True)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", t)
    t = re.sub(r"`([^`]+)`", r"<tt>\1</tt>", t)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', t)
    t = re.sub(r"&lt;(https?://[^\s&]+)&gt;", r'<a href="\1">\1</a>', t)
    return t


def markdown_to_html(md: str) -> str:
    """The small part of Markdown that notes and answers use, as the HTML Apple Notes understands."""
    out: list[str] = []
    items: list[str] = []
    kind: str | None = None

    def flush():
        nonlocal items, kind
        if items:
            out.append(f"<{kind}>" + "".join(f"<li>{i}</li>" for i in items) + f"</{kind}>")
        items, kind = [], None

    for line in md.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        heading = re.match(r"(#{1,6})\s+(.*)", stripped)
        todo = re.match(r"[-*]\s+\[( |x|X)\]\s+(.*)", stripped)
        bullet = re.match(r"[-*•]\s+(.*)", stripped)
        number = re.match(r"\d+[.)]\s+(.*)", stripped)
        if heading:
            flush()
            level = min(len(heading.group(1)), 3)
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif todo:
            if kind != "ul":
                flush()
                kind = "ul"
            items.append(("☑ " if todo.group(1).lower() == "x" else "☐ ") + _inline(todo.group(2)))
        elif bullet or number:
            want = "ul" if bullet else "ol"
            if kind != want:
                flush()
                kind = want
            match = bullet or number
            assert match is not None
            items.append(_inline(match.group(1)))
        elif not stripped:
            flush()
            out.append("<div><br></div>")
        else:
            flush()
            out.append(f"<div>{_inline(stripped)}</div>")
    flush()
    return "".join(out)


def to_apple_notes(title: str, markdown: str) -> str:
    """Make a new note in Notes' "Capy Space" folder. Returns the note's id; raises RuntimeError with a message for
    the user when Notes can't be reached or Capy isn't allowed to control it."""
    if not available():
        raise RuntimeError("Apple Notes is only available on a Mac.")
    title = " ".join(str(title or "").split())[:200] or "Capy Space"
    body = markdown_to_html(str(markdown or "")[:MAX_CHARS])
    if not re.match(r"<h1>", body):
        body = f"<h1>{html.escape(title)}</h1>" + body
    try:
        done = subprocess.run(["/usr/bin/osascript", "-", FOLDER, body], input=_SCRIPT, capture_output=True,
                              text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Notes didn't answer. Open Notes and try again.") from None
    if done.returncode:
        err = done.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            raise RuntimeError("Allow Capy Space to control Notes in System Settings → Privacy & Security → Automation.")
        raise RuntimeError("Couldn't add the note to Apple Notes." + (f" ({err[:160]})" if err else ""))
    return done.stdout.strip()
