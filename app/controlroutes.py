"""POST routes for app control: the agent, hub window, reports, memory, self-improvement, power and settings, voice, history wipe, shutdown and backups.

Moved out of myrecall.make_handler. `env` holds the handler's state (cfg, embedder, utilities…) and `app` reads
myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import json
import re
import threading
import time

NOT_HANDLED = object()


def post(h, c, u, body, env, app):
    if u.path.startswith(("/api/keepawake/", "/api/appcleaner/")):  # toolbox: keep awake, app uninstaller
        import toolboxroutes
        routed = toolboxroutes.post(h, u, body, env, app)
        if routed is not toolboxroutes.NOT_HANDLED:
            return routed
    if u.path.startswith("/api/agent/"):
        import agent
        if u.path == "/api/agent/start":
            task = str(body.get("task", "")).strip()
            if not task:
                return h._json({"error": "describe the task"}, 400)
            run = app.start_agent(task, env.cfg, env.embedder, bool(body.get("careful")))
            return h._json(app.agent_status(env.cfg, run))
        run = agent.CURRENT
        if run is None or run.public().get("outcome"):
            return h._json({"error": "no active task"}, 409)
        if u.path == "/api/agent/decide":
            decision = body.get("decision_id")
            if not isinstance(decision, str) or not decision or type(body.get("approve")) is not bool:
                return h._json({"error": "decision_id and a boolean approve are required"}, 400)
            if body.get("run_id", run.run_id) != run.run_id:
                return h._json({"error": "stale task"}, 409)
            if body["approve"] and app.LOCK.locked(env.cfg):
                return h._json({"error": "Capy Space is locked"}, 423)
            if not run.decide(body["approve"], str(body.get("answer") or "")[:500] or None, decision_id=decision):
                return h._json({"error": "decision is no longer pending"}, 409)
        elif u.path == "/api/agent/stop":
            if body.get("run_id") != run.run_id:
                return h._json({"error": "stop requires the displayed run_id"}, 409)
            run.stop()
        else:
            return h._json({"error": "unknown agent action"}, 404)
        return h._json(app.agent_status(env.cfg, run))
    if u.path == "/api/hub/dock":  # compact side panel <-> full window
        import hubwin
        try:
            return h._json({"mode": hubwin.toggle_dock()})
        except LookupError:
            return h._json({"error": "open Capy Space's own window first"}, 404)
    if u.path == "/api/hub/popout":  # overlay -> the classic window, for long jobs beside other apps
        import hubwin
        view = body.get("view") if body.get("view") in ("home", "tools", "prefs", "meetings", "files", *app.capyutilities.VIEW_IDS) else "home"
        hubwin.overlay_cmd("hide")
        threading.Thread(target=hubwin.open_window, args=(env.cfg, view), daemon=True).start()
        return h._json({"ok": True})
    if u.path == "/api/report":  # "Report a problem": your words + recent logs, saved locally only
        d = app.DATA / "reports"
        d.mkdir(exist_ok=True)
        p = d / f"report-{datetime.now():%Y%m%d-%H%M%S}-{app.secrets.token_hex(4)}.md"
        parts = [f"# Capy Space problem report\n\n{datetime.now():%A %B %d %Y %H:%M}\n\n## What happened\n\n{str(body.get('text', ''))[:4000]}\n",
                 f"## Where\n\npage: {str(body.get('page', ''))[:80]}\n",
                 "## Health\n\n```json\n" + json.dumps(app.health(env.cfg), indent=1)[:4000] + "\n```\n",
                 "## Self-check\n\n```json\n" + json.dumps((app.SELFCHECK.last or {}).get("summary"), indent=1) + "\n```\n"]
        for name in ("myrecall.log", "clicktodo.log", "fileindex.log", "tray.log", "deepthink.log", "captions.log"):
            f = app.DATA / name
            if f.exists():
                tail = app.log_tail(f, 120)
                parts.append(f"## {name} (last {len(tail)} lines)\n\n```\n" + "\n".join(l[:300] for l in tail) + "\n```\n")
        p.write_text("\n".join(parts), encoding="utf-8")
        return h._json({"saved": str(p)})
    if u.path in ("/api/convo/start", "/api/convo/stop"):
        import convo
        import tts
        tts.speaker().voice = env.cfg.get("voice_name") or "af_heart"
        status = convo.CONVO.start() if u.path.endswith("start") else convo.CONVO.stop()
        return h._json(app.conversation_status(env.cfg, status))
    if u.path in ("/api/memory/delete", "/api/memory/add", "/api/memory/clear"):
        import capymem
        if u.path.endswith("delete"):
            gone = next((i for i in capymem.load()["items"] if i["id"] == str(body.get("id", ""))), None)
            ok = capymem.remove(str(body.get("id", "")))
            if gone and re.search(r"(?i)\b(metric|celsius)", gone["text"]) and env.cfg.get("web_units") == "metric":
                app.set_prefs(env.cfg, {"web_units": "us"})  # undoing "prefers metric" puts the units back
            return h._json({"ok": ok})
        if u.path.endswith("clear"):
            capymem.clear()
            return h._json({"ok": True})
        it = capymem.add(str(body.get("text", "")), "note", "you")
        return h._json({"ok": bool(it), "item": it and {"id": it["id"], "text": it["text"]}})
    if u.path == "/api/sim/feedback":
        import sim
        result = sim.feedback(str(body.get("trace", "")), bool(body.get("good")),
                              str(body.get("note") or ""), env.cfg, app.sim_ctx(env.cfg, env.embedder))
        return h._json(result, 423 if result.get("locked") else 200)
    if u.path == "/api/sim/feedback/remove":
        import sim
        trace_id = body.get("trace")
        if not isinstance(trace_id, str) or not re.fullmatch(r"[a-f0-9]{12}", trace_id):
            return h._json({"error": "invalid trace ID"}, 400)
        sim.prune_traces(env.cfg["retention_days"], remove_id=trace_id)
        return h._json({"ok": True})
    if u.path == "/api/sim/run":
        import sim
        if sim.STATE["running"]:
            return h._json({"error": "a round is already running"}, 409)
        threading.Thread(target=sim.run_round, args=(env.cfg, app.sim_ctx(env.cfg, env.embedder)), name="sim-round", daemon=True).start()
        return h._json({"started": True})
    if u.path == "/api/sim/revert":
        import sim
        return h._json(sim.revert())
    if u.path in ("/api/sim/approve", "/api/sim/reject"):
        import sim
        return h._json(sim.approve() if u.path.endswith("approve") else sim.reject(str(body.get("note") or "")))
    if u.path == "/api/web/clear":
        import shutil
        import websearch
        websearch.STORE.clear()
        shutil.rmtree(app.DATA / "webimg", ignore_errors=True)
        return h._json({"ok": True})
    if u.path == "/api/power/apply":  # changes Windows power limits: only ever sent by an Apply button
        import powermodes
        try:
            r = powermodes.apply(body)
        except (ValueError, RuntimeError) as e:
            return h._json({"error": str(e)}, 400)
        app._llm_last[0] = 0  # let the NPU clock mode follow right away if the model is idle
        threading.Thread(target=app.restart_llm_for_power, args=(env.cfg,), daemon=True).start()
        return h._json(r | {"now": powermodes.describe()})
    if u.path == "/api/settings/apply":
        import settings_agent
        try:
            return h._json(settings_agent.apply(str(body.get("action")), body.get("value")))
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
    if u.path == "/api/settings/open":
        import settings_agent
        settings_agent.open_page(str(body.get("uri", "")))
        return h._json({"ok": True})
    if u.path == "/api/activity/follow":
        import scorefeed
        key = body.get("game")
        follow = body.get("follow")
        if (app.sys.platform != "darwin" or not isinstance(key, str)
                or not re.fullmatch(r"[a-z]{2,8}:[0-9]{1,20}", key) or type(follow) is not bool):
            return h._json({"error": "Choose a supported game to follow."}, 400)
        with app._PREF_LOCK:
            games = list(env.cfg.get("activity_games") or [])
            if follow and key not in games:
                candidates = scorefeed.snapshot()["games"]
                if not any(f"{g['league']}:{g['id']}" == key and not g.get("completed")
                           for g in candidates):
                    return h._json({"error": "This game is no longer available to follow."}, 409)
                if len(games) >= 12:
                    return h._json({"error": "Unfollow a game before adding another."}, 409)
                games.append(key)
            if not follow and key in games:
                games.remove(key)
            if games != env.cfg.get("activity_games"):
                app._persist_prefs(env.cfg, {"activity_games": games})
        return h._json({"games": games, "available": True})
    if u.path == "/api/prefs/all":
        if body.get("web_brave_key") == app.MASK:
            body.pop("web_brave_key")  # unchanged (the page only ever sees it masked)
        touching = [k for k in app.SENSITIVE_PREFS if k in body and body[k] != env.cfg.get(k)]
        if touching and app.LOCK.locked(env.cfg):
            return h._json({"locked": True, "error": "Unlock Capy Space to change privacy settings"}, 423)
        if env.cfg.get("lock_with_hello", True) and body.get("lock_with_hello") is False and app.LOCK.required(env.cfg):
            if not app.LOCK.confirm() or app.LOCK.locked(env.cfg):
                return h._json({"error": "Turning the lock off needs Windows Hello", "changed": []}, 403)
        return h._json(app.set_prefs(env.cfg, body))
    if u.path in ("/api/voice/start", "/api/voice/stop"):
        from voice import VOICE
        try:
            return h._json(VOICE.start() if u.path.endswith("start") else VOICE.stop())
        except Exception as e:
            app.log.exception("voice")
            return h._json({"error": f"Microphone or speech model problem: {e}"}, 500)
    if u.path == "/api/hub/inject":  # voice text from the Copilot key -> the open hub window
        nav = body.get("nav") if body.get("nav") in ("meetings", "similar", "clipboard") else None
        app.HUB_INBOX.append({"text": str(body.get("text", ""))[:1000], "voice": bool(body.get("voice")), "t": time.time(),
                          "link": bool(body.get("link")),  # from a capy: link (could be a web page): actions wait for Enter
                          **({"nav": nav, "path": str(body.get("path", ""))[:1000]} if nav else {})})
        del app.HUB_INBOX[:-10]
        return h._json({"ok": True})
    if u.path == "/api/history/delete_all":
        if body.get("confirm") != "DELETE":
            return h._json({"error": "type DELETE to confirm"}, 400)
        import recentlydeleted
        with closing(app.db()) as history:
            deleted = app.delete_frames(history, "1=1")
            recentlydeleted.empty(history, app.FRAMES, "moment")
            return h._json({"deleted": deleted})
    if u.path == "/api/shutdown":  # clean stop (used by the tray): helpers are terminated in main()
        env.stop.set()
        return h._json({"ok": True})
    if u.path.startswith("/api/backup/"):
        import backup
        try:
            if u.path == "/api/backup/create":
                folder = str(body.get("folder") or env.cfg.get("backup_folder") or "") or None
                app.shieldpolicy.require_local_path(folder or backup.default_folder())
                return h._json(backup.create(app.backup_ctx(env.cfg, env.utilities["grant_id"]), str(body.get("passphrase", "")), folder))
            if u.path == "/api/backup/restore":
                p = str(body.get("path", ""))
                app.shieldpolicy.require_local_path(p)
                if not p.lower().endswith(".mrbak") or not Path(p).is_file():
                    return h._json({"error": "choose a .mrbak backup file"}, 400)
                return h._json(backup.restore(app.backup_ctx(env.cfg, env.utilities["grant_id"]), p, str(body.get("passphrase", "")),
                                                 bool(body.get("settings"))))
            if u.path == "/api/backup/browse":
                p = app.pick_path("folder" if body.get("mode") == "folder" else "file")
                if p and body.get("mode") == "folder":
                    app.set_prefs(env.cfg, {"backup_folder": p})
                return h._json({"path": p})
            if u.path == "/api/backup/reveal":
                p = Path(str(body.get("path", "")))
                app.shieldpolicy.require_local_path(p)
                if p.suffix.lower() == ".mrbak" and p.is_file():
                    app.capyplatform.reveal(str(p))
                return h._json({"ok": p.is_file()})
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
    return NOT_HANDLED
