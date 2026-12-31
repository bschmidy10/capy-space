"""Chat routes: the mini bar's quick answer, Ask my files, plain chat and web chat.

Moved out of myrecall.make_handler. `env` holds the handler's state (cfg, embedder, utilities…) and `app` reads
myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
from contextlib import closing
from pathlib import Path
import json
import re

import capyguide
import privacy_session

NOT_HANDLED = object()


class WithoutMarkers:
    """Pass streamed text on without its [#123] snapshot markers, which mean nothing where there are no links.
    The model often writes them as [\\#123]. A marker can arrive in pieces, so text from an open bracket on waits until
    it is clear what it is."""
    _PARTIAL = re.compile(r"\s*\[(?:\\|\\?#\d*)?$|\s+$")

    def __init__(self, write):
        self.write, self.held, self.used = write, "", False

    def __call__(self, text):
        self.held = re.sub(r"\s*\[\\?#\d+\]", "", self.held + text)
        if not self.used:
            self.held = self.held.lstrip()
        waiting = self._PARTIAL.search(self.held)
        ready = self.held[:waiting.start()] if waiting else self.held
        self.held = self.held[len(ready):]
        if ready:
            self.used = True
            self.write(ready)

    def end(self):
        if self.held.strip():
            self.write(self.held.rstrip())
        self.held = ""


def writing_guidance(cfg, question):
    # Only fixed instructions. Writing samples never enter the service or model prompt.
    style = cfg.get("writing_style")
    if type(style) is not int or not 1 <= style <= 32 or not re.search(
            r"\b(write|rewrite|draft|compose|respond|reply|email|rephrase|polish|wordsmith)\b", question, re.I):
        return ""
    rules = [(1, "Use short sentences", "Use flowing sentences"),
             (2, "Use short paragraphs", "Group related ideas into paragraphs"),
             (4, "Prefer contractions", "Avoid contractions"),
             (8, "Use a friendly greeting when appropriate", "Get straight to the point"),
             (16, "Use lists where helpful", "Prefer prose")]
    return "\nWriting preferences unless the user requests otherwise: " + ". ".join(
        yes if (style - 1) & flag else no for flag, yes, no in rules) + "."


def turn_rules(cfg, question, notes=""):
    """Everything only this question needs, kept out of the system prompt so the chat stays cached."""
    return (capyguide.turn_rules(question) + writing_guidance(cfg, question) + notes).strip()


def working(cfg, question, app, emit, allowed=True):
    """How stream_chat should get this question's sum, date or ordering right, if it has one. Tells the page."""
    if not allowed:
        return {}
    how = ({"work_out": True} if app.can_work_out(cfg, question)
           else {"calculate": True} if app.can_calculate(cfg, question) else {})
    if how:
        emit({"working": True})
    return how


def adaptive_reasoning(cfg, question, available):
    """Only promote complex, ordinary chats. Unknown power or memory stays on the default model."""
    if cfg.get("llm_adaptive") is not True or not re.search(
            r"\b(trade-?offs?|compare|step.by.step|root cause|debug|diagnose|evaluate|reason through|"
            r"analyze|analyse|investigate|pros and cons|multi.step|design a plan)\b", question, re.I):
        return False
    import memguard
    import power
    try:
        if not available() or power.mode(cfg) != "full" or not power.status().get("ac") or not memguard.GUARD:
            return False
        info = memguard.GUARD.status()
        current, children = info["footprint_mb"], info["engines_mb"]
        if current is None or current >= info["soft_mb"] or None in children.values():
            return False
        # Leave at least 6 GiB for the OS and other apps beyond the ~19 GB deep model.
        return memguard.total_memory() // memguard.MB - current - sum(children.values()) >= 25 * 1024
    except (OSError, ValueError, TypeError, KeyError):
        return False


def post(h, c, u, body, env, app):
    if u.path == "/api/quick":  # mini bar / right-click: one question -> one streamed plain-text answer
        q = str(body.get("q", "")).strip()[:1000]
        fpath = str(body.get("file") or "")
        image = body.get("image") if str(body.get("image") or "").startswith("data:image/") else None
        prev = body.get("previous_turn")
        deep = bool(body.get("deep")) or bool(app.DEEP_WORDS.search(q))
        events = body.get("events") is True
        help_text = "" if fpath or image else capyguide.local_answer(q, env.cfg)
        alert = None
        if not fpath and not image and not help_text:
            import alerts
            alert = alerts.parse(q)  # "tell me when…" goes to the chat branch, whatever words follow
        kind = "file" if fpath else "vision" if image else "chat" if help_text or alert else app.quick_route(q, prev, env.cfg.get("web_auto", True))
        if kind in ("file", "files", "recall", "meeting") and app.LOCK.locked(env.cfg):
            return h._json({"locked": True, "kind": kind}, 423)
        recall_grant = env.utilities["grant_id"]() if kind == "recall" else None
        if kind == "recall" and not recall_grant:
            return h._json({"locked": True, "kind": kind}, 423)
        extra = {}
        if kind == "settings":
            import settings_agent
            top = (settings_agent.search(env.cfg, q) or [{}])[0]
            extra = {"title": top.get("title"), "uri": top.get("uri")}
        h.send_response(200)
        h.send_header("Content-Type", ("application/x-ndjson" if events else "text/plain") + "; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Kind", kind)
        h.send_header("X-Extra", json.dumps(extra))
        h.end_headers()

        def emit(event):
            if events:
                h.wfile.write((json.dumps(event) + "\n").encode("utf-8"))
                h.wfile.flush()

        def write(t):
            if events:
                emit({"t": t})
            else:
                h.wfile.write(t.encode("utf-8"))
                h.wfile.flush()

        def answer(*args, **kwargs):
            work = app.stream_chat(*args, deep=deep, **kwargs)
            if work:
                emit({"model_work": work})

        try:
            if help_text:
                write(help_text)
            elif kind == "file":
                text, img = app.file_context(fpath)
                name = Path(fpath).name
                sysmsg = (f"You help with the user's file '{name}'. Answer from its contents only; quote figures, "
                          "dates and names exactly; say so if the answer isn't in it. Be concise.")
                content = ([{"type": "text", "text": q}, {"type": "image_url", "image_url": {"url": img}}] if img
                           else f"File: {name}\n\n{text}\n\nRequest: {q}")
                if img:
                    answer(env.cfg, [{"role": "user", "content": content}], write, system=sysmsg, limit=20000)
                else:
                    result = app.file_answer(env.cfg, q, [{"name": name, "text": text}], deep)
                    emit({"grounding": {k: result[k] for k in ("outcome", "work")}})
                    write(result["answer"])
            elif kind == "vision":
                answer(env.cfg, [{"role": "user", "content": [{"type": "text", "text": q},
                                                             {"type": "image_url", "image_url": {"url": image}}]}], write)
            elif kind == "files":
                result = app.indexed_answer(env.cfg, env.embedder, q, deep)
                emit({"grounding": {k: result[k] for k in ("outcome", "work")}})
                write(result["answer"])
            elif kind == "recall":
                with app.historydb.grant(env.utilities["grant_id"], expected=recall_grant), closing(app.db()) as history:
                    clean = WithoutMarkers(write)
                    r = app.ask(history, env.cfg, env.embedder, q, clean)
                    app.historydb.check()
                    if not clean.used:  # nothing found, or no model: a ready sentence instead of a stream
                        clean(r.get("answer", ""))
                    clean.end()
            elif kind == "meeting":
                rows = [r for r in app.meetings.search(q) if r["status"] == "done"] or \
                       [app.meetings.summary_row(m) for m in app.meetings.all_meetings() if m.get("status") == "done"]
                if not rows:
                    write("I don't have any finished meeting notes yet.")
                else:
                    mt = app.meetings.load(rows[0]["id"])
                    system = ("You answer questions about one meeting using only its notes and transcript. "
                              "'You' is the person who recorded it.\n\n" + app.meetings.ask_context(mt, q))
                    write(f"From \u201c{mt.get('title') or 'your meeting'}\u201d:\n")
                    app.stream_chat(env.cfg, [{"role": "user", "content": q}], write, system=system, limit=30000)
            elif kind == "settings":
                write(f"Open the “{extra.get('title') or 'matching'}” setting in Capy Space to review it.")
            elif kind == "web":
                import webcheck
                import websearch
                info = app.public_answer(env.cfg, q, prev, deep)
                if not info:
                    write("I couldn't verify that from a public source.")
                else:
                    emit({"grounding": {k: info.get(k) for k in ("turn", "outcome", "work", "ms")}})
                    if info.get("note"):
                        emit({"note": info["note"]})
                    if info.get("need") or info.get("answer"):
                        write(info.get("need") or info["answer"])
                    else:
                        asked = info.get("q") or q
                        webcheck.checked(lambda out, more: answer(env.cfg, [{"role": "user", "content": asked}], out,
                                                                  system=websearch.system_prompt(q, info) + more + capyguide.style(env.cfg)),
                                         write, info.get("context") or "", asked)
                        if info.get("sources"):
                            write("\n\nSources: " + " · ".join(s["site"] for s in info["sources"][:5]))
            else:
                started = None
                if alert:
                    import alertroutes
                    started = alertroutes.from_chat(q, env, app, use_current=True)
                mc = started or app.memory_command(env.cfg, q)
                import briefing
                if mc:
                    write(mc["reply"])
                elif env.cfg.get("screen_aware", True) and __import__("screenctx").is_screen_question(q, True):
                    app.screen_answer(env.cfg, q, write)  # the mini bar opens over the app you mean: "what's this?"
                elif briefing.is_request(q):  # the mini bar's "good morning": the whole briefing as text
                    b = briefing.build(env.cfg, app.briefing_ctx(env.cfg))
                    write(b["intro"] + ("\n\n" + b["text"] if b["text"] else ""))
                else:
                    answer(env.cfg, [{"role": "user", "content": q}], write,
                                system=app.chat_system(app.memory_block(env.cfg, "")) + capyguide.guidance(env.cfg),
                                rules=turn_rules(env.cfg, q, app.memory_notes(env.cfg, q)),
                                **working(env.cfg, q, app, emit, not deep))
        except Exception as e:
            write(f"\n[error: {e}]")
        return
    if u.path == "/api/files/answer":  # Ask my files, step 2: streamed answer citing [n] = passage n
        q = str(body.get("q", "")).strip()[:500]
        grant = env.utilities["grant_id"]()
        receipt = body.get("receipt")
        if grant is None:
            return h._json({"locked": True}, 423)
        passages = None
        if receipt is not None:
            with app._passage_lock:
                saved = app._PASSAGES.get(receipt) if isinstance(receipt, str) else None
                if saved is not None and saved[:2] == (q, grant):
                    passages = app._PASSAGES.pop(receipt)[2]
            if passages is None:
                return h._json({"error": "The cited passages expired."}, 409)
        result = app.indexed_answer(env.cfg, env.embedder, q, bool(body.get("deep")), passages)
        if env.utilities["grant_id"]() != grant:
            return h._json({"locked": True}, 423)
        h.send_response(200)
        h.send_header("X-Grounding", json.dumps({k: result[k] for k in ("outcome", "work")}))
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()

        def write(t):
            h.wfile.write(t.encode("utf-8"))
            h.wfile.flush()
        write(result["answer"])
        return
    if u.path == "/api/chat":  # streamed plain text; the connection closes when the answer ends
        h.send_response(200)
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()

        def write(t):
            h.wfile.write(t.encode("utf-8"))
            h.wfile.flush()
        try:
            app.stream_chat(env.cfg, body.get("messages", []), write, deep=bool(body.get("deep")))
        except Exception as e:
            write(f"\n[error: {e}]")
        return
    if u.path == "/api/webchat":  # chat that goes online by itself for live questions; NDJSON events
        import webcheck
        import websearch
        msgs = body.get("messages", [])
        last = msgs[-1]["content"] if msgs else ""
        has_image = isinstance(last, list) and any(p.get("type") == "image_url" for p in last)
        q = (" ".join(p.get("text", "") for p in last if p.get("type") == "text") if isinstance(last, list) else str(last)).strip()[:1000]
        force, deep = bool(body.get("web")), bool(body.get("deep"))
        state = getattr(env, "state", None)
        epoch = privacy_session.stamp(state)
        temporary = body.get("temporary") is True or bool(privacy_session.until(state))
        h.send_response(200)
        h.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()

        def emit(o):
            h.wfile.write((json.dumps(o) + "\n").encode("utf-8"))
            h.wfile.flush()

        work = None

        def write(t):
            emit({"t": t})
        info = None
        mc = None
        try:
            if not has_image and (temporary or body.get("window_source") is None):
                help_text = capyguide.local_answer(q, env.cfg, temporary=temporary)
                if help_text:
                    mc = {"help": True}
                    write(help_text)
                    return
            if temporary:
                work = app.stream_chat(env.cfg, msgs, write, deep=deep, ordinary_chat=True, notice=lambda text: emit({"note": text}),
                                       system=app.chat_system() + capyguide.guidance(env.cfg)
                                       + "\nTemporary chat uses only the current conversation. No saved memory or web lookups.",
                                       rules=turn_rules(env.cfg, q),
                                       **working(env.cfg, q, app, emit, not deep and not has_image))
                if work:
                    emit({"model_work": work})
                return
            selected_source = body.get("window_source")
            hint = body.get("window_hint")
            if q and not has_image:  # "tell me when this page changes", "let me know when the export finishes"
                import alertroutes
                started = alertroutes.from_chat(q, env, app, hint=hint, source=selected_source)
                if started:
                    mc = {"alert": True}  # (not something to learn from)
                    emit({"alert": started.get("alert")})
                    write(started["reply"])
                    return
            if (selected_source is None and hint is not None and q and not has_image
                    and __import__("screenctx").is_screen_question(q, body.get("fresh") is True)):
                # The composer's context chip: a question about the screen goes with the window the chip shows.
                import screenctx
                selected_source = screenctx.hinted_source(env.cfg, app.excluded, hint, grant=app.LOCK.grant_id(env.cfg))
            mc = app.memory_command(env.cfg, q) if q and not has_image and selected_source is None else None
            if mc:  # "remember that…", "my team is…", "forget…", "what do you remember about me?"
                if mc.get("private_context"):
                    emit({"private_context": True})
                if mc.get("saved"):
                    emit({"memory": {"saved": [mc["saved"]]}})
                write(mc["reply"])
                return
            if q and not has_image and selected_source is not None:
                mc = {"screen": True}
                sc, reply = app.screen_reply(env.cfg, q, source=selected_source)
                if sc:
                    emit({"screen": {key: sc[key] for key in ("app", "title", "thumb", "ms")}})
                write(reply)
                return
            import briefing
            if q and briefing.is_request(q):  # "good morning", "brief me", "what's my day"
                b = briefing.build(env.cfg, app.briefing_ctx(env.cfg))
                emit({"briefing": b})
                write(b["intro"])
                mc = {"briefing": True}  # (not something to learn from)
                return
            if q and not has_image:
                if app.quick_private_route(q) == "files":
                    mc = {"files": True}
                    emit({"private_context": True})
                    result = app.indexed_answer(env.cfg, env.embedder, q, deep)
                    emit({"grounding": {k: result[k] for k in ("outcome", "work")}})
                    write(result["answer"])
                    return
                info = app.public_answer(env.cfg, q, body.get("previous_turn"), deep, force)
            if info:
                research = info["research"]
                emit({"web": {k: info.get(k) for k in
                      ("kind", "cards", "sources", "ms", "read", "turn", "q", "research", "outcome", "work", "freshness")} |
                      {"instant": bool(info.get("answer")) and not research}})
                if info.get("note"):
                    emit({"note": info["note"]})
                if info.get("need"):
                    write(info["need"])
                    return
                if info.get("answer") and (not research or info.get("intent") == "record"):
                    write(info["answer"])
                    return
                # A follow-up such as "when did he start?" is asked in full, as it was searched.
                asked = info.get("q") or q

                def ask(out, more):
                    return app.stream_chat(env.cfg, [{"role": "user", "content": asked}], out,
                                           system=websearch.system_prompt(q, info, deep=research) + more + capyguide.style(env.cfg),
                                           limit=4000, deep=deep, max_tokens=1400 if research else 260,
                                           temperature=0.2)  # facts from the sources, the same each time
                # A long research answer is shown as it is written; a short one once its figures are checked.
                work = ask(write, "") if research else webcheck.checked(ask, write, info.get("context") or "", asked)
            else:
                if not deep and env.cfg.get("llm_adaptive") and adaptive_reasoning(env.cfg, q, app.review_model_available):
                    deep = True
                    emit({"auto_deep": True})
                memory, notes = app.memory_block(env.cfg, ""), app.memory_notes(env.cfg, q)
                if memory or notes:
                    emit({"private_context": True})
                work = app.stream_chat(env.cfg, msgs, write, deep=deep, ordinary_chat=True, notice=lambda text: emit({"note": text}),
                                   system=app.chat_system(memory) + capyguide.guidance(env.cfg),
                                   rules=turn_rules(env.cfg, q, notes),
                                   **working(env.cfg, q, app, emit, not deep and not has_image))
            if work:
                emit({"model_work": work})
        except (ConnectionError, OSError):
            pass
        except Exception as e:
            app.log.exception("ask")
            try:
                write(f"\n[error: {e}]")
            except OSError:
                pass
        finally:
            if q and not temporary and privacy_session.permitted(state, epoch) and not info and not mc and not has_image and env.cfg.get("capy_memory", True) and env.cfg.get("capy_learn", True):
                try:  # anything durable you said about yourself -> a visible, undoable note (Gemma, NPU)
                    import capymem
                    def extract(prompt):
                        response = app.llm_once(env.cfg, prompt)
                        return response if privacy_session.permitted(state, epoch) else ""
                    learned = capymem.learn(q, extract)
                    if learned:
                        emit({"memory": {"learned": [{"id": i["id"], "text": i["text"]} for i in learned]}})
                except (ConnectionError, OSError):
                    pass
                except Exception:
                    app.log.exception("memory learn")
        return
    return NOT_HANDLED
