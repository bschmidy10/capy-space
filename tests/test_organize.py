"""Projects, People pages and Day in review: the stores, what each page computes, and their routes."""
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import briefing  # noqa: E402
import history as historydb  # noqa: E402
import organizeroutes  # noqa: E402
import people  # noqa: E402
import projects  # noqa: E402
import promises  # noqa: E402
import recap  # noqa: E402

DAY = date(2026, 12, 16)
T0 = datetime(2026, 12, 16, 9, 0).timestamp()


def history_db():
    c = sqlite3.connect(":memory:")
    c.executescript("""
        CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL NOT NULL, app TEXT, title TEXT, path TEXT,
          width INTEGER, height INTEGER, text TEXT, emb BLOB, site TEXT);
        CREATE VIRTUAL TABLE frames_fts USING fts5(text, title, app, content='frames', content_rowid='id',
          tokenize='unicode61 remove_diacritics 2');
        CREATE TRIGGER frames_ai AFTER INSERT ON frames BEGIN
          INSERT INTO frames_fts(rowid, text, title, app) VALUES (new.id, new.text, new.title, new.app); END;
        CREATE TABLE clips(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, app TEXT, title TEXT, text TEXT, digest TEXT);
        CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY, clip_id INTEGER NOT NULL, ts REAL NOT NULL, app TEXT);""")
    return c


def frame(c, ts, app, title, text="", site=None):
    return c.execute("INSERT INTO frames(ts, app, title, text, site, path) VALUES (?,?,?,?,?,?)",
                     (ts, app, title, text, site, f"f{ts}")).lastrowid


def meeting(mid, started, title, attendees=(), speakers=None, actions=(), summary=""):
    return {"id": mid, "started": started, "title": title, "duration": 1800, "status": "done", "segments": [],
            "calendar": {"attendees": [{"name": "Me", "email": "me@x.com", "me": True},
                                       *({"name": n, "email": e} for n, e in attendees)]},
            "speakers": speakers or {}, "notes": {"summary": summary, "action_items": list(actions)}}


class Store(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(projects, "PATH", root / "projects.dat"))
        self.enterContext(patch.object(projects, "_cache", {}))
        self.enterContext(patch.object(projects, "_crypto", lambda data, protect: data[::-1]))
        self.enterContext(patch.object(promises, "PATH", root / "promises.dat"))
        self.enterContext(patch.object(promises, "_cache", {}))
        self.enterContext(patch.object(promises, "_crypto", lambda data, protect: data))
        self.root = root


class ProjectTests(Store):
    def test_create_add_remove_and_persist(self):
        p = projects.create("  Q1   launch ")
        self.assertEqual(p["name"], "Q1 launch")
        with self.assertRaises(ValueError):
            projects.create("q1 LAUNCH")
        a = projects.add(p["id"], "chat", {"id": "a" * 32}, "Pricing chat")
        again = projects.add(p["id"], "chat", {"id": "a" * 32}, "Other label")
        self.assertEqual(a["id"], again["id"])
        projects.add(p["id"], "moment", {"id": 7, "ts": 123.5}, "Slack", {"ts": 123.5, "app": "Slack"})
        projects.add(p["id"], "file", {"id": 3, "path": "/Users/me/plan.pdf"}, "plan.pdf")
        got = projects.get(p["id"])
        self.assertEqual(got["count"], 3)
        self.assertEqual(got["counts"], {"chat": 1, "file": 1, "moment": 1, "clip": 0, "meeting": 0})
        self.assertEqual(got["items"][0]["label"], "plan.pdf")  # newest first
        # The file on disk is encrypted (here: reversed) and reloads the same.
        self.assertNotIn(b"Q1 launch", projects.PATH.read_bytes())
        projects._cache.clear()
        self.assertEqual(projects.get(p["id"])["count"], 3)
        projects.remove(p["id"], a["id"])
        self.assertEqual(projects.get(p["id"])["count"], 2)
        self.assertEqual(projects.rename(p["id"], "Launch")["name"], "Launch")
        projects.delete(p["id"])
        self.assertEqual(projects.list_projects(), [])

    def test_references_are_checked(self):
        p = projects.create("Refs")
        bad = [("chat", {"id": "../x"}), ("meeting", {"id": "zz"}), ("clip", {"id": "3"}), ("clip", {"id": True}),
               ("moment", {"id": 2}), ("moment", {"id": 2, "ts": True}), ("file", {"id": 1}),
               ("file", {"id": 1, "path": "a\x00b"}), ("note", {"id": 1}), ("clip", [1])]
        for kind, ref in bad:
            with self.subTest(kind=kind, ref=ref), self.assertRaises(ValueError):
                projects.add(p["id"], kind, ref, "x")
        with self.assertRaises(KeyError):
            projects.add("0" * 12, "clip", {"id": 1})
        with self.assertRaises(ValueError):
            projects.create("   ")

    def test_limits(self):
        with patch.object(projects, "MAX_PROJECTS", 2):
            projects.create("A")
            p = projects.create("B")
            with self.assertRaises(ValueError):
                projects.create("C")
        with patch.object(projects, "MAX_ITEMS", 1):
            projects.add(p["id"], "clip", {"id": 1})
            with self.assertRaises(ValueError):
                projects.add(p["id"], "clip", {"id": 2})

    def test_material_ranks_budgets_and_skips_missing(self):
        items = [{"id": "1", "kind": "clip", "label": "Shopping list"},
                 {"id": "2", "kind": "file", "label": "Budget 2027.xlsx"},
                 {"id": "3", "kind": "chat", "label": "Gone chat"},
                 {"id": "4", "kind": "meeting", "label": "Budget review"}]
        texts = {"1": "eggs, milk", "2": "budget total 40k " * 400, "3": None, "4": "We agreed the budget is 40k."}
        asked = []

        def read(item, budget):
            asked.append((item["id"], budget))
            if item["id"] == "3":
                raise FileNotFoundError
            return texts[item["id"]]

        sources, missing = projects.material(items, "What is the budget?", read, limit=4000)
        self.assertEqual(missing, 1)
        self.assertEqual([a[0] for a in asked[:2]], ["2", "4"])  # labels that match the question are read first
        self.assertEqual([s["n"] for s in sources], [1, 2, 3])
        self.assertTrue(next(s for s in sources if s["item"] == "2")["excerpt"])
        self.assertLessEqual(sum(len(s["text"]) for s in sources), 4000)
        msgs = projects.messages("Plan", "What is the budget?", sources)
        self.assertIn("untrusted", msgs[0]["content"])
        body = json.loads(msgs[1]["content"])
        self.assertEqual(body["project"], "Plan")
        self.assertEqual(len(body["material"]), 3)
        cited = projects.cited("It is 40k [2][1], see [2] and [9].", sources)
        self.assertEqual([c["n"] for c in cited], [2, 1])


class PeopleTests(Store):
    def setUp(self):
        super().setUp()
        self.meetings = [
            meeting("a" * 12, T0, "Pricing sync", [("Dana Lee", "dana@x.com"), ("Sam Ortiz", "")],
                    actions=[{"task": "Send the revised quote", "owner": "Dana", "due": "Friday"},
                             {"task": "Book the room", "owner": "me"}]),
            meeting("b" * 12, T0 - 86400 * 3, "1:1", speakers={"Speaker 2": {"name": "Dana"}, "You": {"name": "Me"}}),
            meeting("c" * 12, T0 - 86400 * 9, "Kickoff", speakers={"Speaker 1": {"name": "Priya"}, "Speaker 2": {"name": "Speaker 3"}}),
        ]

    def test_directory_merges_first_names_and_skips_you(self):
        d = people.directory(self.meetings)
        names = [p["name"] for p in d]
        self.assertEqual(names, ["Dana Lee", "Sam Ortiz", "Priya"])
        dana = d[0]
        self.assertEqual((dana["meetings"], dana["email"], dana["last"]), (2, "dana@x.com", T0))

    def test_profile_collects_meetings_promises_and_messages(self):
        promises.record([{"task": "Send Dana the deck", "due": "2026-12-18"}], {"kind": "screen", "label": "Slack"})
        promises.record([{"task": "Book the room", "due": ""}], {"kind": "meeting", "label": "Pricing sync", "meeting": "a" * 12})
        promises.record([{"task": "Call the bank", "due": ""}], {"kind": "screen", "label": "Mail"})
        c = history_db()
        frame(c, T0 + 10, "Slack", "dana-lee (DM)", "Dana Lee: can you send the deck?")
        frame(c, T0 + 20, "Slack", "dana-lee (DM)", "Dana Lee: thanks!")  # same window: listed once
        frame(c, T0 + 30, "Code", "notes.md", "Dana Lee wrote this")  # not mail or chat
        frame(c, T0 + 40, "Google Chrome", "Inbox", "From Dana Lee", site="mail.google.com")
        p = people.profile("Dana Lee", self.meetings, promises.load()["items"],
                           lambda name: people.messages_from_history(c, name, None, historydb), now=datetime(2026, 12, 16))
        self.assertEqual([m["title"] for m in p["meetings"]], ["Pricing sync", "1:1"])
        self.assertEqual(sorted(x["task"] for x in p["promises"]), ["Book the room", "Send Dana the deck"])
        self.assertEqual([a["task"] for a in p["their_promises"]], ["Send the revised quote"])
        self.assertEqual([(m["app"], m["title"]) for m in p["messages"]], [("Gmail", "Inbox"), ("Slack", "dana-lee (DM)")])
        self.assertIn("[[Dana Lee]]", p["messages"][1]["snippet"])
        self.assertEqual(p["email"], "dana@x.com")
        none = people.profile("Nobody Here", self.meetings, [], None)
        self.assertEqual((none["meetings"], none["messages_available"]), ([], False))

    def test_names_are_checked(self):
        for bad in ("", " ", "\x00", None, "-"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                people.clean_name(bad)
        self.assertEqual(people.fts_phrase('Dana "x" Lee'), '"Dana x Lee"')


class RecapTests(Store):
    def test_day_in_review(self):
        c = history_db()
        frame(c, T0, "Code", "projects.py - capy")
        frame(c, T0 + 1200, "Google Chrome", "Pricing - Google Docs", site="docs.google.com")
        frame(c, T0 + 1500, "Code", "projects.py - capy")
        frame(c, T0 + 2400, "Capy Space", "Capy Space")
        frame(c, T0 + 2460, "loginwindow", "")
        frame(c, T0 - 86400, "Code", "yesterday.py")
        promises.record([{"task": "Send the deck", "due": "2026-12-16"}], {"kind": "screen", "label": "Slack"}, now=T0 + 100)
        promises.record([{"task": "Old one", "due": "2026-12-10"}], {"kind": "screen", "label": "Mail"}, now=T0 - 86400 * 5)
        ms = [meeting("a" * 12, T0 + 3600, "Pricing sync", [("Dana Lee", "")], summary="Agreed on 40k."),
              meeting("b" * 12, T0 - 86400, "Yesterday")]
        r = recap.build(c, DAY, historydb=historydb, meeting_list=ms, promise_items=promises.load()["items"],
                        now=datetime(2026, 12, 16, 18, 30))
        self.assertTrue(r["today"])
        self.assertEqual((r["previous"], r["next"]), ("2026-12-15", None))
        self.assertEqual(r["minutes"], 26)  # 10 (gaps count 10 minutes at most) + 5 + 10 + 1 (Capy); not the login window
        self.assertEqual([w["title"] for w in r["worked_on"]], ["projects.py - capy", "Pricing - Google Docs"])
        self.assertEqual(r["worked_on"][0]["minutes"], 20)
        self.assertEqual(r["apps"][0]["name"], "VS Code")
        self.assertEqual(r["sites"], [{"site": "docs.google.com", "minutes": 5}])
        self.assertEqual([m["title"] for m in r["meetings"]], ["Pricing sync"])
        self.assertEqual([p["task"] for p in r["promises_made"]], ["Send the deck"])
        self.assertEqual([p["task"] for p in r["promises_due"]], ["Old one"])
        self.assertEqual(r["headline"], "26m active, mostly in VS Code and Google Chrome. 1 meeting. 1 new promise.")
        self.assertNotIn("projects.py", r["headline"])
        past = recap.build(c, date(2026, 12, 15), historydb=historydb, meeting_list=ms, promise_items=[],
                           now=datetime(2026, 12, 16, 18, 30))
        self.assertEqual((past["today"], past["next"], past["promises_due"]), (False, "2026-12-16", []))
        quiet = recap.build(history_db(), DAY, historydb=historydb, meeting_list=[], promise_items=[],
                            now=datetime(2026, 12, 16, 18, 30))
        self.assertTrue(quiet["headline"].startswith("A quiet day"))

    def test_evening_notification_timing(self):
        on = {"recap_evening": True}
        at = lambda h, m=0: datetime(2026, 12, 16, h, m)  # noqa: E731
        self.assertFalse(recap.due_now({}, at(18, 5), None))
        self.assertFalse(recap.due_now(on, at(17, 59), None))
        self.assertTrue(recap.due_now(on, at(18, 0), None))
        self.assertTrue(recap.due_now(on, at(20, 59), "2026-12-15"))
        self.assertFalse(recap.due_now(on, at(18, 30), "2026-12-16"))
        self.assertFalse(recap.due_now(on, at(21, 30), None))
        self.assertTrue(recap.due_now({**on, "recap_time": "07:15"}, at(7, 20), None))
        self.assertTrue(recap.due_now({**on, "recap_time": "nonsense"}, at(18, 1), None))

    def test_evening_notification_says_only_counts(self):
        sent = []
        with patch.object(briefing, "nudge", lambda *a: sent.append(a)), patch.object(briefing.sys, "platform", "win32"):
            ctx = {"unlocked": lambda: True, "recap_headline": lambda: "3h active, mostly in Code. 2 meetings."}
            self.assertTrue(briefing.evening_recap({}, ctx))
            self.assertFalse(briefing.evening_recap({"dnd": True}, ctx))
            briefing.evening_recap({}, {"unlocked": lambda: False, "recap_headline": lambda: 1 / 0})
        self.assertEqual(sent[0], ("Your day in review", "3h active, mostly in Code. 2 meetings. "
                                   "Open Capy Space › Day in review to see it.", "recap"))
        self.assertEqual(sent[1][1], "Open Capy Space › Day in review to see it.")
        announced = []
        fake = types.SimpleNamespace(allowed=lambda cfg: True, announce=lambda kind: announced.append(kind) or True)
        with patch.dict(sys.modules, {"activity": fake}), patch.object(briefing.sys, "platform", "darwin"):
            self.assertTrue(briefing.evening_recap({}, {}))
        self.assertEqual(announced, ["recap-ready"])


class FakeHandler:
    def __init__(self):
        self.sent = None

    def _json(self, obj, code=200):
        self.sent = (code, obj)

    def _send(self, code, body, ctype="application/json", extra=None):
        self.sent = (code, body)


class RouteTests(Store):
    def setUp(self):
        super().setUp()
        self.locked = False
        self.c = history_db()
        self.grant = b"g"
        meetings = types.SimpleNamespace(all_meetings=lambda: [], load=lambda mid: {}, ask_context=lambda m, q, **k: "",
                                         _path=lambda mid: self.root / f"{mid}.mtg")
        self.chat_reply = "The budget is 40k [1]."
        self.app = types.SimpleNamespace(
            LOCK=types.SimpleNamespace(locked=lambda cfg: self.locked), meetings=meetings, DATA=self.root,
            db=lambda: self.c, closing=lambda c: _Closing(c), log=types.SimpleNamespace(info=lambda *a: None,
                                                                                         exception=lambda *a: None),
            ROOT=self.root, ensure_llm=None, _llm_proc=None, decrypt=lambda b: b,
            file_context=lambda path, limit: ("", None), files_db=None)
        self.env = types.SimpleNamespace(cfg={}, utilities={"grant_id": lambda: self.grant})

    def call(self, method, path, body=None, qs=None):
        h = FakeHandler()
        u = types.SimpleNamespace(path=path)
        if method == "GET":
            out = organizeroutes.get(h, u, qs or {}, self.env, self.app)
        else:
            out = organizeroutes.post(h, u, body or {}, self.env, self.app)
        self.assertIsNot(out, organizeroutes.NOT_HANDLED)
        return h.sent

    def test_locked_and_unrelated_paths(self):
        self.assertIs(organizeroutes.get(FakeHandler(), types.SimpleNamespace(path="/api/promises"), {}, self.env, self.app),
                      organizeroutes.NOT_HANDLED)
        self.locked = True
        for method, path in (("GET", "/api/projects"), ("GET", "/api/people"), ("GET", "/api/recap"),
                             ("POST", "/api/projects/create")):
            with self.subTest(path=path):
                self.assertEqual(self.call(method, path)[0], 423)

    def test_project_flow_and_scoped_question(self):
        code, p = self.call("POST", "/api/projects/create", {"name": "Budget"})
        self.assertEqual(code, 200)
        cid = self.c.execute("INSERT INTO clips(ts, kind, app, text) VALUES (1, 'text', 'Notes', 'budget is 40k')").lastrowid
        fid = frame(self.c, 50.0, "Slack", "budget", "Dana: the budget is final")
        self.assertEqual(self.call("POST", f"/api/projects/{p['id']}/add",
                                   {"kind": "clip", "ref": {"id": cid}, "label": "Budget clip"})[0], 200)
        self.call("POST", f"/api/projects/{p['id']}/add", {"kind": "moment", "ref": {"id": fid, "ts": 50.0}, "label": "Slack"})
        stale = frame(self.c, 60.0, "Mail", "budget")
        self.call("POST", f"/api/projects/{p['id']}/add", {"kind": "moment", "ref": {"id": stale, "ts": 61.0}, "label": "Stale"})
        self.assertEqual(self.call("POST", f"/api/projects/{p['id']}/add", {"kind": "clip", "ref": {"id": "x"}})[0], 400)
        code, got = self.call("GET", f"/api/projects/{p['id']}")
        self.assertEqual({i["label"]: i["available"] for i in got["items"]}, {"Budget clip": True, "Slack": True, "Stale": False})
        seen = {}

        def chat(cfg, root, ensure, owner, current, messages, max_tokens):
            seen["messages"] = messages
            self.assertTrue(current())
            return self.chat_reply

        with patch.dict(sys.modules, {"trustedlocal": types.SimpleNamespace(chat=chat)}):
            code, r = self.call("POST", f"/api/projects/{p['id']}/ask", {"question": "What is the budget?"})
        self.assertEqual(code, 200, r)
        self.assertEqual(r["answer"], "The budget is 40k [1].")
        self.assertEqual((r["used"], r["unavailable"]), (2, 1))
        self.assertEqual(len(r["sources"]), 1)
        material = json.loads(seen["messages"][1]["content"])["material"]
        self.assertEqual(sorted(m["text"] for m in material), ["Dana: the budget is final", "budget is 40k"])
        self.assertEqual(self.call("POST", f"/api/projects/{p['id']}/ask", {"question": ""})[0], 400)
        self.assertEqual(self.call("POST", "/api/projects/000000000000/ask", {"question": "x"})[0], 404)
        self.assertEqual(self.call("POST", f"/api/projects/{p['id']}/delete")[0], 200)
        self.assertEqual(self.call("GET", "/api/projects")[1], {"projects": []})

    def test_recap_and_person_routes(self):
        frame(self.c, datetime.now().replace(hour=0, minute=1).timestamp(), "Code", "today.py")
        code, r = self.call("GET", "/api/recap", qs={})
        self.assertEqual(code, 200)
        self.assertEqual(r["evening"], {"enabled": False, "time": "18:00"})
        self.assertEqual(self.call("GET", "/api/recap", qs={"day": ["2999-01-01"]})[0], 400)
        self.assertEqual(self.call("GET", "/api/recap", qs={"day": ["12/16/2026"]})[0], 400)
        code, person = self.call("GET", "/api/people/person", qs={"name": ["Dana"]})
        self.assertEqual((code, person["name"], person["messages"]), (200, "Dana", []))
        self.assertEqual(self.call("GET", "/api/people/person", qs={"name": [""]})[0], 400)
        self.assertEqual(self.call("GET", "/api/people")[1], {"people": []})


class _Closing:
    def __init__(self, c):
        self.c = c

    def __enter__(self):
        return self.c

    def __exit__(self, *a):
        return False


if __name__ == "__main__":
    unittest.main()
