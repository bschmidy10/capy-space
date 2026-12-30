"""Next steps under a chat answer: Add reminder and Open in app (app/web/hub-conversation.js).

Save to Notes reuses /api/export/notes and Draft reply is a follow-up question, so neither needs a route here.
Nothing runs until the person presses the button, and the reminder's text is what they confirmed in the page.
"""
import subprocess
import sys

import history as historydb
import reminders
import shieldpolicy

NOT_HANDLED = object()


def targets() -> dict:
    """What this computer can do in one step, so the page shows only buttons that work here."""
    return {"reminders": reminders.target_name(), "open_app": sys.platform == "darwin"}


def add_reminder(task: str, notes: str = "") -> dict:
    """One reminder in Reminders (Mac) or To Do (Windows). RuntimeError carries a message to show."""
    task = " ".join(str(task or "").split())[:200]
    if not task:
        raise ValueError("Write what to be reminded about.")
    if shieldpolicy.enabled():
        raise RuntimeError("Capy Shield blocks sending this to another app.")
    notes = ("Found by Capy Space: " + " ".join(str(notes or "").split())[:900]).removesuffix(": ")
    platform = str(sys.platform)  # (a plain string, so type checks on one OS still read the other OS's branch)
    if platform == "darwin":
        return reminders.to_reminders(task, notes)
    if platform == "win32":
        return reminders.to_todo(task, notes)
    raise RuntimeError("Adding reminders works on a Mac (Reminders) or Windows (To Do).")


def frame_app(c, frame_id: int) -> str:
    """The app a saved moment was captured from, read from history, never from the page."""
    row = historydb.by_ids(c, "filter_meta", [frame_id]).get(frame_id)
    return str((row or {}).get("app") or "").strip()


def open_app(name: str) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("Opening the app from an answer works on a Mac.")
    if not name or "/" in name or name.startswith("-"):
        raise RuntimeError("Capy doesn't know which app this was.")
    done = subprocess.run(["/usr/bin/open", "-a", name[:60]], capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise RuntimeError(f"Couldn't open {name[:60]}.")


def post(h, u, body, env, app):
    if u.path not in ("/api/answers/reminder", "/api/answers/open-app"):
        return NOT_HANDLED
    if app.LOCK.locked(env.cfg):
        return h._json({"locked": True}, 423)
    if u.path == "/api/answers/reminder":
        try:
            return h._json({"ok": True, **add_reminder(body.get("task", ""), body.get("notes", ""))})
        except ValueError as exc:
            return h._json({"error": str(exc)}, 400)
        except RuntimeError as exc:
            return h._json({"error": str(exc)}, 409)
    try:
        frame_id = int(body.get("id"))
    except (TypeError, ValueError):
        return h._json({"error": "Unknown moment."}, 400)
    grant = env.utilities["grant_id"]()
    if grant is None:
        return h._json({"locked": True}, 423)
    try:
        with historydb.grant(env.utilities["grant_id"], expected=grant), app.closing(app.db()) as c:
            name = frame_app(c, frame_id)
    except historydb.Locked:
        return h._json({"locked": True}, 423)
    if not name:
        return h._json({"error": "That moment is no longer in your history."}, 404)
    try:
        open_app(name)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        return h._json({"error": str(exc) or f"Couldn't open {name}."}, 409)
    return h._json({"ok": True, "app": name})
