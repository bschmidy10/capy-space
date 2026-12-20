"""Promise routes: the open list, and Add to Reminders / To Do, Done, Not mine for one promise (promises.py).

Promises come from your meetings and screen, so they are locked with the rest of your personal data.
"""
import re

import promises

NOT_HANDLED = object()


def get(h, u, env, app):
    if u.path != "/api/promises":
        return NOT_HANDLED
    if app.LOCK.locked(env.cfg):
        return h._json({"locked": True}, 423)
    return h._json({"waiting": promises.waiting(), "promises": promises.open_items(), "target": promises.target_name(),
                    "enabled": bool(env.cfg.get("promises", True))})


def post(h, u, body, env, app):
    if not u.path.startswith("/api/promises"):
        return NOT_HANDLED
    if app.LOCK.locked(env.cfg):
        return h._json({"locked": True}, 423)
    if u.path == "/api/promises/waiting":
        grant = env.utilities["grant_id"]()
        def check():
            if grant is None or env.utilities["grant_id"]() != grant:
                raise PermissionError("Unlock to edit follow-ups.")
        try:
            return h._json(promises.follow_up(body, check))
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
        except PermissionError:
            return h._json({"locked": True}, 423)
    m = re.fullmatch(r"/api/promises/([0-9a-f]{12})/(add|done|dismiss)", u.path)
    if not m:
        return h._send(404, b"not found", "text/plain")
    pid, act = m.groups()
    if not promises.get(pid):
        return h._json({"error": "That promise is no longer on the list."}, 404)
    if act == "add":
        try:
            return h._json(promises.add_to_tasks(pid))
        except RuntimeError as exc:
            return h._json({"error": str(exc)}, 409)
    status = {"done": "done", "dismiss": "dismissed"}[act]
    return h._json({"ok": True, "promise": promises.public(promises.set_status(pid, status))})
