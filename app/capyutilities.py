"""Local authenticated utility routes. No provider tools are callable by the desktop agent."""
import importlib
import json
import re
import threading

ROUTE = re.compile(r"/api/utilities/(send|find|shield|plugins)/([a-z][a-z0-9-]{0,40})\Z")
MODULES = {"send": "capysend", "find": "capyfind", "shield": "capyshield", "plugins": "capyplugins"}
ASSETS = frozenset({"/capysend.js", "/capyfind.js", "/capyshield.js", "/shieldclient.js", "/aiaccess.js", "/shieldimage.js", "/capyplugins.js", "/scoreboard.js",
                    "/filefix.js"})
VIEW_IDS = ("capysend", "capyfind", "capyshield", "capyplugins", "filefix")
_picker = threading.Lock()
MAX_JSON = 128 * 1024
MAX_IMAGE = 8 * 1024 * 1024


_local_reviews = threading.BoundedSemaphore(2)
CUSTOM_PREVIEW = "/api/utilities/shield/custom-preview"
QUOTE_COMPARE = "/api/utilities/plugins/quote-compare"
# Two 1 MiB attachments expanded to base64, with space for the selected options.
MAX_QUOTE_JSON = 3 * 1024 * 1024


def handle(handler, path, ctx):
    if path not in (CUSTOM_PREVIEW, QUOTE_COMPARE, "/api/utilities/shield/image-preview"):
        return _handle(handler, path, ctx)
    if not _local_reviews.acquire(blocking=False):
        return handler._json({"error": "Other local reviews are in progress. Try again shortly."}, 429)
    try:
        return _handle(handler, path, ctx)
    finally:
        _local_reviews.release()


def _handle(handler, path, ctx):
    match = ROUTE.fullmatch(path)
    tool, action = match.groups() if match else (None, None)
    if not ctx["unlocked"]():
        return handler._json({"locked": True, "error": "Unlock Capy to use this tool."}, 423)
    image = (tool, action) == ("shield", "image-preview")
    try:
        length = int(handler.headers.get("Content-Length", ""))
    except ValueError:
        return handler._json({"error": "A valid content length is required."}, 400)
    # A flattened 4 MP editor canvas can be larger than the original JPEG.
    limit = MAX_IMAGE if image else MAX_JSON
    if path == CUSTOM_PREVIEW:
        limit = 24 * 1024 * 1024
    elif path == QUOTE_COMPARE:
        limit = MAX_QUOTE_JSON
    if handler.headers.get("Transfer-Encoding") or not 0 < length <= limit:
        return handler._json({"error": "Request size is outside the permitted range."}, 413)
    try:
        # Consume an authenticated, size-bounded body before sending a terminal
        # response. Closing with unread bytes can reset the HTTP connection on Windows.
        timeout = handler.connection.gettimeout()
        handler.connection.settimeout(8)
        try:
            raw = handler.rfile.read(length)
        finally:
            handler.connection.settimeout(timeout)
        if len(raw) != length:
            raise ValueError("Incomplete request.")
        if not ctx["unlocked"]():
            return handler._json({"locked": True, "error": "Unlock Capy to use this tool."}, 423)
        if not match:
            return handler._json({"error": "Unknown utility action."}, 404)
        accepted = ("application/octet-stream", "image/png", "image/jpeg", "image/webp") if image else ("application/json",)
        if handler.headers.get_content_type() not in accepted:
            return handler._json({"error": "Unsupported content type."}, 415)
        if image:
            from shieldimage import inspect_pixels
            result = inspect_pixels(raw, ctx["ocr_lines"])
        else:
            try:
                body = json.loads(raw)
            except (UnicodeError, ValueError, RecursionError):
                raise ValueError("Invalid JSON request.") from None
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            if tool == "shield" and action == "set-protection":
                import shieldpolicy
                if set(body) != {"enabled"} or type(body["enabled"]) is not bool:
                    raise ValueError("Choose Shield on or off, then press Apply.")
                if not ctx["unlocked"]():
                    raise PermissionError("Unlock Capy before changing Shield.")
                result = shieldpolicy.set_enabled(body["enabled"])
            elif tool == "send" and action == "pick-file":
                if body or not _picker.acquire(blocking=False):
                    raise ValueError("Close the current picker and try again with no parameters.")
                try:
                    result = {"path": ctx["pick_file"]()}
                finally:
                    _picker.release()
            elif tool == "shield" and action == "custom-redact":
                from shieldredaction import draft
                result = draft(body, ctx)
            elif tool == "shield" and action.startswith("ai-"):
                import aiaccess
                result = aiaccess.manage(action, body, {"grant_id": ctx["grant_id"], "port": ctx["cfg"].get("web_port", 18200)})
            elif tool == "shield" and action in ("client-status", "client-key", "client-revoke"):
                import shieldclient
                result = shieldclient.ACCESS.manage(action, body)
            else:
                result = importlib.import_module(MODULES[tool]).dispatch(action, body, ctx)
        if not ctx["unlocked"]():
            return handler._json({"locked": True, "error": "Capy locked during the operation."}, 423)
        return handler._json(result)
    except PermissionError as exc:
        return handler._json({"error": str(exc) or "This action is unavailable."}, 403)
    except KeyError:
        return handler._json({"error": "A required field is missing."}, 400)
    except LookupError as exc:
        return handler._json({"error": str(exc) or "Item not found."}, 404)
    except ValueError as exc:
        return handler._json({"error": str(exc) or "Invalid request."}, 400)
    except (ConnectionError, TimeoutError):
        return handler._json({"error": "The connection ended or timed out."}, 503)
    except Exception:
        return handler._json({"error": "The utility could not complete this operation."}, 500)
