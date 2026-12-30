"""Hub routes for the toolbox's keep awake tool (/api/keepawake).

get() and post() return NOT_HANDLED for any other path, so getroutes and controlroutes can hand every request here
first. They run behind the hub's launcher token like every other /api route.
"""
import re

NOT_HANDLED = object()
POST = re.compile(r"/api/keepawake/([a-z]{2,20})\Z")


def get(h, u, qs, env, app):
    if u.path == "/api/keepawake":
        import keepawake
        return h._json(keepawake.dispatch_get())
    return NOT_HANDLED


def post(h, u, body, env, app):
    m = POST.fullmatch(u.path)
    if not m:
        return NOT_HANDLED
    if not isinstance(body, dict):
        return h._json({"error": "Expected a JSON object."}, 400)
    try:
        import keepawake
        return h._json(keepawake.dispatch_post(m.group(1), body, env.cfg))
    except PermissionError as e:
        return h._json({"error": str(e) or "This isn't allowed."}, 403)
    except LookupError as e:
        return h._json({"error": str(e) or "Not found."}, 404)
    except ValueError as e:
        return h._json({"error": str(e) or "Invalid request."}, 400)
    except OSError as e:
        app.log.info("%s: %s", u.path, e)
        return h._json({"error": "The computer couldn't do that. Try again."}, 500)
