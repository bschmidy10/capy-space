"""Routes for Projects, People pages and Day in review (projects.py, people.py, recap.py).

All three read your private data (saved chats, files, screen history, clips, meetings, promises), so they answer only
while Capy Space is unlocked, and screen history is read inside a History grant like the rest of the app.
"""
from datetime import date, datetime
import os
import re
import threading
import time

import history as historydb
import people
import projects
import promises
import recap

NOT_HANDLED = object()
ASK_SLOT = threading.BoundedSemaphore(1)
_PROJECT = re.compile(r"/api/projects/([0-9a-f]{12})(?:/(rename|delete|add|remove|ask))?")


def handles(path: str) -> bool:
    return path == "/api/projects" or path.startswith("/api/projects/") or path in (
        "/api/people", "/api/people/person", "/api/recap")


def _locked(h):
    return h._json({"locked": True, "error": "Capy Space is locked"}, 423)


def _meetings(app):
    try:
        return app.meetings.all_meetings()
    except Exception:
        app.log.exception("meetings for people and recap")
        return []


def _day(raw: str) -> date | None:
    if not raw:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        raise ValueError
    day = date.fromisoformat(raw)
    if not 2000 <= day.year <= 2100 or day > date.today():
        raise ValueError
    return day


# --------------------------------------------------------------------------- reading project items


def _chat_text(app, ref, budget):
    import chatarchive
    chat = chatarchive.get_chat(app.DATA, ref["id"], app.decrypt, historydb.check)
    lines = [("You: " if m.get("role") == "user" else "Capy: ") + str(m.get("content") or "") for m in chat.get("messages", [])]
    return "\n\n".join(lines)[:budget]


def _meeting_text(app, ref, budget, question):
    mt = app.meetings.load(ref["id"])
    return app.meetings.ask_context(mt, question, budget_words=max(120, budget // 7))[:budget]


def _clip_text(c, ref, budget):
    import clipstore
    cid = clipstore.canonical_id(c, ref["id"])
    row = c.execute("SELECT kind, substr(text,1,?) FROM clips WHERE id=?", (budget, cid)).fetchone()
    return row[1] if row and row[0] in ("text", "rich", "files") else None


def _moment_text(c, ref, budget):
    found = historydb.selected(c, ref["id"], text_limit=budget)
    if not found or float(found[0]) != ref["ts"]:
        return None
    return found[2]


def _file_row(app, ref):
    fc = app.files_db()
    try:
        row = fc.execute("SELECT path FROM files WHERE id=?", (ref["id"],)).fetchone()
    finally:
        fc.close()
    return row is not None and row["path"] == ref["path"]


def _file_text(app, ref, budget):
    import shieldpolicy
    if not _file_row(app, ref):
        return None
    shieldpolicy.require_local_path(ref["path"])
    text, _image = app.file_context(ref["path"], limit=budget)
    return text


def _available(app, c, item) -> bool:
    kind, ref = item["kind"], item["ref"]
    try:
        if kind == "chat":
            return (app.DATA / "saved-chats" / (ref["id"] + ".chat")).is_file()
        if kind == "meeting":
            return app.meetings._path(ref["id"]).is_file()
        if kind == "file":
            return os.path.isfile(ref["path"])
        if c is None:
            return True
        if kind == "clip":
            import clipstore
            return c.execute("SELECT 1 FROM clips WHERE id=?", (clipstore.canonical_id(c, ref["id"]),)).fetchone() is not None
        found = historydb.identity(c, ref["id"])
        return found is not None and float(found[0]) == ref["ts"]
    except historydb.Locked:
        raise
    except Exception:
        return False


# --------------------------------------------------------------------------- GET


def get(h, u, qs, env, app):
    if not handles(u.path):
        return NOT_HANDLED
    if app.LOCK.locked(env.cfg):
        return _locked(h)
    try:
        if u.path == "/api/projects":
            return h._json({"projects": projects.list_projects()})
        m = _PROJECT.fullmatch(u.path)
        if m and not m.group(2):
            try:
                p = projects.get(m.group(1))
            except KeyError:
                return h._json({"error": "That project no longer exists."}, 404)
            with historydb.grant(env.utilities["grant_id"]), app.closing(app.db()) as c:
                for item in p["items"]:
                    item["available"] = _available(app, c, item)
            return h._json(p)
        if u.path == "/api/people":
            return h._json({"people": people.directory(_meetings(app))})
        if u.path == "/api/people/person":
            try:
                name = people.clean_name(qs.get("name", [""])[0])
            except ValueError as e:
                return h._json({"error": str(e)}, 400)
            with historydb.grant(env.utilities["grant_id"]), app.closing(app.db()) as c:
                def messages(who):
                    try:
                        return people.messages_from_history(c, who, time.time() - 90 * 86400, historydb)
                    except historydb.Locked:
                        raise
                    except Exception:
                        app.log.info("person messages unavailable")
                        return None
                result = people.profile(name, _meetings(app), promises.load()["items"], messages)
            return h._json(result)
        if u.path == "/api/recap":
            try:
                day = _day(qs.get("day", [""])[0])
            except ValueError:
                return h._json({"error": "Choose a valid day."}, 400)
            with historydb.grant(env.utilities["grant_id"]), app.closing(app.db()) as c:
                result = recap.build(c, day, historydb=historydb, meeting_list=_meetings(app),
                                     promise_items=promises.load()["items"])
            result["evening"] = {"enabled": bool(env.cfg.get("recap_evening")),
                                 "time": env.cfg.get("recap_time") or recap.DEFAULT_TIME}
            return h._json(result)
    except historydb.Locked:
        return _locked(h)
    return h._send(404, b"not found", "text/plain")


# --------------------------------------------------------------------------- POST


def post(h, u, body, env, app):
    if not handles(u.path):
        return NOT_HANDLED
    if app.LOCK.locked(env.cfg):
        return _locked(h)
    try:
        if u.path == "/api/projects/create":
            return h._json(projects.create(body.get("name")))
        m = _PROJECT.fullmatch(u.path)
        if not m or not m.group(2):
            return h._send(404, b"not found", "text/plain")
        pid, act = m.groups()
        if act == "rename":
            return h._json(projects.rename(pid, body.get("name")))
        if act == "delete":
            return h._json({"ok": projects.delete(pid)})
        if act == "add":
            item = projects.add(pid, body.get("kind"), body.get("ref"), body.get("label"), body.get("meta"))
            return h._json({"ok": True, "item": item})
        if act == "remove":
            return h._json({"ok": projects.remove(pid, str(body.get("item") or ""))})
        return _ask(h, pid, body, env, app)
    except KeyError:
        return h._json({"error": "That project or item no longer exists."}, 404)
    except ValueError as e:
        return h._json({"error": str(e)}, 400)
    except historydb.Locked:
        return _locked(h)


def _ask(h, pid, body, env, app):
    q = body.get("question")
    if not isinstance(q, str) or not 0 < len(q.strip()) <= 1800:
        return h._json({"error": "Enter a question of up to 1,800 characters."}, 400)
    q = q.strip()
    p = projects.get(pid)
    if not p["items"]:
        return h._json({"error": "Add chats, files, screenshots, clips or meetings to this project first."}, 409)
    grant = env.utilities["grant_id"]()
    if grant is None:
        return _locked(h)

    def current():
        if env.utilities["grant_id"]() != grant:
            raise historydb.Locked("Capy Space locked.")
        return True

    if not ASK_SLOT.acquire(blocking=False):
        return h._json({"error": "Capy is answering another project question. Try again shortly."}, 429)
    try:
        with historydb.grant(env.utilities["grant_id"], expected=grant), app.closing(app.db()) as c:
            def read(item, budget):
                current()
                kind, ref = item["kind"], item["ref"]
                if kind == "chat":
                    return _chat_text(app, ref, budget)
                if kind == "meeting":
                    return _meeting_text(app, ref, budget, q)
                if kind == "clip":
                    return _clip_text(c, ref, budget)
                if kind == "moment":
                    return _moment_text(c, ref, budget)
                return _file_text(app, ref, budget)

            sources, unavailable = projects.material(p["items"], q, read, current)
        if not sources:
            return h._json({"answer": "Nothing in this project has readable text to answer from.", "sources": [],
                            "unavailable": unavailable})
        import trustedlocal
        current()
        answer = trustedlocal.chat(env.cfg, app.ROOT, app.ensure_llm, lambda: app._llm_proc, current,
                                   projects.messages(p["name"], q, sources), max_tokens=700)
        current()
        if not isinstance(answer, str) or not answer.strip():
            return h._json({"error": "Capy’s local model couldn’t answer. Try again."}, 503)
        answer = answer.strip()[:8000]
        return h._json({"answer": answer, "sources": projects.cited(answer, sources), "used": len(sources),
                        "unavailable": unavailable, "at": datetime.now().isoformat(timespec="minutes")})
    except historydb.Locked:
        return _locked(h)
    except Exception:
        # Model and decoder errors may carry private text: log only that it failed.
        app.log.info("project question: local model unavailable")
        return h._json({"error": "Capy’s local model is unavailable right now. Try again in a moment."}, 503)
    finally:
        ASK_SLOT.release()
