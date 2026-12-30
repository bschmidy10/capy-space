"""Hand one task to Reminders (Mac) or To Do (Windows): the "Add reminder" step under a chat answer (answeractions.py).

Windows makes an Outlook task, which classic Outlook syncs to Microsoft To Do. Without classic Outlook, the task is
copied and Microsoft To Do opens so you can paste it. A RuntimeError carries a message to show.
"""
from __future__ import annotations

import os
import subprocess
import sys

TODO_APP = "shell:AppsFolder\\Microsoft.Todos_8wekyb3d8bbwe!App"
_REMINDERS_SCRIPT = """on run argv
	tell application "Reminders"
		return id of (make new reminder with properties {name:(item 1 of argv), body:(item 2 of argv)})
	end tell
end run
"""


def target_name() -> str:
    return "Reminders" if sys.platform == "darwin" else "To Do" if sys.platform == "win32" else ""


def to_reminders(task: str, notes: str) -> dict:
    try:
        done = subprocess.run(["/usr/bin/osascript", "-", task, notes],
                              input=_REMINDERS_SCRIPT, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Reminders didn't answer. Open Reminders and try again.") from None
    if done.returncode:
        err = done.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            raise RuntimeError("Allow Capy Space to control Reminders in System Settings → Privacy & Security → Automation.")
        raise RuntimeError("Couldn't add the reminder." + (f" ({err[:160]})" if err else ""))
    return {"to": "Reminders", "ref": done.stdout.strip(), "message": f"Added “{task}” to Reminders."}


def _outlook_task(task: str, notes: str) -> bool:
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
        item = outlook.CreateItem(3)  # olTaskItem
        item.Subject = task
        item.Body = notes
        item.Save()
        return True
    finally:
        comtypes.CoUninitialize()


def to_todo(task: str, notes: str) -> dict:
    if _outlook_task(task, notes):
        return {"to": "To Do", "message": f"Added “{task}” to your Outlook tasks. It shows up in Microsoft To Do "
                                          "once Outlook syncs."}
    import clipboard
    copied = clipboard.restore_entry("text", task, None)
    try:
        getattr(os, "startfile")(TODO_APP)  # Windows only; a fixed Store app id, nothing from the page
    except OSError:
        raise RuntimeError("Install Microsoft To Do or classic Outlook to add tasks." +
                           (" The task is copied, so you can paste it anywhere." if copied else "")) from None
    return {"to": "To Do", "copied": copied, "message": "Microsoft To Do is open. " +
            ("The task is copied: paste it into a list." if copied else f"Add “{task}” to a list.")}
