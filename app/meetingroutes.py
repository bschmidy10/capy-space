"""Meeting routes: start/stop recording, answer the call prompt, edit and ask about a saved meeting.

Moved out of myrecall.make_handler. `env` holds the handler's state (cfg, embedder, utilities…) and `app` reads
myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
import re

import exportnotes

NOT_HANDLED = object()


def _to_notes(h, title, markdown):
    try:
        return h._json({"ok": True, "id": exportnotes.to_apple_notes(title, markdown)})
    except RuntimeError as exc:
        return h._json({"error": str(exc)}, 409 if exportnotes.available() else 404)


def post(h, c, u, body, env, app):
    if u.path == "/api/export/notes":  # a chat answer (or any Markdown the hub made) into Apple Notes
        markdown = body.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return h._json({"error": "Nothing to export."}, 400)
        return _to_notes(h, str(body.get("title") or "Capy Space"), markdown)
    if u.path.startswith("/api/meetings"):
        R = app.meetings.REC
        if u.path == "/api/meetings/start":
            src = str(body.get("sources", "both"))
            if src not in ("both", "mic", "system"):
                return h._json({"error": "sources must be both, mic or system"}, 400)
            microphone = body.get("microphone")
            try:
                return h._json(R.start(src, str(body.get("title", "")), **({"microphone": microphone} if microphone is not None else {})))
            except ValueError as exc:
                return h._json({"error": str(exc)}, 400)
        if u.path == "/api/meetings/stop":
            return h._json(R.stop())
        if u.path == "/api/meetings/call":  # answer to "Take meeting notes?" (take / later / never)
            app, choice = str(body.get("app", ""))[:40], str(body.get("choice", ""))
            if choice not in ("take", "later", "never") or not app:
                return h._json({"error": "bad answer"}, 400)
            try:
                r = app.meetings.WATCH.answer(app, choice)
            except ValueError as exc:  # a Mac audio permission is missing
                return h._json({"error": str(exc)}, 400)
            if choice == "never":
                ign = list(env.cfg.get("meetings_detect_ignore") or [])
                app.set_prefs(env.cfg, {"meetings_detect_ignore": ign + [app] if app not in ign else ign})
            return h._json(r)
        m = re.fullmatch(r"/api/meetings/([0-9a-f]{12})/(delete|rename|renotes|action|segment|speaker|export|ask)", u.path)
        if not m:
            return h._send(404, b"not found", "text/plain")
        mid, act = m.groups()
        if act == "delete":
            with R.lock:
                return h._json({"deleted": app.meetings.delete(mid)})
        if act == "renotes":
            field = body.get("field", "all")
            if field not in ("all", "summary", "action_items"):
                return h._json({"error": "Choose which notes to regenerate."}, 400)
            if not R.queue_notes(mid, field):
                return h._json({"error": "busy"}, 409)
            return h._json({"ok": True})
        if act == "export":  # one step to Apple Notes, built from the saved meeting
            if body.get("to") != "notes":
                return h._json({"error": "Choose where to export."}, 400)
            with R.lock:
                mt = app.meetings.load(mid)
            md = app.meetings.to_markdown(mt, transcript=bool(body.get("transcript")))
            return _to_notes(h, mt.get("title") or "Meeting notes", md)
        with R.lock:  # small edits: read-modify-write under the recorder lock
            mt = app.meetings.load(mid)
            if act != "ask" and (mid in R.processing or (R.current and R.current["id"] == mid)):
                return h._json({"error": "Wait until the recording and notes are finished."}, 409)
            if act == "segment":
                index, timestamp, speaker = body.get("i"), body.get("seconds"), body.get("speaker")
                revision = mt.get("transcript_revision", 0)
                if body.get("revision") != revision:
                    return h._json({"error": "The transcript changed. Reopen it before editing."}, 409)
                if (type(index) is not int or not 0 <= index < len(mt["segments"])
                        or type(timestamp) not in (int, float) or not 0 <= timestamp <= mt.get("duration", 0) + 1
                        or not isinstance(speaker, str) or not 0 < len(speaker.strip()) <= 60):
                    return h._json({"error": "Enter a valid speaker and time within the meeting."}, 400)
                mt["segments"][index].update(who=speaker.strip(), t=round(timestamp, 1))
                mt["segments"].sort(key=lambda segment: segment["t"])
                mt["transcript_revision"] = revision + 1
                app.meetings.save(mt)
                return h._json({"ok": True})
            if act == "speaker":  # name a voice everywhere it speaks ("Speaker 2" -> "Dana"); "" goes back to the label
                label, name = body.get("label"), body.get("name")
                if not isinstance(label, str) or label not in {s["who"] for s in mt["segments"]}:
                    return h._json({"error": "That speaker isn't in this transcript."}, 400)
                if not isinstance(name, str) or len(name.strip()) > 60:
                    return h._json({"error": "Enter a name of up to 60 characters."}, 400)
                names = dict(mt.get("speakers") or {})
                name = " ".join(name.split())
                if name and name != label:
                    names[label] = {"name": name, "by": "user"}
                else:
                    names.pop(label, None)
                mt["speakers"] = names
                app.meetings.save(mt)
                return h._json({"ok": True, "speakers": names})
            if act == "rename":
                mt["title"] = str(body.get("title", "")).strip()[:120] or mt.get("title")
                mt.pop("title_auto", None)
                app.meetings.save(mt)
                return h._json({"ok": True, "title": mt["title"]})
            if act == "action":
                items = (mt.get("notes") or {}).get("action_items") or []
                i = int(body.get("i", -1))
                if not 0 <= i < len(items):
                    return h._json({"error": "no such action item"}, 400)
                items[i]["done"] = bool(body.get("done"))
                app.meetings.save(mt)
                return h._json({"ok": True})
        # ask: streamed answer from the meeting's notes and transcript
        q = str(body.get("q", ""))[:500]
        h.send_response(200)
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()

        def write(t):
            h.wfile.write(t.encode("utf-8"))
            h.wfile.flush()
        system = ("You answer questions about one meeting using only its notes and transcript below. "
                  "'You' is the person who recorded it; 'Others' are people heard through the computer; "
                  "'Speaker 1', 'Speaker 2'… are different voices when no name is known. "
                  "Quote timestamps like [12:30] when useful. If the answer isn't there, say so.\n\n"
                  + app.meetings.ask_context(mt, q))
        try:
            app.stream_chat(env.cfg, [{"role": "user", "content": q}], write, system=system, limit=30000)
        except Exception as e:
            write(f"\n[error: {e}]")
        return
    return NOT_HANDLED
