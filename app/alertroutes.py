"""Tell me when: chat requests, the Alerts page's routes and the hooks alerts.py looks through (see alerts.py).

What you watch says something about you, so the list is locked with the rest of your personal data. Watching goes on
while Capy Space is locked, as screen history does; a notification then says only that something happened.
"""
import re
import sys

import alerts

NOT_HANDLED = object()


def configure(cfg, app):
    """Make the alert list and its hooks. `app` is myrecall, read when used so tests can patch it."""
    import screenctx

    def window(hwnd):
        return app.capyplatform.current().capture.window_state(hwnd)

    def read(win):
        def current():
            live = window(win["hwnd"])
            return isinstance(live, dict) and live["app"] == win["app"] and not app.excluded(cfg, live, capture=True)
        return screenctx.window_lines(win, cfg, app.ocr_lines, current)

    def ask(system, text):
        import trustedlocal
        return trustedlocal.chat(cfg, app.ROOT, app.ensure_llm, lambda: app._llm_proc,
                                 lambda: not cfg.get("config_recovery_required"),
                                 [{"role": "system", "content": system}, {"role": "user", "content": text}], max_tokens=200)

    def notify(alert):
        if app.quiet(cfg) or cfg.get("config_recovery_required"):
            return False  # kept until Do not disturb is off
        if sys.platform == "darwin":
            import activity
            return activity.announce("alert-ready")  # a fixed event name; the app asks for the words (/api/alerts/notice)
        import briefing
        title, text = alerts.told(alert)
        if app.LOCK.locked(cfg):
            title, text = "Capy alert", "Something you asked Capy to watch for happened. Unlock Capy Space to see it."
        briefing.nudge(title, text, "alert")
        return True

    alerts.CURRENT = alerts.Alerts(app.DATA, {
        "encrypt": app.encrypt, "decrypt": app.decrypt, "window": window, "read": read, "ask": ask, "notify": notify,
        "excluded": lambda win: app.excluded(cfg, win, capture=True), "slow": lambda: app.power.mode(cfg) != "full"})
    return alerts.CURRENT


def from_chat(q, env, app, *, hint=None, source=None, use_current=False) -> dict | None:
    """{"reply", "alert"?} for "tell me when…", or None for any other message.

    hint / source: the window the composer's chip named, or the one added to the question. use_current: the mini bar
    opens over the window you mean."""
    wish = alerts.parse(q)
    if not wish or alerts.CURRENT is None:
        return None
    grant = app.LOCK.grant_id(env.cfg)
    if grant is None:
        return {"reply": "Unlock Capy Space and ask me again, so I can set up that alert."}
    window = None
    if not wish["url"] and (hint is not None or source is not None or use_current):
        import screenctx
        window = screenctx.chosen_window(env.cfg, app.excluded, hint, source, grant=grant)
    try:
        alert = alerts.CURRENT.start(wish, window)
    except (alerts.AlertError, PermissionError) as e:
        return {"reply": str(e)}
    return {"reply": alerts.started_text(alert), "alert": alert}


def get(h, u, env, app):
    if u.path != "/api/alerts":
        return NOT_HANDLED
    if app.LOCK.locked(env.cfg):
        return h._json({"locked": True, "error": "Capy Space is locked"}, 423)
    return h._json({"alerts": alerts.CURRENT.all() if alerts.CURRENT else [], "max": alerts.MAX_ACTIVE})


def post(h, u, body, env, app):
    if not u.path.startswith("/api/alerts/"):
        return NOT_HANDLED
    store = alerts.CURRENT
    if u.path == "/api/alerts/notice":  # the Mac app, about to show a notification
        if store is None or app.LOCK.locked(env.cfg):
            return h._json({"text": None})
        ended = [a for a in store.all() if a["state"] in ("fired", "closed")]
        return h._json({"text": ": ".join(alerts.told(ended[0])) if ended else None})
    if app.LOCK.locked(env.cfg):
        return h._json({"locked": True, "error": "Capy Space is locked"}, 423)
    if store is None:
        return h._json({"error": "Alerts aren't available."}, 503)
    try:
        if u.path == "/api/alerts/create":
            url, when = str(body.get("url") or "").strip()[:2000], str(body.get("when") or "").strip()[:200]
            if not re.match(r"https?://", url, re.I):
                url = "https://" + url
            return h._json({"alert": store.watch_page(url, alerts.condition(when))})
        m = re.fullmatch(r"/api/alerts/([0-9a-f]{12})/(stop|again|delete)", u.path)
        if not m:
            return h._send(404, b"not found", "text/plain")
        if m[2] == "delete":
            store.delete(m[1])
            return h._json({"ok": True})
        return h._json({"alert": store.stop(m[1]) if m[2] == "stop" else store.again(m[1])})
    except KeyError:
        return h._json({"error": "That alert is no longer on the list."}, 404)
    except (alerts.AlertError, PermissionError) as e:
        return h._json({"error": str(e)}, 409)
