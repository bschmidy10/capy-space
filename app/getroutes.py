"""GET routes for the hub: timeline, history, frames, files, web cards, status, the photo editor and static assets.

Moved out of myrecall.make_handler. `h` is the request handler, `env` holds the handler's state (cfg, embedder,
utilities…) and `app` reads myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
import capyplatform
import capyutilities
import clipstore
import datetime
import editsessions
import history as historydb
import json
import math
import meetings
import os
import power
import re
import secrets
import shieldpolicy
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _moment(qs, key):
    raw = qs.get(key, [""])[0]
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or not 0 <= value < 1e11:
        raise ValueError("Choose valid History dates.")
    return value


def history_filter(qs, now=None):
    """The History filter in a query string: app, website and time range. Unset parts are None.
    `days` (1, 7 or 30) is a period ending now; `since`/`until` are a custom range in epoch seconds."""
    app_name = qs.get("app", [""])[0].strip()[:120] or None
    raw_site = qs.get("site", [""])[0].strip()
    site = historydb.site_key(raw_site) if raw_site else None
    if raw_site and not site:
        raise ValueError("Enter a website like example.com.")
    days = qs.get("days", ["0"])[0]
    if days not in ("0", "1", "7", "30"):
        raise ValueError("Choose a valid history period.")
    since, until = _moment(qs, "since"), _moment(qs, "until")
    if since is None and days != "0":
        since = (time.time() if now is None else now) - int(days) * 86400
    if since is not None and until is not None and until <= since:
        raise ValueError("The end date must be after the start date.")
    return {"since": since, "until": until, "app": app_name, "site": site}


def get(h, c, u, qs, env, app):
    try:
        if u.path == "/api/hub/launch-code":
            import launchcodes
            return h._json({"code": launchcodes.mint()})
        if u.path == "/api/activity/follow":
            return h._json({"games": env.cfg.get("activity_games") or [], "available": sys.platform == "darwin"})
        if u.path == "/api/context/window":
            if env.cfg.get("config_recovery_required"):
                return h._json({"reason": "Restore Capy’s privacy settings before using a window."})
            if not app.CAPTURE_OS or not env.cfg.get("screen_aware"):
                return h._json({"reason": "Window context is off. You can enable it in Privacy settings."})
            if sys.platform == "darwin" and not app.capture_available():
                return h._json({"reason": "Allow Screen Recording in Mac privacy settings and reopen Capy.",
                                   "permission": "screen"})
            grant = app.LOCK.grant_id(env.cfg)
            if grant is None:
                return h._json({"reason": "Unlock Capy to choose a window.", "locked": True})
            import screenctx
            result = screenctx.source_preview(env.cfg, app.excluded, grant=grant)
            if app.LOCK.grant_id(env.cfg) != grant:
                return h._json({"reason": "Unlock Capy to choose a window.", "locked": True})
            return h._json(result)
        if u.path == "/":
            cookie = {"Set-Cookie": f"myrecall={env.token}; HttpOnly; SameSite=Strict; Path=/"}
            # Keep other fields byte-for-byte. Browsers carry the fragment across the redirect.
            fields = u.query.split("&")
            kept = [field for field in fields if urllib.parse.unquote_plus(field.partition("=")[0]) not in ("t", "c")]
            if len(kept) != len(fields):
                query = "&".join(kept)
                location = "/?" + query if query else "/"
                return h._send(303, b"", extra={**cookie, "Location": location})
            body = (app.WEB_DIR / "index.html").read_bytes()
            return h._send(200, body, "text/html; charset=utf-8",
                              {**cookie,
                               "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; "
                               "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; "
                               "base-uri 'none'; frame-ancestors 'none'"})
        if u.path.startswith(("/api/keepawake", "/api/appcleaner/")):  # toolbox: keep awake, app uninstaller
            import toolboxroutes
            routed = toolboxroutes.get(h, u, qs, env, app)
            if routed is not toolboxroutes.NOT_HANDLED:
                return routed
        if u.path == "/api/power":  # power modes + live battery numbers
            import powermodes
            return h._json(powermodes.describe() | {"npu_running": (app._llm_power[0] or "").rstrip("?") or None,
                                                       "engine": app._llm_engine[0]})
        if u.path == "/api/briefing":  # the morning briefing (yesterday + reminders only while unlocked)
            import briefing
            return h._json(briefing.build(env.cfg, app.briefing_ctx(env.cfg), intro=qs.get("intro", ["1"])[0] == "1"))
        if u.path.startswith(("/api/projects", "/api/people", "/api/recap")):  # Projects, People, Day in review
            import organizeroutes
            routed = organizeroutes.get(h, u, qs, env, app)
            if routed is not organizeroutes.NOT_HANDLED:
                return routed
        if u.path == "/api/promises":  # "I'll send the deck Friday": promises from meetings and the screen
            import promiseroutes
            return promiseroutes.get(h, u, env, app)
        if u.path == "/api/memory":  # Capy's memory (locked with the rest of your personal data)
            import capymem
            return h._json(capymem.public())
        if u.path == "/api/sim/status":  # self-improvement: harness version, rounds, the SIM record, your reports
            import sim
            result = sim.status(env.cfg, {"locked": lambda: app.LOCK.locked(env.cfg)})
            if app.LOCK.locked(env.cfg) or result.get("locked"):
                return h._json({"locked": True, "error": "Capy Space is locked"}, 423)
            return h._json(result)
        if u.path == "/api/web/live":  # live score cards refresh themselves with this
            import websearch
            qs = urllib.parse.parse_qs(u.query)
            ids = [x for x in (qs.get("ids", [""])[0]).split(",") if x][:20]
            try:
                return h._json({"games": websearch.live_games(qs.get("league", [""])[0], ids)})
            except Exception as e:
                return h._json({"error": str(e)}, 502)
        if u.path == "/api/web/img":  # team logos, fetched once and kept locally (the page never talks to ESPN)
            import hashlib
            src = urllib.parse.parse_qs(u.query).get("u", [""])[0]
            if urllib.parse.urlparse(src).netloc not in ("a.espncdn.com", "secure.espncdn.com") or not src.startswith("https://"):
                return h._send(404, b"", "text/plain")
            p = app.DATA / "webimg" / (hashlib.sha256(src.encode()).hexdigest()[:24] + ".png")
            if not p.exists():
                import websearch
                r = websearch._S.get(src, timeout=5)
                if r.status_code != 200 or not r.headers.get("Content-Type", "").startswith("image/"):
                    return h._send(404, b"", "text/plain")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(r.content[:400_000])
            return h._send(200, p.read_bytes(), "image/png", {"Cache-Control": "max-age=604800"})
        if u.path == "/api/shield/status":
            return h._json(shieldpolicy.status())
        if u.path == "/api/captions/state" and sys.platform == "darwin":
            return h._json(app.mac_captions(env.cfg).state())
        if u.path == "/api/status":
            with app.closing(app.db()) as history:
                n, oldest, newest, pending = historydb.rows(history, "stats")[0]
            size = app.frame_storage_bytes(app.FRAMES)
            ui_version = int(max(f.stat().st_mtime for f in app.WEB_DIR.glob("*")))
            _, _, transparency_enabled = app.windows_appearance()
            return h._json({**app.screen_history_status(env.cfg, env.state, newest), "frames": n, "oldest": oldest, "newest": newest,
                               "startup_fingerprint": app.STARTUP_FINGERPRINT, "native_files_at_startup": app.STARTUP_NATIVE_FILES,
                               "policy_fingerprint": app.policy_fingerprint(env.cfg),
                               "ui_version": ui_version, "platform": capyplatform.current().name, "meeting": meetings.REC.status(), "power": power.describe(env.cfg),
                               "quiet": app.quiet(env.cfg), "dnd": bool(env.cfg.get("dnd")), "theme": env.cfg.get("theme", "auto"),
                               "density": env.cfg.get("density", "comfortable"), "text_size": env.cfg.get("text_size", "standard"),
                               "transparency_reduced": not transparency_enabled, "hub_style": env.cfg.get("hub_style", "overlay"),
                               "selfcheck": app.selfcheck_summary(), "nudges": list(__import__("briefing").NUDGES),
                               "lock": app.LOCK.status(env.cfg), "shield": shieldpolicy.status(),
                               "pending_embeddings": pending, "disk_mb": round(size / 1e6, 1),
                               "review_model_available": app.review_model_available(),
                               "last_capture": env.state.last_capture, "skip_reason": env.state.last_skip_reason,
                               "retention_days": env.cfg["retention_days"],
                               "llm_running": app._port_open(urllib.parse.urlparse(env.cfg["llm_url"]).port or 80)})
        if u.path == "/api/timeline":
            try:
                before = float(qs.get("before", [time.time() + 1])[0])
                limit = max(0, min(int(qs.get("limit", [60])[0]), 200))
                before_id = int(qs["before_id"][0]) if "before_id" in qs else None
                if not math.isfinite(before) or before_id is not None and not 0 <= before_id < 2**63:
                    raise ValueError
            except (ValueError, OverflowError):
                return h._json({"error": "Invalid timeline cursor."}, 400)
            try:
                narrow = history_filter(qs)
            except ValueError as e:
                return h._json({"error": str(e)}, 400)
            if any(v is not None for v in narrow.values()):
                return h._json(historydb.filtered(c, before, limit=limit, **narrow))
            return h._json(historydb.timeline(c, before, limit, before_id))
        if u.path == "/api/today":  # Ask Capy's Today strip: next meeting, open promises, recent moments
            import today
            return h._json(today.build(c, env.cfg))
        if u.path == "/api/history/apps":
            # App names seen in the last 30 days, most recent first, for the per-app rule picker.
            return h._json([row[0] for row in c.execute(
                "SELECT app FROM frames WHERE ts >= ? AND app != '' GROUP BY app COLLATE NOCASE "
                "ORDER BY MAX(ts) DESC LIMIT 40", [time.time() - 30 * 86400])])
        if u.path == "/api/history/week":
            # Where my time went: active minutes per day, app and website for one Monday-to-Sunday week.
            import timereport
            raw = qs.get("week", [""])[0]
            try:
                day = datetime.date.fromisoformat(raw) if raw else None
                if day is not None and (not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw) or not 2000 <= day.year <= 2100):
                    raise ValueError
            except ValueError:
                return h._json({"error": "Choose a valid week."}, 400)
            return h._json(timereport.week(c, day))
        if u.path == "/api/history/sites":
            # Websites seen in the last 90 days, most recent first, for the History filter suggestions.
            return h._json([row[0] for row in c.execute(
                "SELECT site FROM frames WHERE ts >= ? AND site IS NOT NULL AND site != '' GROUP BY site "
                "ORDER BY MAX(ts) DESC LIMIT 60", [time.time() - 90 * 86400])])
        if u.path == "/api/search":
            q = qs.get("q", [""])[0].strip()
            try:
                narrow = history_filter(qs)
            except ValueError as e:
                return h._json({"error": str(e)}, 400)
            return h._json(app.search(c, env.embedder, q, **narrow) if q else [])
        m = re.fullmatch(r"/api/frame/(\d+)", u.path)
        if m:
            fid = int(m.group(1))
            r = historydb.detail(c, fid) if fid < 2**63 else None
            return h._json(r) if r else h._json({"error": "not found"}, 404)
        m = re.fullmatch(r"/img/(\d+)(_t)?", u.path)
        if m:
            fid = int(m.group(1))
            identity = historydb.identity(c, fid) if fid < 2**63 else None
            if identity is None:
                return h._send(404, b"", "text/plain")
            if "captured_at" in qs:
                try:
                    matches = len(qs["captured_at"]) == 1 and float(qs["captured_at"][0]) == identity[0]
                except (ValueError, OverflowError):
                    matches = False
                if not matches:
                    return h._send(409, b"", "text/plain")
            try:
                image = historydb.raster(app.FRAMES, identity[1], app.decrypt, thumbnail=bool(m.group(2)))
            except FileNotFoundError:
                return h._send(404, b"", "text/plain")
            except historydb.UnsafeFramePath:
                return h._send(409, b"", "text/plain")
            if historydb.identity(c, fid) != identity:
                return h._send(409, b"", "text/plain")
            return h._send(200, image, "image/webp")
        if u.path == "/api/files":
            q = qs.get("q", [""])[0].strip()
            return h._json(app.files_search(env.embedder, q) if q else {"files": [], "images": []})
        if u.path == "/api/files/passages":  # Ask my files, step 1: the sources (shown while the answer streams)
            q = qs.get("q", [""])[0].strip()[:500]
            grant = env.utilities["grant_id"]()
            if grant is None:
                return h._json({"locked": True}, 423)
            ps = app.files_passages(env.embedder, q) if q else []
            if env.utilities["grant_id"]() != grant:
                return h._json({"locked": True}, 423)
            receipt = secrets.token_urlsafe(18)
            with app._passage_lock:
                app._PASSAGES[receipt] = (q, grant, ps)
                while len(app._PASSAGES) > 20:
                    app._PASSAGES.pop(next(iter(app._PASSAGES)))
            return h._json({"passages": ps, "receipt": receipt})
        if u.path == "/api/life/sources":  # Ask my life, step 1: numbered sources from everything
            q = qs.get("q", [""])[0].strip()[:500]
            grant = env.utilities["grant_id"]()
            if grant is None:
                return h._json({"locked": True}, 423)
            src = app.life_sources(c, env.embedder, q) if q else []
            if env.utilities["grant_id"]() != grant:
                return h._json({"locked": True}, 423)
            app.cache_life_sources(q, grant, src)
            return h._json({"sources": src})
        if u.path == "/api/rewind":  # compact index of every snapshot + markers, for the time-travel view
            frames = historydb.rows(c, "rewind")
            clipsr = clipstore.timeline(c)
            mts = [{"id": m["id"], "start": m["started"], "end": m["started"] + (m.get("duration") or 0),
                    "title": m.get("title") or "Meeting"} for m in meetings.all_meetings()]
            return h._json({"frames": frames,
                               "clips": [[r["id"], round(r["ts"], 1), r["app"]] for r in clipsr], "meetings": mts})
        if u.path == "/api/files/similar":  # right-click "Find similar files"
            return h._json(app.files_similar(env.embedder, qs.get("path", [""])[0]))
        if u.path == "/api/files/status":
            p = app.DATA / "fileindex_status.json"
            return h._json(json.loads(p.read_text()) if p.exists() else {"state": "not started"})
        if u.path == "/api/launcher":  # the mini bar as you type: apps, files, math, clipboard, tool commands
            return h._json(launcher_search(qs.get("q", [""])[0], env, app))
        if u.path == "/api/settings/search":
            import settings_agent
            return h._json(settings_agent.search(env.cfg, qs.get("q", [""])[0][:300]))
        if u.path == "/api/health":
            return h._json(app.health(env.cfg))
        if u.path == "/api/backup/status":
            import backup
            folder = app.Path(env.cfg.get("backup_folder") or backup.default_folder())
            shieldpolicy.require_local_path(folder)
            return h._json({"job": {k: v for k, v in backup.JOB.items()}, "folder": str(folder),
                               "backups": backup.list_backups(folder)})
        if u.path == "/api/selfcheck":
            return h._json({"last": app.SELFCHECK.last, "models": app.SELFCHECK.models, "running": app.SELFCHECK.running})
        if u.path == "/api/agent/status":
            import agent
            return h._json(app.agent_status(env.cfg, agent.CURRENT))
        if u.path == "/api/convo/status":
            import convo
            return h._json(app.conversation_status(env.cfg, {**convo.CONVO.status(), "deep_available": app.deep_available(), "wake": app.WAKE.last}))
        if u.path == "/api/voice/status":
            from voice import VOICE
            return h._json(VOICE.status())
        if u.path == "/api/hub/inbox":
            msgs = [m for m in app.HUB_INBOX if time.time() - m["t"] < 60]
            app.HUB_INBOX.clear()
            return h._json(msgs)
        if u.path == "/api/prefs/all":
            return h._json(app.get_prefs(env.cfg))
        if u.path == "/api/privacy/summary":
            import privacyreport
            return h._json(privacyreport.summary(
                env.cfg, root=app.ROOT, paused=bool(env.state.get("paused")),
                capture_available=bool(app.CAPTURE_OS) and app.capture_available(), mac=sys.platform == "darwin"))
        if u.path == "/api/windows/layouts":
            return h._json(app.window_layouts_report(env.cfg))
        if u.path == "/api/toolbox":
            return h._json(app.toolbox_report(env.cfg))
        if u.path == "/api/toolbox/export":  # Settings › Toolbox › Move your setup: one file for another Mac or PC
            import toolboxsetup
            body = json.dumps(app.toolbox_export(env.cfg), ensure_ascii=False, indent=1).encode("utf-8")
            return h._send(200, body, "application/json; charset=utf-8",
                           {"Content-Disposition": f'attachment; filename="{toolboxsetup.filename()}"',
                            "Cache-Control": "no-store"})
        if u.path == "/api/hub/prefs" and sys.platform == "darwin":
            return h._json({**app.mac_hotkey_report(env.cfg), **app.window_options(env.cfg),
                            "briefing_auto": env.cfg.get("briefing_auto", True)})
        if u.path == "/api/hub/prefs":
            return h._json({**app.hotkey_report(env.cfg), **app.window_options(env.cfg),
                            "briefing_auto": env.cfg.get("briefing_auto", True),
                               "helpers": {n: bool(p.poll() is None) for n, p in app.HELPERS.items()}})
        if u.path == "/api/export/targets":  # where the hub's Export menus can send things in one step
            import answeractions
            import exportnotes
            return h._json({**exportnotes.targets(), **answeractions.targets()})
        if u.path.startswith("/api/meetings"):
            R = meetings.REC
            if u.path == "/api/meetings":
                q = qs.get("q", [""])[0].strip()
                rows = meetings.search(q) if q else [meetings.summary_row(m) for m in meetings.all_meetings()]
                for r in rows:
                    r["phase"] = R.processing.get(r["id"])
                return h._json(rows)
            if u.path == "/api/meetings/status":
                return h._json(R.status())
            if u.path == "/api/meetings/inputs":
                return h._json(meetings.input_devices())
            if u.path == "/api/meetings/live":
                return h._json(R.live(int(qs.get("since", [0])[0])))
            m = re.fullmatch(r"/api/meetings/([0-9a-f]{12})(\.md)?", u.path)
            notes_only = qs.get("transcript", ["1"])[0] == "0"
            if m:
                try:
                    mt = meetings.load(m.group(1))
                except (FileNotFoundError, ValueError):
                    return h._json({"error": "meeting not found"}, 404)
                if m.group(2):
                    name = re.sub(r"[^\w\- ]+", "", mt.get("title") or "meeting").strip()[:60] or "meeting"
                    return h._send(200, meetings.to_markdown(mt, transcript=not notes_only).encode("utf-8"), "text/markdown; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{name}.md"'})
                return h._json({**mt, "phase": R.processing.get(mt["id"])})
        if u.path.startswith("/api/create"):
            import imagegen
            if u.path == "/api/create/info":
                return h._json(imagegen.capabilities())
            if u.path == "/api/create/recent":
                return h._json(imagegen.recent())
            if u.path == "/api/create/queue":
                return h._json(imagegen.active_jobs())
            m = re.fullmatch(r"/api/create/job/([0-9a-f]{12})", u.path)
            if m:
                j = imagegen.JOBS.get(m.group(1))
                return h._json(imagegen.public(j) if j else {"error": "unknown job"}, 200 if j else 404)
            m = re.fullmatch(r"/api/create/img/([\w.\-]+\.png)", u.path)
            if m and (imagegen.OUT_DIR / m.group(1)).is_file():
                path = imagegen.OUT_DIR / m.group(1)
                if qs.get("clean") == ["1"]:
                    return h._send(200, imagegen.clean_png(path), "image/png",
                                      {"Content-Disposition": 'attachment; filename="capy-image.png"'})
                return h._send(200, path.read_bytes(), "image/png")
            return h._send(404, b"not found", "text/plain")
        m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/state", u.path)
        if m:
            session = editsessions.EDITS.get(m.group(1))
            if not session:
                return h._json({"error": "Photo session expired."}, 404)
            with session.lock:
                edit_state = session.state()
            return h._json(edit_state)
        m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/upscale-progress", u.path)
        if m:
            session = editsessions.EDITS.get(m.group(1))
            status = session.upscale_progress if session else None
            return h._json({"version": status[0], "fraction": status[1]} if status else {})
        m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/(image|original)\.png", u.path)
        if m:
            s = editsessions.EDITS.get(m.group(1))
            if not s:
                return h._send(404, b"expired", "text/plain")
            if m.group(2) == "original":
                image = s.original
            else:
                with s.lock:
                    if "version" in qs and qs["version"] != [str(s.version)]:
                        return h._send(409, b"This photo revision has changed.", "text/plain")
                    image = s.current
            return h._send(200, app._png(image), "image/png")
        m = re.fullmatch(r"/api/upscale/([0-9a-f]{16})\.png", u.path)
        if m:
            b = editsessions._upscaled.get(m.group(1))
            return h._send(200, b, "image/png") if b else h._send(404, b"expired", "text/plain")
        m = re.fullmatch(r"/api/files/raw/(\d+)", u.path)
        if m:  # original bytes of an indexed image (for the upscaler)
            fc = app.files_db()
            try:
                r = fc.execute("SELECT path FROM files WHERE id=? AND kind='image'", (int(m.group(1)),)).fetchone()
            finally:
                fc.close()
            if r:
                shieldpolicy.require_local_path(r["path"])
            if not r or not os.path.exists(r["path"]):
                return h._send(404, b"", "text/plain")
            return h._send(200, app.Path(r["path"]).read_bytes(), "application/octet-stream",
                              {"X-File-Name": urllib.parse.quote(app.Path(r["path"]).name)})
        if u.path == "/api/screenshots":
            import screenshots
            q = qs.get("q", [""])[0].strip()[:300]
            on = screenshots.enabled(env.cfg)
            return h._json({"enabled": on, "results": screenshots.search(q) if on else [],
                            "status": screenshots.status() if on else {"state": "off", "count": 0}})
        m = re.fullmatch(r"/api/screenshots/thumb/(\d+)", u.path)
        if m:
            import screenshots
            b = screenshots.thumb(int(m.group(1))) if screenshots.enabled(env.cfg) else None
            return h._send(200, b, "image/webp") if b else h._send(404, b"", "text/plain")
        m = re.fullmatch(r"/api/files/thumb/(\d+)", u.path)
        if m:
            b = app.file_thumb(int(m.group(1)))
            return h._send(200, b, "image/webp") if b else h._send(404, b"", "text/plain")
        if u.path in ("/liquid.css", "/tools-workspace.css", "/plugins-workspace.css", "/settings-workspace.css", "/clipboard-workspace.css", "/workspace.css", "/navigation.css", "/overlay-home.css", "/organize.css", "/chat-history.css", "/theme.css", "/tokens.css"):
            return h._send(200, (app.WEB_DIR / u.path[1:]).read_bytes(), "text/css; charset=utf-8")
        if u.path in ("/app.js", "/app-images.js", "/app-status.js", "/settings.js", "/hub.js", "/hub-voice.js",
                     "/hub-conversation.js", "/hub-web.js", "/hub-routing.js", "/meetings.js", "/i18n.js", "/translations.js",
                     "/ui.js", "/features.js", "/toolsview.js", "/devicechecks.js", "/snippets.js", "/keepawake.js",
                     "/appcleaner.js", "/toolbox.js", "/timespent.js", "/recentlydeleted.js", "/organize.js", "/markdown.js", "/overlay-home.js", "/chat-history.js", "/keyboard.js", "/first-run.js") or u.path in capyutilities.ASSETS:
            return h._send(200, (app.WEB_DIR / u.path[1:]).read_bytes(), "text/javascript; charset=utf-8")
        if u.path in ("/icon-192.png", "/favicon-32.png", "/favicon.ico"):
            p = app.WEB_DIR / ("favicon-32.png" if u.path == "/favicon.ico" else u.path[1:])
            return h._send(200, p.read_bytes(), "image/png")
        return h._send(404, b"not found", "text/plain")
    except PermissionError:
        return h._json({"error": "This operation was denied. Check Shield and local file access."}, 403)
    except Exception as e:
        app.log.exception("GET %s", u.path)
        return h._json({"error": str(e)}, 500)


def launcher_search(query, env, app):
    """Launcher results. Clipboard history and files only appear while Capy is unlocked, like their own pages."""
    import capyfind
    import launcher
    grant = env.utilities["grant_id"]()
    unlocked = grant is not None

    def clips(q, limit):
        if env.utilities["grant_id"]() != grant:
            return []
        with app.closing(app.db()) as c:
            rows = clipstore.page(c, q, limit=limit)["items"]
        return [{"id": r["id"], "text": r["text"], "kind": r["kind"], "app": r["app"]} for r in rows]

    def files(q, limit):
        if sys.platform == "darwin":
            return launcher.mac_files(q, limit)
        try:
            found = capyfind.dispatch("search", {"query": q, "mode": "name", "limit": limit}, env.utilities)
        except Exception:
            return []
        return [{"name": r["name"], "path": r["path"], "kind": r["kind"]} for r in found.get("results", [])]

    return launcher.instance(app.DATA).search(query, env.cfg, unlocked, clips=clips, files=files)
