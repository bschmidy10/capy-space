"""Text snippet routes (/api/snippets…) for the Snippets page and the Mac app's keyboard watcher.

GET  /api/snippets              the list, for the editor
GET  /api/snippets/triggers     enabled triggers and a version, for a watcher (never the bodies)
POST /api/snippets/save         {"snippet": {...}} add or change one
POST /api/snippets/quick        {"text"} keep some text as a snippet; Capy picks the trigger
POST /api/snippets/delete       {"id"}
POST /api/snippets/enabled      {"enabled": bool} the tool's switch
POST /api/snippets/preview      {"body", "values"?} render without typing (no clipboard, no model)
POST /api/snippets/expand       {"trigger", "values"?} render a matched trigger for a watcher to type
"""
import json
import threading

import snippets

MAX_BODY = 256 * 1024
UNLOCKED_PATHS = frozenset({"/api/snippets/triggers", "/api/snippets/expand"})
_stores: dict = {}
_stores_lock = threading.Lock()
_ai_busy = threading.BoundedSemaphore(1)


def store(data) -> snippets.Store:
    key = str(data)
    with _stores_lock:
        if key not in _stores:
            _stores[key] = snippets.Store(data)
        return _stores[key]


def clipboard_text() -> str:
    import myrecall
    text, _ = myrecall._clipboard_module().read_text()
    return text or ""


def local_ai(cfg):
    """The on-device model, as a callable for snippets.expand. One AI snippet at a time."""
    def ask(messages):
        import myrecall
        if not _ai_busy.acquire(blocking=False):
            raise RuntimeError("busy")
        try:
            out: list[str] = []
            status = myrecall.stream_chat(cfg, [messages[-1]], out.append, system=messages[0]["content"],
                                          limit=snippets.MAX_AI_INPUT + 2000, max_tokens=1200)
            if isinstance(status, dict) and status.get("status") in ("source_disabled", "unavailable"):
                raise RuntimeError("model unavailable")
            return "".join(out)
        finally:
            _ai_busy.release()
    return ask


def handle(h, method, u, env, app):
    origin = h.headers.get("Origin")
    if ((origin and origin != "http://" + h.headers.get("Host", ""))
            or h.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
        return h._json({"error": "Open Snippets in Capy Space."}, 403)
    box = store(app.DATA)
    try:
        if method == "GET":
            if u.path == "/api/snippets":
                return h._json(box.listing(env.cfg))
            if u.path == "/api/snippets/triggers":
                return h._json(box.triggers(env.cfg))
            return h._json({"error": "Unknown snippets route."}, 404)
        body = _body(h)
        if u.path in ("/api/snippets/import", "/api/snippets/library"):
            import library_transfer
            import snippet_sync
            guard = snippet_sync.guard_for(env.utilities["grant_id"])
            try:
                if u.path.endswith("/import"):
                    result = library_transfer.handle(body, env, app, box, guard)
                else:
                    ctx = app.backup_ctx(env.cfg, env.utilities["grant_id"])
                    result = snippet_sync.handle(ctx, box, body)
                guard()
                return h._json(result)
            except PermissionError:
                return h._json({"error": "Unlock Capy and check Shield or folder permissions."}, 403)
            except (OSError, RuntimeError, RecursionError):
                return h._json({"error": "Check the folder, library passphrase and file permissions."}, 400)
        if u.path == "/api/snippets/save":
            return h._json({"snippet": box.save(body.get("snippet")), **box.triggers(env.cfg)})
        if u.path == "/api/snippets/quick":
            if not isinstance(body.get("text"), str):
                raise ValueError("There’s no text to save.")
            snippet, new = box.quick(body["text"])
            typed = snippets.typed_keys(snippet)[0]
            return h._json({"id": snippet["id"], "typed": typed, "new": new, "on": box.triggers(env.cfg)["enabled"]})
        if u.path == "/api/snippets/delete":
            box.delete(str(body["id"]))
            return h._json({"ok": True, **box.triggers(env.cfg)})
        if u.path == "/api/snippets/enabled":
            if type(body.get("enabled")) is not bool:
                raise ValueError("Choose on or off.")
            box.set_enabled(body["enabled"])
            # The page's own switch, and the Toolbox's: both have to be on for anything to expand.
            return h._json({**box.triggers(env.cfg), "enabled": body["enabled"], "toolbox_on": snippets.toolbox_on(env.cfg)})
        if u.path == "/api/snippets/preview":
            text = body.get("body")
            if not isinstance(text, str) or len(text) > snippets.MAX_BODY:
                raise ValueError("Write the snippet text first.")
            values = body.get("values") if isinstance(body.get("values"), dict) else {}
            text = snippets.resolve(box, text, env.cfg)
            return h._json({**snippets.render(text, values, clipboard="(clipboard text)"),
                            "fields": snippets.fields(text)})
        if u.path == "/api/snippets/expand":
            values = body.get("values")
            if values is not None and not isinstance(values, dict):
                raise ValueError("Fill-ins must be name and value pairs.")
            apps = body.get("applications", [])
            trigger, suffix = snippets.expansion_target(box, body.get("trigger"), env.cfg, apps, body.get("picker") is True)
            if not trigger:
                return h._json({"status": "none"})
            result = snippets.expand(box, trigger, values, clipboard=clipboard_text,
                                     ai=local_ai(env.cfg), cfg=env.cfg, apps=apps)
            snippets.retain_delimiter(result, suffix)
            if result.get("status") == "ok":
                if "steps" in result and body.get("supports_actions") is not True:
                    return h._json({"status": "error", "error": "Actions require a compatible Mac."})
                box.note_use(trigger, len(result["text"]))
            return h._json(result)
        return h._json({"error": "Unknown snippets route."}, 404)
    except snippets.SnippetError as exc:
        return h._json({"error": str(exc)}, 400)
    except LookupError as exc:
        return h._json({"error": str(exc) or "Not found."}, 404)
    except (KeyError, TypeError):
        return h._json({"error": "A required field is missing."}, 400)
    except ValueError as exc:
        return h._json({"error": str(exc) or "Invalid request."}, 400)
    except OSError:
        return h._json({"error": "Capy couldn’t save your snippets."}, 500)


def _body(h) -> dict:
    try:
        length = int(h.headers.get("Content-Length", ""))
    except ValueError:
        raise ValueError("A valid content length is required.") from None
    if h.headers.get("Transfer-Encoding") or not 0 < length <= MAX_BODY:
        raise ValueError("Request size is outside the permitted range.")
    raw = h.rfile.read(length)  # read the whole body first: closing with unread bytes can reset the connection
    if h.headers.get_content_type() != "application/json":
        raise ValueError("Send JSON.")
    try:
        body = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid JSON request.") from None
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object.")
    return body
