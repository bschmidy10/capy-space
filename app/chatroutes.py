"""Chat routes: the mini bar's quick answer, Ask my files, plain chat and web chat.

Moved out of myrecall.make_handler. `env` holds the handler's state (cfg, embedder, utilities…) and `app` reads
myrecall's module globals when used, so tests that patch myrecall still reach this code.
"""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import json
import re
import time

NOT_HANDLED = object()


def post(h, c, u, body, env, app):
    if u.path == "/api/quick":  # mini bar / right-click: one question -> one streamed plain-text answer
        q = str(body.get("q", "")).strip()[:1000]
        fpath = str(body.get("file") or "")
        image = body.get("image") if str(body.get("image") or "").startswith("data:image/") else None
        prev = body.get("previous_turn")
        deep = bool(body.get("deep")) or bool(app.DEEP_WORDS.search(q))
        events = body.get("events") is True
        kind = "file" if fpath else "vision" if image else app.quick_route(q, prev, env.cfg.get("web_auto", True))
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
            if kind == "file":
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
                    r = app.ask(history, env.cfg, env.embedder, q)
                    text = re.sub(r"\[#\d+\]", "", r.get("answer", "")).strip()
                    app.historydb.check()
                    write(text)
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
                write(f"That's the \u201c{extra.get('title') or 'matching'}\u201d setting. Open it in Capy Space to change it, "
                      "or I can open the Windows Settings page.")
            elif kind == "create":
                write("Image creation opens in Capy Space, where you can see and save the picture.")
            elif kind == "web":
                import websearch
                info = app.public_answer(env.cfg, q, prev, deep)
                if not info:
                    write("I couldn't verify that from a public source.")
                else:
                    emit({"grounding": {k: info.get(k) for k in ("turn", "outcome", "work", "ms")}})
                    if info.get("need") or info.get("answer"):
                        write(info.get("need") or info["answer"])
                    else:
                        answer(env.cfg, [{"role": "user", "content": q}], write, system=websearch.system_prompt(q, info))
                        if info.get("sources"):
                            write("\n\nSources: " + " · ".join(s["site"] for s in info["sources"][:5]))
            else:
                mc = app.memory_command(env.cfg, q)
                import briefing
                if mc:
                    write(mc["reply"])
                elif env.cfg.get("screen_aware", True) and __import__("screenctx").is_screen_question(q, True):
                    app.screen_answer(env.cfg, q, write)  # the mini bar opens over the app you mean: "what's this?"
                elif briefing.is_request(q):  # the mini bar's "good morning": the whole briefing as text
                    b = briefing.build(env.cfg, app.briefing_ctx(env.cfg))
                    write(b["intro"] + ("\n\n" + b["text"] if b["text"] else ""))
                elif __import__("promises").is_request(q):  # "what did I promise?"
                    import promises
                    write("Unlock Capy Space to see your promises." if app.LOCK.locked(env.cfg)
                          else promises.reply_text(promises.open_items()))
                else:
                    answer(env.cfg, [{"role": "user", "content": q}], write,
                                system=app.CAPY + " Be concise and direct. " + f"Today is {datetime.now():%A %B %d, %Y}." +
                                app.memory_block(env.cfg, q))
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
        import websearch
        msgs = body.get("messages", [])
        last = msgs[-1]["content"] if msgs else ""
        has_image = isinstance(last, list) and any(p.get("type") == "image_url" for p in last)
        q = (" ".join(p.get("text", "") for p in last if p.get("type") == "text") if isinstance(last, list) else str(last)).strip()[:1000]
        force, deep = bool(body.get("web")), bool(body.get("deep"))
        scores_only = body.get("scores_only") is True
        temporary = body.get("temporary") is True
        h.send_response(200)
        h.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()

        def emit(o):
            h.wfile.write((json.dumps(o) + "\n").encode("utf-8"))
            h.wfile.flush()

        work = None
        said: list[str] = []
        t_start = time.time()

        def write(t):
            said.append(t)
            emit({"t": t})
        info = None
        mc = None
        try:
            if temporary:
                work = app.stream_chat(env.cfg, msgs, write, deep=deep, ordinary_chat=True)
                if work:
                    emit({"model_work": work})
                return
            if scores_only:
                import scoreanswers
                scores = scoreanswers.live_answer(q, body.get("previous_turn")) if not has_image else None
                if not scores:
                    scores = {"answer": "Choose a league or game so Capy can refresh it from ESPN.",
                              "outcome": "clarify", "turn": None}
                info = scores  # No local model fallback or learning for a refresh.
                emit({"web": {"kind": "scoreboard", "instant": True, "q": q,
                              **{key: scores.get(key) for key in ("outcome", "turn", "freshness")}}})
                write(scores["answer"])
                return
            selected_source = body.get("window_source")
            hint = body.get("window_hint")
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
            import promises
            if q and promises.is_request(q):  # "what did I promise?": the open list, each with Add to Reminders / To Do
                mc = {"briefing": True}
                if app.LOCK.locked(env.cfg):
                    write("Unlock Capy Space to see your promises.")
                    return
                items = promises.open_items()
                emit({"promises": {"items": items, "target": promises.target_name()}})
                write(promises.reply_text(items).split("\n")[0])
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
                if info.get("need"):
                    write(info["need"])
                    return
                if info.get("answer") and (not research or info.get("intent") == "record"):
                    write(info["answer"])
                    return
                work = app.stream_chat(env.cfg, [{"role": "user", "content": q}], write,
                                   system=websearch.system_prompt(q, info, deep=research),
                                   limit=4000, deep=deep, max_tokens=1400 if research else 260)
            else:
                memory = app.memory_block(env.cfg, q)
                if memory:
                    emit({"private_context": True})
                work = app.stream_chat(env.cfg, msgs, write, deep=deep, ordinary_chat=True,
                                   system=app.CAPY + " Be concise and direct. " + f"Today is {datetime.now():%A %B %d, %Y}." +
                                   memory)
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
            if q and not temporary and not info and not mc and not has_image and env.cfg.get("capy_memory", True) and env.cfg.get("capy_learn", True):
                try:  # anything durable you said about yourself -> a visible, undoable note (Gemma, NPU)
                    import capymem
                    learned = capymem.learn(q, lambda p: app.llm_once(env.cfg, p))
                    if learned:
                        emit({"memory": {"learned": [{"id": i["id"], "text": i["text"]} for i in learned]}})
                except (ConnectionError, OSError):
                    pass
                except Exception:
                    app.log.exception("memory learn")
            if q and not temporary:  # the encrypted question log SIM learns from (and what 👍 / 👎 refer to)
                try:
                    import sim
                    tid = sim.trace(q, (info or {}).get("kind") or "chat", (info or {}).get("intent"),
                                    "".join(said).replace("⁣", ""), round(1000 * (time.time() - t_start)),
                                    {"instant": bool((info or {}).get("answer")) and not work,
                                     "outcome": (info or {}).get("outcome"),
                                     "work": (info or {}).get("work", []) + ([work] if work else [])})
                    emit({"trace": tid})
                except (ConnectionError, OSError):
                    pass
                except Exception:
                    app.log.exception("sim trace")
        return
    return NOT_HANDLED
