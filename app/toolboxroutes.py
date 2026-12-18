"""Hub routes for the toolbox's system tools: keep awake (/api/keepawake) and the Mac app uninstaller (/api/appcleaner).

get() and post() return NOT_HANDLED for any other path, so getroutes and controlroutes can hand every request here
first. Both run behind the hub's launcher token like every other /api route. Removing apps also needs Capy unlocked.
"""
import re

NOT_HANDLED = object()
POST = re.compile(r"/api/(keepawake|appcleaner)/([a-z]{2,20})\Z")


def get(h, u, qs, env, app):
    if u.path == "/api/keepawake":
        import keepawake
        return h._json(keepawake.dispatch_get())
    if u.path == "/api/appcleaner/apps":
        import appcleaner
        return h._json(appcleaner.dispatch_get("apps", qs))
    if u.path == "/api/appcleaner/icon":
        import appcleaner
        try:
            png = appcleaner.icon_png(qs.get("path", [""])[0]) if appcleaner.IS_MAC else None
        except (ValueError, OSError):
            png = None
        return h._send(200, png, "image/png", {"Cache-Control": "private, max-age=3600"}) if png else h._send(404, b"", "text/plain")
    return NOT_HANDLED


def post(h, u, body, env, app):
    m = POST.fullmatch(u.path)
    if not m:
        return NOT_HANDLED
    tool, action = m.groups()
    if not isinstance(body, dict):
        return h._json({"error": "Expected a JSON object."}, 400)
    try:
        if tool == "keepawake":
            import keepawake
            return h._json(keepawake.dispatch_post(action, body, env.cfg))
        import appcleaner
        if action in ("remove", "undo", "quit") and app.LOCK.locked(env.cfg):
            return h._json({"locked": True, "error": "Unlock Capy to remove apps."}, 423)
        return h._json(appcleaner.dispatch_post(action, body))
    except PermissionError as e:
        return h._json({"error": str(e) or "This isn't allowed."}, 403)
    except LookupError as e:
        return h._json({"error": str(e) or "Not found."}, 404)
    except ValueError as e:
        return h._json({"error": str(e) or "Invalid request."}, 400)
    except OSError as e:
        app.log.info("%s: %s", u.path, e)
        return h._json({"error": "The computer couldn't do that. Try again."}, 500)
