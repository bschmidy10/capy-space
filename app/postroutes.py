"""POST routes for the hub: lock, archives, attachments, search and chat, images and the photo editor, helpers.

The app-control, chat and meeting routes it hands on to live in controlroutes, chatroutes and meetingroutes.

Moved out of myrecall.make_handler. `h` is the request handler, `env` holds the handler's state (cfg, embedder,
utilities…) and `app` reads myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
import answeractions
import attachments
import capydb
import capyplatform
import capyutilities
import chatarchive
import chatroutes
import clipstore
import controlroutes
import devicechecks
import editsessions
import history as historydb
import http.server
import io
import json
import meetingroutes
import moment
import organizeroutes
import promiseroutes
import recentlydeleted
import os
import re
import secrets
import shieldpolicy
import subprocess
import sys
import threading
import time
import trashroutes
import trustedlocal
import urllib.error
import urllib.parse
import urllib.request



def _drain(h):
    """Read the small body a route ignores before it answers. Windows resets a connection closed with unread data,
    and the reset can reach the client before the reply."""
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = -1
    if 0 < n <= 4096:
        h.rfile.read(n)
    elif n:
        h.close_connection = True

def post(h, c, u, env, app):
    if u.path.startswith("/api/device-checks/"):
        if not env.utilities["unlocked"]():
            return h._deny_post(423, b'{"state":"locked"}', "application/json")
        origin = h.headers.get("Origin")
        if origin is not None and origin != "http://" + h.headers.get("Host", ""):
            return h._deny_post(403, b'{"state":"invalid"}', "application/json")
        return devicechecks.handle_post(h, u.path.removeprefix("/api/device-checks/"), env.device_checks)
    if u.path.startswith("/api/utilities/"):
        return capyutilities.handle(h, u.path, env.utilities)
    if u.path.startswith("/api/filefix/"):  # quick file fixes: reads its own bounded body
        import filefix
        return filefix.handle(h, u.path, env.utilities)
    if u.path == "/api/unlock":  # shows the Windows Hello prompt and waits for it
        _drain(h)
        return h._json(app.LOCK.unlock(env.cfg))
    if u.path == "/api/lock":
        _drain(h)
        app.LOCK.lock()
        if env.selections:
            env.selections.discard()
        if getattr(env, "pages", None):
            env.pages.discard()  # pages from the browser extension
        __import__("screenctx").revoke_sources()
        return h._json({"locked": app.LOCK.required(env.cfg)})
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        h.close_connection = True
        return h._json({"error": "Invalid content length."}, 400)
    if n < 0 or h.headers.get("Transfer-Encoding"):
        return h._deny_post(400, b'{"error":"Expected a fixed content length."}', "application/json")
    if u.path.startswith("/api/browser-extension/"):  # Settings > Browser extension: its key
        import browserpages
        if n > 1024:
            return h._deny_post(413, b'{"error":"Send no parameters."}', "application/json")
        h.rfile.read(n)
        if not env.utilities["unlocked"]():
            return h._json({"locked": True, "error": "Unlock Capy to change the browser extension."}, 423)
        try:
            return h._json(browserpages.manage(u.path.removeprefix("/api/browser-extension/"),
                                               {"port": env.cfg.get("web_port", 18200)}))
        except LookupError as exc:
            return h._json({"error": str(exc)}, 404)
    if u.path == "/api/attachments/discard-page":
        if h.headers.get_content_type() != "application/json" or not 0 < n <= 100:
            return h._deny_post(413, b'{"error":"Expected a page id."}', "application/json")
        try:
            body = json.loads(h.rfile.read(n))
        except (UnicodeError, ValueError, RecursionError):
            body = None
        page_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(page_id, str) or not re.fullmatch(r"[0-9a-f]{32}", page_id):
            return h._json({"error": "Invalid page id."}, 400)
        if getattr(env, "pages", None):
            env.pages.discard(page_id)
        return h._json({"ok": True})
    if u.path == "/api/chat-archive":
        if h.headers.get_content_type() != "application/json" or not 0 < n <= chatarchive.MAX_REQUEST:
            return h._deny_post(413, b'{"error":"Choose a smaller conversation."}', "application/json")
        try:
            action = json.loads(h.rfile.read(n))
            if not isinstance(action, dict):
                raise ValueError()
        except (UnicodeError, ValueError, RecursionError):
            return h._json({"error": "Invalid saved chat request."}, 400)
        return h._archive(None, action)
    if u.path == "/api/workspaces":
        if not 0 < n <= 4096 or h.headers.get_content_type() != "application/json":
            return h._deny_post(400, b'{"error":"Invalid workspace request."}', "application/json")
        try:
            body = json.loads(h.rfile.read(n))
        except (ValueError, UnicodeError, RecursionError):
            body = None
        return h._workspaces(body) if isinstance(body, dict) else h._json({"error": "Invalid workspace request."}, 400)
    if u.path in ("/api/native/selection", "/api/attachments/discard-selection"):
        native = u.path.startswith("/api/native/")
        if not env.selections or (native and not h._native_shell()):
            return h._deny_post(403, b'{"error":"Use the macOS app."}', "application/json")
        if h.headers.get_content_type() != "application/json" or not 0 < n <= (100_000 if native else 100):
            return h._deny_post(413, b'{"error":"Selection size is outside the limit."}', "application/json")
        try:
            body = json.loads(h.rfile.read(n))
            if native:
                before = env.utilities["grant_id"]()
                if not before:
                    return h._json({"error": "Unlock Capy, then use Services again."}, 423)
                receipt = env.selections.add(body, before)
                if env.utilities["grant_id"]() != before:
                    env.selections.discard(receipt["id"])
                    return h._json({"error": "Unlock Capy, then use Services again."}, 423)
                return h._json(receipt)
            selection_id = body.get("id") if isinstance(body, dict) else None
            if not isinstance(selection_id, str) or not re.fullmatch(r"[0-9a-f]{32}", selection_id):
                raise ValueError()
            env.selections.discard(selection_id)
            return h._json({"ok": True})
        except (OSError, ValueError, RecursionError):
            return h._json({"error": "Choose supported text or up to four local files under 8 MB each."}, 400)
    if u.path in ("/api/attachments/ask", "/api/attachments/compare"):
        return attachments.handle_post(h, n, grant_id=env.utilities["grant_id"], data=app.DATA, frames=app.FRAMES, compare=u.path.endswith("/compare"),
            selections=env.selections, pages=getattr(env, "pages", None), history=app.db, decrypt=app.decrypt, chat=lambda messages, current: trustedlocal.chat(
                env.cfg, app.ROOT, app.ensure_llm, lambda: app._llm_proc, current, messages, max_tokens=600))
    frame_question = re.fullmatch(r"/api/frame/([0-9]{1,19})/question", u.path)
    if frame_question:
        if h.headers.get_content_type() != "application/json":
            return h._deny_post(415, b'{"error":"Expected JSON."}', "application/json")
        if h.headers.get("Transfer-Encoding") or not 0 < n <= 16384:
            return h._deny_post(413, b'{"error":"Question size is outside the allowed range."}', "application/json")
        try:
            request = json.loads(h.rfile.read(n))
        except (UnicodeError, ValueError, RecursionError):
            return h._json({"error": "Invalid question."}, 400)
        fid = int(frame_question[1])
        if fid > (1 << 63) - 1:
            return h._json({"error": "Snapshot not found."}, 404)
        if not moment.SLOT.acquire(blocking=False):
            return h._json({"error": "Capy is answering another snapshot question. Try again shortly."}, 429)
        try:
            with historydb.grant(env.utilities["grant_id"]), app.closing(app.db()) as history:
                result = moment.answer(history, fid, request, grant_id=env.utilities["grant_id"],
                    load_image=lambda path: moment.snapshot_image(app.FRAMES, path, app.decrypt),
                    chat=lambda messages, current: trustedlocal.chat(env.cfg, app.ROOT, app.ensure_llm, lambda: app._llm_proc,
                                                                   current, messages, 300,
                                                                   response_schema=moment.REPLY_SCHEMA))
                return h._json(result)
        except (moment.MomentLocked, historydb.Locked):
            return h._json({"locked": True, "error": "Unlock History and ask again."}, 423)
        except moment.MomentGone:
            return h._json({"error": "This snapshot is no longer available."}, 404)
        except moment.MomentChanged:
            return h._json({"error": "This moment changed. Select the snapshot again."}, 409)
        except moment.InvalidQuestion:
            return h._json({"error": "Enter a question of up to 1,800 characters for this snapshot."}, 400)
        except (ValueError, OSError, RuntimeError, KeyError, IndexError, TypeError, *capydb.errors(), http.client.HTTPException):
            return h._json({"error": "The saved evidence or Capy’s local model is unavailable."}, 503)
        finally:
            moment.SLOT.release()
    if u.path.startswith("/api/active-overlay/"):
        if not 0 <= n <= 16384:
            return h._deny_post(413, b"Request too large", "text/plain")
        try:
            request = json.loads(h.rfile.read(n) if n else b"{}")
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON object.")
            response, code = app.active_overlay_request(u.path.removeprefix("/api/active-overlay/"), request, env.cfg, env.embedder, env.stop, env.utilities["grant_id"])
            return h._json(response, code)
        except (ValueError, UnicodeError):
            return h._json({"error": "Invalid companion request."}, 400)
        except PermissionError:
            return h._json({"error": "This window is private or no longer available."}, 403)
        except Exception:
            return h._json({"error": "The companion could not complete this request."}, 503)
    if u.path.startswith("/api/edit"):  # photo editor: raw image / mask bytes or small JSON
        if n > 80_000_000:
            return h._json({"error": "file too large"}, 400)
        raw = h.rfile.read(n) if n else b""
        qs = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/api/edit/load":
                try:
                    with app.Image.open(io.BytesIO(raw)) as im:
                        sess = app.EditSession(im, urllib.parse.unquote(qs.get("name", ["image"])[0]))
                except OSError as exc:
                    raise ValueError("This image is unreadable or incomplete. Choose another copy.") from exc
                sid = secrets.token_hex(8)
                with editsessions._edit_sessions_lock:
                    if len(editsessions.EDITS) >= 5:
                        for key, old in sorted(editsessions.EDITS.items(), key=lambda item: item[1].touched):
                            if old.lock.acquire(blocking=False):
                                try:
                                    del editsessions.EDITS[key]
                                finally:
                                    old.lock.release()
                                break
                        else:
                            raise ValueError("All photo editors are busy. Try again when an edit finishes.")
                    editsessions.EDITS[sid] = sess
                result = {"id": sid, **sess.state()}
                import imagegen
                import photoedit
                import upscale
                result["actions"] = photoedit.available_actions()
                engines = imagegen.engines()
                if engines["best"] or engines["light"]:
                    result["actions"].append("restyle")
                result["upscale_modes"] = upscale.available_modes()
                return h._json(result)
            m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/(select|erase|removebg|blur|undo|reset|restore|restyle|adopt|upscale)", u.path)
            if m:
                return h._json(app.edit_action(m.group(1), m.group(2), raw, qs))
            return h._send(404, b"not found", "text/plain")
        except (app.UnidentifiedImageError, app.Image.DecompressionBombError):
            return h._json({"error": "Choose a readable image within the supported size."}, 400)
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
        except Exception as e:
            app.log.exception("edit")
            return h._json({"error": str(e)}, 500)
    if u.path == "/api/upscale":  # raw image bytes, not JSON
        if not 0 < n <= 60_000_000:
            return h._json({"error": "image must be under 60 MB"}, 400)
        raw = h.rfile.read(n)
        qs = urllib.parse.parse_qs(u.query)
        try:
            return h._json(app.do_upscale(raw, 2 if qs.get("scale", ["4"])[0] == "2" else 4,
                                         "fast" if qs.get("mode", [""])[0] == "fast" else "quality"))
        except (app.UnidentifiedImageError, app.Image.DecompressionBombError):
            return h._json({"error": "Choose a readable image within the supported size."}, 400)
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
        except Exception as e:
            app.log.exception("upscale")
            return h._json({"error": str(e)}, 500)
    if u.path in ("/api/shots/save", "/api/shots/stitch"):  # Capy Screenshot: raw PNG bytes, not JSON
        return shot_post(h, u, n, env, app)
    if n > app.MAX_JSON_REQUEST:
        return h._deny_post(413, b'{"error":"Request body is too large."}', "application/json")
    try:
        body = json.loads(h.rfile.read(n)) if n else {}
        if not isinstance(body, dict):
            raise ValueError("Expected an object")
    except (UnicodeError, ValueError, RecursionError):
        return h._json({"error": "Expected a valid JSON object."}, 400)
    try:
        if u.path == "/api/open-source-link":
            url = body.get("url")
            if (set(body) != {"url"} or type(url) is not str or len(url) > 4096
                    or re.search(r"[\x00-\x20\\\x7f]", url)):
                return h._json({"error": "Invalid source link."}, 400)
            link = urllib.parse.urlsplit(url)
            if link.scheme not in ("http", "https") or not link.hostname or link.username is not None or link.password is not None:
                return h._json({"error": "Unsupported source link."}, 400)
            if shieldpolicy.enabled():
                return h._json({"error": "Shield blocks opening this external source while protection is on."}, 403)
            with shieldpolicy.unprotected_operation():
                capyplatform.open_path(url)
            return h._json({"ok": True})
        if u.path == "/api/launcher/used":  # the mini bar ran an item: rank it higher next time
            import launcher
            launcher.instance(app.DATA).usage.record(str(body.get("id") or "")[:1024])
            return h._json({"ok": True})
        if u.path == "/api/pause":
            env.state.set("paused", True)
            return h._json({"paused": True})
        if u.path == "/api/resume":
            if env.cfg.get("config_recovery_required"):
                return h._json({"error": "Restore your Capy settings and restart before resuming history."}, 409)
            if sys.platform == "darwin" and not app.capture_available():
                return h._json({"error": "Allow Screen Recording in Mac privacy settings first."}, 409)
            env.state.set("paused", False)
            return h._json({"paused": False})
        if u.path == "/api/ask":
            try:
                with historydb.grant(env.utilities["grant_id"]), app.closing(app.db()) as history:
                    return h._json(app.ask(history, env.cfg, env.embedder, str(body.get("q", ""))[:500]))
            except historydb.Locked:
                return h._json({"locked": True}, 423)
        m_clip = re.fullmatch(r"/api/clips/([0-9]+)/action", u.path)
        if m_clip or u.path == "/api/life/answer":
            if m_clip:
                if not h._clip_current():
                    return h._json({"locked": True}, 423)
                cid = clipstore.canonical_id(c, int(m_clip[1]))
                row = c.execute("SELECT text FROM clips WHERE id=? AND kind='text'", (cid,)).fetchone()
                act = str(body.get("action", ""))
                if not row or act not in app.CLIP_ACTIONS:
                    return h._json({"error": "unknown clip or action"}, 400)
                instr = app.CLIP_ACTIONS[act].format(lang=str(body.get("lang") or "English")[:30])
                system, msgs = ("You transform text the user copied. Follow the instruction exactly.",
                                [{"role": "user", "content": f"{instr}\n\n---\n{row['text']}"}])
            else:
                q = str(body.get("q", "")).strip()[:500]
                grant = env.utilities["grant_id"]()
                if grant is None:
                    return h._json({"locked": True}, 423)
                with historydb.grant(env.utilities["grant_id"], expected=grant), app.closing(app.db()) as history:
                    src = app.cached_life_sources(history, q, grant)
                    if src is None:
                        src = app.life_sources(history, env.embedder, q)
                if not src:
                    system, msgs = None, None
                else:
                    system, msgs = app.life_prompt(q, src), [{"role": "user", "content": q}]
            current = h._clip_current if m_clip else lambda: env.utilities["grant_id"]() == grant
            if not current():
                return h._json({"locked": True}, 423)
            h.send_response(200)
            h.send_header("Content-Type", "text/plain; charset=utf-8")
            h.send_header("Cache-Control", "no-store")
            h.end_headers()

            def write(t):
                if not current():
                    raise PermissionError("Clipboard session ended.")
                h.wfile.write(t.encode("utf-8"))
                h.wfile.flush()
            if msgs is None:
                write("I couldn't find anything about that in your screen history, files, meetings or clipboard.")
                return
            try:
                app.stream_chat(env.cfg, msgs, write, system=system, limit=24000)
            except PermissionError:
                return
            except Exception as e:
                write(f"\n[error: {e}]")
            return
        if u.path == "/api/tts":  # natural voice: a WAV of the text (the hub plays it)
            import tts
            if not tts.available():
                return h._json({"error": "natural voice not installed"}, 404)
            wav = tts.wav_bytes(str(body.get("text", ""))[:600], str(body.get("voice") or env.cfg.get("voice_name") or "af_heart"))
            return h._send(200, wav, "audio/wav")
        routed = trashroutes.post(h, u, body, env, app)
        if routed is not trashroutes.NOT_HANDLED:
            return routed
        routed = controlroutes.post(h, c, u, body, env, app)
        if routed is not controlroutes.NOT_HANDLED:
            return routed
        routed = chatroutes.post(h, c, u, body, env, app)
        if routed is not chatroutes.NOT_HANDLED:
            return routed
        routed = meetingroutes.post(h, c, u, body, env, app)
        if routed is not meetingroutes.NOT_HANDLED:
            return routed
        routed = promiseroutes.post(h, u, body, env, app)
        if routed is not promiseroutes.NOT_HANDLED:
            return routed
        routed = organizeroutes.post(h, u, body, env, app)
        if routed is not organizeroutes.NOT_HANDLED:
            return routed
        routed = answeractions.post(h, u, body, env, app)
        if routed is not answeractions.NOT_HANDLED:
            return routed
        if u.path in ("/api/captions/start", "/api/captions/stop") and sys.platform == "darwin":
            if u.path.endswith("start") and not env.cfg.get("livecaptions", True):
                return h._json({"error": "Live Captions are turned off in Preferences."}, 409)
            service = app.mac_captions(env.cfg)
            return h._json(service.start() if u.path.endswith("start") else service.stop())
        if u.path == "/api/selfcheck/run":
            threading.Thread(target=app.SELFCHECK.run, args=(env.cfg, env.embedder, app.selfcheck_ctx()), daemon=True).start()
            return h._json({"started": True})
        if u.path == "/api/clicktodo/state":  # the Mac overlay, as it opens: may it hand things to other apps?
            return h._json({"shield": shieldpolicy.enabled(), "langs": __import__("clickactions").LANGS})
        if u.path == "/api/clicktodo/action":  # the Mac overlay's AI actions (Windows runs them in clicktodo.py)
            return app.clicktodo_action(h, env.cfg, body)
        if u.path == "/api/hub/trigger":
            what = str(body.get("what"))
            if what == "clicktodo" and sys.platform == "darwin":
                import hubmac
                return h._json({"ok": env.cfg.get("clicktodo", True) and hubmac.overlay_cmd("clicktodo")})
            if what in ("screenshot", "scrollshot"):  # Capy Screenshot, from the Tools page or the launcher
                if not env.cfg.get("screenshots", True):
                    return h._json({"ok": False, "error": "Screenshots are turned off in Settings."}, 409)
                if sys.platform == "darwin":
                    import hubmac
                    return h._json({"ok": hubmac.overlay_cmd(what)})
                return h._json({"ok": app.trigger_helper("clicktodo", what)})
            ok = (app.trigger_helper("clicktodo", "clicktodo") if what == "clicktodo" else
                  app.trigger_helper("livecaptions", "toggle") if what == "captions" else False)
            return h._json({"ok": ok})
        if u.path == "/api/llm/prepare":  # the panel opened or the ask box got focus: load the chat model now
            return h._json({"started": app.prepare_llm(env.cfg)})
        if u.path == "/api/context/prefetch":  # the panel opened: read the window underneath ahead of a question
            return h._json({"started": app.prefetch_window(env.cfg)})
        if u.path == "/api/windows/layouts":
            return h._json(app.window_layouts_action(env.cfg, body))
        if u.path == "/api/toolbox":
            return h._json(app.toolbox_save(env.cfg, body))
        if u.path == "/api/toolbox/import":
            result = app.toolbox_import(env.cfg, body)
            return h._json(result, 400 if "error" in result else 200)
        if u.path.startswith("/api/toolbox/"):
            import toolbox
            match = re.fullmatch(r"/api/toolbox/([a-z][a-z0-9_-]{0,31})/open", u.path)
            if not match:
                return h._json({"error": "Unknown Toolbox route."}, 404)
            action = str(body.get("action") or body.get("shortcut") or "open")[:64]
            result = toolbox.open_tool(env.cfg, match[1], action)
            return h._json(result, 200 if result.get("ok") else 404 if result.get("error") == "Unknown tool." else 409)
        if u.path == "/api/hub/prefs":
            return h._json(app.save_mac_prefs(env.cfg, body) if sys.platform == "darwin" else app.save_prefs(env.cfg, body))
        if u.path == "/api/create":
            import imagegen
            try:
                return h._json(imagegen.start_job(
                    str(body.get("prompt", "")), str(body.get("engine", "auto")), str(body.get("style", "none")),
                    str(body.get("negative", "")), body.get("steps"), float(body.get("guidance", 7.5)),
                    int(body.get("seed", -1)), int(body.get("count", 1)), int(body.get("size", 1024)),
                    preview=body.get("preview") is True, on_ac=body.get("on_ac") is True))
            except ValueError as e:
                return h._json({"error": str(e)}, 400)
        if u.path == "/api/create/cancel":
            import imagegen
            job = imagegen.cancel(str(body.get("id", "")))
            if job is None:
                return h._json({"error": "Image job not found."}, 404)
            return h._json({"ok": True, "status": job["status"]})
        if u.path == "/api/create/enhance":
            return h._json({"prompt": app.enhance_prompt(env.cfg, str(body.get("prompt", ""))[:400])})
        if u.path == "/api/create/reveal":
            import imagegen
            p = imagegen.OUT_DIR / os.path.basename(str(body.get("name", "")))
            if p.is_file():
                capyplatform.reveal(str(p))
            return h._json({"ok": p.is_file()})
        if u.path == "/api/screenshots/open":
            import screenshots
            path = screenshots.path_of(int(body.get("id", 0))) if screenshots.enabled(env.cfg) else None
            if path and shieldpolicy.enabled():
                if not body.get("reveal"):
                    return h._json({"error": "Shield keeps the file inside Capy. Use Show in folder to locate a local file."}, 403)
                shieldpolicy.require_local_path(path)
            if not path or not os.path.exists(path):
                return h._json({"error": "This screenshot was moved or deleted."}, 404)
            (capyplatform.reveal if body.get("reveal") else capyplatform.open_path)(path)
            return h._json({"ok": True})
        if u.path == "/api/files/open":
            fc = app.files_db()
            try:
                r = fc.execute("SELECT path,mtime FROM files WHERE id=?", (int(body.get("id", 0)),)).fetchone()
            finally:
                fc.close()
            if r and "mtime" in body:
                try:
                    file = app.Path(r["path"])
                    shieldpolicy.require_local_storage_path(file)
                    if file.stat().st_mtime != r["mtime"] or body["mtime"] != r["mtime"]:
                        raise ValueError
                except (OSError, ValueError):
                    return h._json({"error": "This file has changed since the passage was indexed."}, 409)
            if r and shieldpolicy.enabled():
                if not body.get("reveal"):
                    return h._json({"error": "Shield keeps the file inside Capy. Use Show in folder to locate a local file."}, 403)
                shieldpolicy.require_local_path(r["path"])
            if not r or not os.path.exists(r["path"]):
                return h._json({"error": "file not found"}, 404)
            page = int(body.get("page") or 0)
            if body.get("reveal"):
                capyplatform.reveal(r["path"])
            elif page > 0 and r["path"].lower().endswith(".pdf"):
                import hubwin  # Edge's PDF viewer can jump to a page (the default app can't be told to)
                uri = app.Path(r["path"]).as_uri() + f"#page={page}"
                if hubwin.EDGE:
                    subprocess.Popen([str(hubwin.EDGE), uri])
                else:
                    capyplatform.open_path(r["path"])
            else:
                capyplatform.open_path(r["path"])
            return h._json({"ok": True})
        if u.path == "/api/delete":
            if "id" in body:  # one moment: kept in Recently deleted for 7 days
                with app.closing(app.db()) as history:
                    return h._json({"deleted": recentlydeleted.trash_frame(history, int(body["id"]), app.encrypt,
                                                                           invalidate=app.VEC.invalidate)})
            if "minutes" in body:  # an erasure request: permanent, including moments from then already in the bin
                since = time.time() - float(body["minutes"]) * 60
                with app.closing(app.db()) as history:
                    deleted = app.delete_frames(history, "ts >= ?", (since,))
                    recentlydeleted._purge_rows(history, app.FRAMES, "kind='moment' AND item_ts>=?", (since,))
                    return h._json({"deleted": deleted})
            return h._json({"error": "id or minutes required"}, 400)
        return h._send(404, b"not found", "text/plain")
    except historydb.Locked:
        return h._json({"locked": True}, 423)
    except PermissionError:
        return h._json({"error": "This operation was denied. Check Shield and local access."}, 403)
    except Exception as e:
        app.log.exception("POST %s", u.path)
        return h._json({"error": str(e)}, 500)


def shot_post(h, u, n, env, app):
    """Capy Screenshot's hub routes (app/shots.py holds the image work).

    /api/shots/save?source=region  body: the finished PNG. Saves it to the Screenshots folder and records it in
        clipboard history, then skips the clipboard change the caller makes next so the shot isn't listed twice.
    /api/shots/stitch               body: shots.pack_frames(...). Joins scrolling-capture frames into one PNG.
    """
    import shots
    if h.headers.get("Origin") is not None:
        return h._deny_post(403, b'{"error":"Use the screenshot tool."}', "application/json")
    if not env.cfg.get("screenshots", True):
        return h._deny_post(409, b'{"error":"Screenshots are turned off in Settings."}', "application/json")
    if not 0 < n <= shots.MAX_UPLOAD:
        return h._deny_post(413, b'{"error":"Choose a smaller screenshot."}', "application/json")
    raw = h.rfile.read(n)
    try:
        if u.path == "/api/shots/stitch":
            result = shots.stitch(shots.unpack_frames(raw))
            return h._send(200, shots.png_bytes(result.image), "image/png",
                           {"X-Capy-Frames-Used": str(result.used), "X-Capy-Frames-Skipped": str(result.skipped)})
        image = shots.open_png(raw)
        source = urllib.parse.parse_qs(u.query).get("source", ["region"])[0]
        source = source if source in shots.SOURCES else "region"
        now = time.time()
        path = shots.save(raw, env.cfg, source, now)
        clip = None
        if env.cfg.get("clipboard_history", True) and env.cfg.get("screenshot_history", True):
            with app.closing(app.db()) as c:
                clip = clipstore.record(c, "image", shots.history_label(image), raw, now, "Capy Screenshot", None,
                                        app.encrypt)
            env.state.skip_next_clip()
        return h._json({"ok": True, "path": str(path) if path else None, "clip": clip, "shield": shieldpolicy.enabled(),
                        "size": [image.width, image.height]})
    except (ValueError, app.UnidentifiedImageError, app.Image.DecompressionBombError) as exc:
        return h._json({"error": str(exc) or "Choose a readable PNG."}, 400)
    except OSError as exc:
        app.log.warning("screenshot save: %s", exc)
        return h._json({"error": "Couldn’t save the screenshot. Check the Screenshots folder in Settings."}, 500)
