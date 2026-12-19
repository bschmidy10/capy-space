"""The hub on macOS: the Mac counterpart of hubwin.py.

The window itself belongs to the menu-bar app (macos/, "Capy Space.app"): a full-screen panel over a live blur of the
desktop, shown with ⌥Space. The server asks that app to show or hide it through a Unix socket the app listens on
(data/overlay.sock, owner-only, and the app checks the caller is the same user). If the app isn't running, it is
opened with the same command.

osenv installs this module as `hubwin` on macOS, so existing callers work unchanged.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

# The server's own root (myrecall.ROOT): MYRECALL_ROOT, else ~/Library/Application Support/MyRecall.
ROOT = Path(os.environ.get("MYRECALL_ROOT")
            or Path(os.environ.get("LOCALAPPDATA") or Path.home() / "Library" / "Application Support") / "MyRecall")
SOCKET = ROOT / "data" / "overlay.sock"
BUNDLE_ID = "io.github.bschmidy10.capyspace"
EDGE = None  # no Edge app window on a Mac: "open as a window" uses the default browser
VIEWS = {"home", "prefs", "meetings", "files", "clipboard", "tools", "agent", "capyplugins", "capyshield", "capysend",
         "capyfind", "snippets", "filefix"}


def _send(cmd: str) -> bool:
    if not SOCKET.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(SOCKET))
            s.sendall(cmd.encode() + b"\n")
            return s.recv(16).startswith(b"ok")
    except OSError:
        return False


def notify_activity(kind):
    if kind in ("image-ready", "score-final", "promise-found", "recap-ready"):
        return _send(kind)
    return False


CALL_APP = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&'+-]{0,39}")


def call_prompt(app: str) -> bool:
    """Show the menu-bar app's "Take meeting notes?" panel for a call in `app` (meetings.CallWatcher). True once the
    app took it; False leaves the offer in /api/meetings/status for the hub to show."""
    return CALL_APP.fullmatch(app or "") is not None and _send("callprompt " + app)


def call_notice(event: str, app: str) -> bool:
    """A macOS notification that notes for a call started ("started") or stopped ("ended") by themselves."""
    if event not in ("started", "ended") or CALL_APP.fullmatch(app or "") is None:
        return False
    return _send(f"call{event} {app}")


# What the menu-bar icon shows, pushed as it changes so the icon never waits for a menu to open: "history on|paused",
# "permission granted|missing" (Screen Recording), "notes on|off" (meeting notes, from any source: the web Meeting
# notes page, a call prompt, a Shortcut) and "service ready|stopping". Fixed words only, never content.
MENUBAR_WORDS = {"history": ("on", "paused"), "permission": ("granted", "missing"), "notes": ("on", "off"),
                 "service": ("ready", "stopping")}


def menubar_changes(sent: dict, now: dict) -> list[str]:
    """The commands that bring the app from `sent` (what it last took) to `now`, in a fixed order."""
    out = []
    for key, words in MENUBAR_WORDS.items():
        word = now.get(key)
        if word in words and sent.get(key) != word:
            out.append(f"{key} {word}")
    return out


def watch_menubar(stop, read, interval: float = 1.5) -> None:
    """Pushes the menu-bar state whenever it changes, until `stop` is set; then says the service is stopping, so the
    icon dims at once and drops an answer that will never finish. `read()` returns {"history": "on", ...}. A command
    the app didn't take (it isn't listening yet) is sent again on the next round."""
    sent: dict = {}
    while True:
        try:
            now = {**read(), "service": "ready"}
        except Exception:  # a busy or half-started server: try again next round
            now = {}
        for command in menubar_changes(sent, now):
            if _send(command):
                key, _, word = command.partition(" ")
                sent[key] = word
        if stop.wait(interval):
            break
    _send("service stopping")


def overlay_cmd(cmd: str, cfg: dict | None = None) -> bool:
    """show [view] | toggle [view] | hide | quit | captions | companion | dock. Starts the app for show/toggle/captions when it isn't
    running. True once the app took the command."""
    cmd = " ".join(cmd.split()) or "prep"
    verb, _, view = cmd.partition(" ")
    if view and view not in VIEWS:
        return False
    if _send(cmd):
        return True
    if verb in ("hide", "quit", "prep", "companion"):  # the companion lives in the app that runs this server
        return False
    try:  # not running: open the app, then hand it the command once it listens
        subprocess.Popen(["/usr/bin/open", "-g", "-b", BUNDLE_ID], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    for _ in range(40):
        time.sleep(0.25)
        if _send(cmd):
            return True
    return False


def hub_style() -> str:
    try:
        return json.loads((ROOT / "config.json").read_text(encoding="utf-8")).get("hub_style", "overlay")
    except Exception:
        return "overlay"


def overlay_on() -> bool:
    return True


def overlay_prep():
    pass


def find_hub():
    return None  # the panel is excluded from capture and never steals "the window you were using"


def is_overlay(hwnd) -> bool:
    return True


def is_hub_foreground() -> bool:
    return False


def hide_hub():
    overlay_cmd("hide")


def show_hub(cfg: dict, view: str = "home"):
    overlay_cmd("show" if view == "home" else f"show {view}", cfg)


def toggle_hub(cfg: dict, view: str = "home"):
    """With Active Overlay on, the Capy shortcut and the wake word open the companion's panel about the window under
    the pointer, as on Windows; if the server can't take that, Settings opens so the mode can be changed."""
    if view == "home" and (cfg.get("hub_style") or hub_style()) == "active":
        try:
            companion_command(cfg, "toggle")
            return
        except OSError:
            overlay_cmd("show prefs", cfg)
            return
    overlay_cmd("toggle" if view == "home" else f"toggle {view}", cfg)


def open_window(cfg: dict, view: str = "home"):
    """"Open as a window": the web UI in the default browser, beside your apps. The address carries a one-time code,
    never the launcher token, because browsers keep (and may sync) every address they open."""
    import launchcodes
    if view not in VIEWS:
        view = "home"
    code = launchcodes.mint()
    subprocess.Popen(["/usr/bin/open", f"http://127.0.0.1:{cfg.get('web_port', 18200)}/?c={code}&view={view}"])


def toggle_dock() -> str:
    """Compact mode: the menu-bar app docks the hub as a side panel on the right edge, or puts it back the way it
    was. Starts the app if it isn't running; LookupError when it never answers."""
    if not overlay_cmd("dock"):
        raise LookupError("hub not open")
    return "toggled"


def _post_to_hub(cfg, path, body):
    tok = (ROOT / "data" / "token.txt").read_text().strip()
    req = urllib.request.Request(f"http://127.0.0.1:{cfg.get('web_port', 18200)}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "X-MyRecall": "1", "X-MyRecall-Token": tok})
    with urllib.request.urlopen(req, timeout=3):
        pass


def companion_command(cfg, command):
    """"prompt" opens the Active Overlay's panel, "toggle" opens or closes it. The server keeps the command and tells
    the menu-bar app (activemode.MacCompanion), which runs the companion. Raises OSError when the server is
    unreachable or Active Overlay is off (HTTP 409)."""
    _post_to_hub(cfg, "/api/active-overlay/open", {"command": command})


def copilot_key_thread(*args, **kwargs):
    raise OSError("Global shortcuts on macOS are handled by the Capy Space menu-bar app")
