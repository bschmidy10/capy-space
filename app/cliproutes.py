"""Clipboard history routes (/api/clips…): list, search, copy back, pin, delete and the capture switches.

Moved out of myrecall.make_handler. `h` is the request handler, `env` holds the handler's state (cfg, embedder,
utilities…) and `app` reads myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
import capydb
import clipocr
import clipprivacy
import clipstack
import clipstore
import clipsuggest
import json
import recentlydeleted
import re
import snippetroutes
import snippets
import time


def handle(h, method, u, qs, env, app):
    origin = h.headers.get("Origin")
    if ((origin and origin != "http://" + h.headers.get("Host", ""))
            or h.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
        return h._json({"error": "Open Clipboard in Capy Space."}, 403)
    grant = env.utilities["grant_id"]()

    def current():
        return grant is not None and env.utilities["grant_id"]() == grant

    locked = {"locked": True, "error": "Capy Space is locked"}
    if not current():
        return h._json(locked, 423)
    try:
        if u.path in ("/api/clips/stack", "/api/clips/stack/next"):
            return _stack(h, method, u, grant, current, locked)
        if method == "GET":
            with app.closing(app.db()) as c:
                if u.path == "/api/clips/manager":
                    args = clipstore.manager_args(qs)
                    result = clipstore.page(c, *args)
                    if not args[0] and not args[2] and args[3] is None and snippets.toolbox_on(env.cfg):
                        offer = clipsuggest.suggestion(c, snippetroutes.store(app.DATA).load()["snippets"])
                        if offer:
                            result["suggest"] = offer
                    result["capture"] = app.clip_capture_status(env.cfg, env.state)
                    if result["capture"]["images"] and not result["capture"]["paused"] and c.execute(
                            "SELECT 1 FROM clips WHERE kind='image' AND image_text IS NULL LIMIT 1").fetchone():
                        clipocr.start(app, env, current)
                    result["picker"] = {"auto": env.cfg.get("clipboard_auto_paste") is True,
                                        "preview": env.cfg.get("clipboard_preview") is not False}
                elif u.path == "/api/clips":
                    q = qs.get("q", [""])[0].strip()[:300]
                    result = app.clips_search(c, env.embedder, q, limit=30 if q else 60)
                else:
                    image = re.fullmatch(r"/api/clips/([0-9]+)/image", u.path)
                    if not image:
                        return h._json({"error": "Unknown clipboard route."}, 404)
                    cid = clipstore.canonical_id(c, clipstore.number(image[1], 1, 2**63-1))
                    row = c.execute("""SELECT protected FROM clip_payloads JOIN clips USING(id)
                                       WHERE id=? AND kind='image'""", (cid,)).fetchone()
                    if row is None:
                        return h._json({"error": "Clipboard image not found."}, 404)
                    png = app.decrypt(row[0])
                    if not current():
                        return h._json(locked, 423)
                    return h._send(200, png, "image/png", {"Cross-Origin-Resource-Policy": "same-origin"})
            return h._json(result) if current() else h._json(locked, 423)

        match = re.fullmatch(r"/api/clips/([0-9]+)/(copy|copy-result|copy-ocr|manage-pin|pin|delete|action|no-snippet)", u.path)
        if not match and u.path not in ("/api/clips/clear", "/api/clips/skip-next"):
            return h._json({"error": "Unknown clipboard route."}, 404)
        cid = clipstore.number(match[1], 1, 2**63-1) if match else None
        op = match[2] if match else u.path.rsplit("/", 1)[1]
        length = int(h.headers.get("Content-Length") or 0)
        max_body = 256 * 1024 if op in ("copy-result", "manage-pin") else 4096
        if h.headers.get("Transfer-Encoding") or not 0 <= length <= max_body:
            return h._deny_post(413, b"Invalid clipboard request size", "text/plain")
        if op == "action":
            h._clip_current = current
            with app.closing(app.db()) as c:
                return h._post_route(c, u)
        raw = h.rfile.read(length)
        if op in ("pin", "delete", "clear", "manage-pin", "copy-ocr", "no-snippet"):
            if u.query:
                raise ValueError
            body = clipstore.command_body(raw)
        else:
            body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise ValueError
        if op == "skip-next":
            if body:
                raise ValueError
            if not current():
                return h._json(locked, 423)
            env.state.skip_next_clip()
            return h._json({"ok": True})
        if op == "clear" and (set(body) - {"confirm", "keep_pinned"} or body.get("confirm") != "DELETE"
                              or type(body.get("keep_pinned", False)) is not bool):
            return h._json({"error": "Confirm DELETE to clear clipboard history."}, 400)
        if op == "pin" and (set(body) != {"pinned"} or type(body["pinned"]) is not bool):
            raise ValueError
        if op == "copy" and (set(body) - {"plain"} or type(body.get("plain", False)) is not bool):
            raise ValueError
        if op == "copy-result":
            text = body.get("text")
            if (set(body) != {"text"} or not isinstance(text, str) or not text.strip() or "\0" in text
                    or len(text) > clipstore.MAX_TEXT or len(text.encode("utf-16-le")) > 2 * clipstore.MAX_TEXT):
                raise ValueError
        if op in ("delete", "copy-ocr", "no-snippet") and body:
            raise ValueError
        may_remove = op in ("delete", "clear", "manage-pin") or (op == "pin" and not body["pinned"])
        with app.closing(app.db()) as c, clipprivacy.writer(c, truncate=may_remove, compact=False):
            # Serialize against capture, retention, and removal; recheck after any writer wait.
            c.execute("BEGIN IMMEDIATE")
            if not current():
                return h._json(locked, 423)
            if cid is not None and op not in ("delete", "pin"):
                cid = clipstore.canonical_id(c, cid)
            if op == "clear":  # an erasure request: permanent, and it empties clips from Recently deleted too
                result = {"deleted": clipstore.clear(c, body.get("keep_pinned", False))}
                c.execute("DELETE FROM recently_deleted WHERE kind='clip'")
            elif op == "delete":  # one clip: kept in Recently deleted for 7 days
                if not recentlydeleted.trash_clip(c, cid, app.encrypt, app.decrypt):
                    raise KeyError(cid)
                result = {"ok": True}
            elif op == "no-snippet":
                clipsuggest.decline(c, cid)
                result = {"ok": True}
            elif op == "manage-pin":
                clipstore.manage_pin(c, cid, body)
                result = {"ok": True}
            elif op == "pin":
                key = clipstore.set_pin(c, cid, body["pinned"])
                result = {"ok": True, "pinned": body["pinned"], "pin_key": key}
            else:
                if op == "copy-ocr":
                    row = c.execute("SELECT image_text FROM clips WHERE id=? AND kind='image'", (cid,)).fetchone()
                    if not row or not row[0]:
                        return h._json({"error": "No recognized text available for this image."}, 404)
                    item = ("text", row[0], None)
                elif op == "copy-result":
                    row = c.execute("SELECT kind FROM clips WHERE id=?", (cid,)).fetchone()
                    if row is None:
                        raise KeyError(cid)
                    if row[0] != "text":
                        return h._json({"error": "AI actions require a text clip."}, 400)
                    item = ("text", text, None)
                else:
                    item = clipstore.entry(c, cid, app.decrypt)
                    if item is None:
                        raise KeyError(cid)
                if not current():
                    return h._json(locked, 423)
                clipboard = app._clipboard_module()
                plain = op == "copy-result" or body.get("plain", False)
                sequence = clipboard.restore_entry_with_sequence(*item, plain=plain, allowed=current)
                if not current():
                    return h._json(locked, 423)
                if type(sequence) is not int or not 0 < sequence <= 0xffffffff:
                    return h._json({"error": "Could not verify the clipboard copy. Try again."}, 503)
                if op == "copy":
                    c.execute("UPDATE clips SET ts=? WHERE id=?", (time.time(), cid))
                result = {"ok": True, "sequence": sequence}
            if may_remove and not clipprivacy._native_fts_erasure():
                c.execute("INSERT INTO clips_fts(clips_fts) VALUES('optimize')")
            c.execute("PRAGMA busy_timeout=0")
            if not current():
                c.rollback()
                return h._json(locked, 423)
            c.commit()
        return h._json(result) if current() else h._json(locked, 423)
    except clipstore.PinConflict as exc:
        return h._json({"error": str(exc)}, 409)
    except KeyError:
        return h._json({"error": "Clipboard item not found."}, 404)
    except (ValueError, UnicodeError, RecursionError):
        return h._json({"error": "Invalid clipboard request."}, 400)
    except (OSError, *capydb.errors()):
        return h._json({"error": "Clipboard storage is unavailable."}, 503)


def _stack(h, method, u, grant, current, locked):
    """GET /api/clips/stack: the queued ids. POST it {"ids": [...]} to replace them. POST /api/clips/stack/next
    takes the next id off the front ({"id": null} when empty); the caller then copies it with /api/clips/<id>/copy."""
    if method == "GET":
        if u.path != "/api/clips/stack":
            return h._json({"error": "Unknown clipboard route."}, 404)
        result = {"ids": clipstack.get(grant)}
    else:
        length = int(h.headers.get("Content-Length") or 0)
        if h.headers.get("Transfer-Encoding") or not 0 <= length <= 4096:
            return h._deny_post(413, b"Invalid clipboard request size", "text/plain")
        raw = h.rfile.read(length)
        body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise ValueError
        if u.path.endswith("/next"):
            if body:
                raise ValueError
            cid, remaining = clipstack.pop(grant)
            result = {"id": cid, "remaining": remaining}
        else:
            if set(body) != {"ids"}:
                raise ValueError
            result = {"ids": clipstack.put(grant, body["ids"])}
    return h._json(result) if current() else h._json(locked, 423)
