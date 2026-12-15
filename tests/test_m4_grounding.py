"""Offline M4 entry-point, evidence, capability and privacy regressions."""
from contextlib import nullcontext
import copy
from datetime import date, datetime, time as game_time, timedelta
import hashlib
import io
import json
import os
import sqlite3
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def setUpModule():
    global mr, web, backend, convo, agent
    temp = tempfile.TemporaryDirectory(prefix="capy-m4-")
    unittest.addModuleCleanup(temp.cleanup)
    env = patch.dict(os.environ, LOCALAPPDATA=temp.name, MYRECALL_ROOT=str(Path(temp.name) / "MyRecall"),
                     USERPROFILE=temp.name)
    env.start()
    unittest.addModuleCleanup(env.stop)
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in ("myrecall", "websearch", "sim", "agent", "convo", "llmbackend"):
        sys.modules.pop(name, None)
    import myrecall as mr
    import websearch as web
    import llmbackend as backend
    import convo
    import agent
    # This suite checks web routing with synthetic providers, under the off policy.
    setting = patch.object(web.shieldpolicy, "_state", return_value=(False, "fixture"))
    setting.start()
    unittest.addModuleCleanup(setting.stop)
    unittest.addModuleCleanup(web.STORE.c.close)


class WindowsHelloDuration(unittest.TestCase):
    def setUp(self):
        self.granted = False
        self.broker = SimpleNamespace(active=lambda: self.granted,
                                      unlock=Mock(side_effect=self.verify), revoke=Mock(side_effect=self.revoke))
        self.enterContext(patch.dict(sys.modules, hello_session=self.broker))
        # The Windows Hello broker, on any OS: the platform layer's unlocker talks to the fake broker above.
        import capyplatform as cp
        broker = self.broker

        class BrokerUnlock(cp.Unlocker):
            name = "Windows Hello"

            def check(self):
                return cp.AVAILABLE

            def _ps(self, *args):  # hello.ps1 on Windows; patched by the confirmation test
                return cp.VERIFIED

            def verify(self, message):
                return self._ps("verify", message)

            def session_active(self):
                return broker.active()

            def session_unlock(self):
                return broker.unlock()

            def session_revoke(self):
                broker.revoke()

            def session_grant(self):
                return b"grant" if broker.active() else None
        previous = cp.use(cp.Platform("test", None, None, None, BrokerUnlock()))
        self.addCleanup(cp.use, previous)
        self.protection = mr.HelloLock()
        self.protection.available = "Available"
        self.cfg = dict(mr.DEFAULT_CONFIG)

    def verify(self):
        self.granted = True
        return "Verified"

    def revoke(self):
        self.granted = False

    def test_session_survives_app_restart_and_relocks_on_session_end(self):
        self.assertEqual(0, self.cfg["lock_minutes"])
        self.assertTrue(self.protection.locked(self.cfg))
        self.assertTrue(self.protection.unlock(self.cfg)["unlocked"])
        restarted = mr.HelloLock()
        restarted.available = "Available"
        with patch.object(mr.time, "monotonic", return_value=10**12):
            self.assertFalse(restarted.locked(self.cfg))
            self.assertIsNone(restarted.status(self.cfg)["minutes_left"])
            self.assertTrue(restarted.unlock(self.cfg)["unlocked"])
        self.broker.unlock.assert_called_once()
        self.revoke()
        self.assertTrue(restarted.locked(self.cfg))
        self.assertTrue(self.protection.locked(self.cfg))

    def test_manual_lock_and_cancel_do_not_leave_a_grant(self):
        self.protection.unlock(self.cfg)
        self.protection.lock()
        self.assertFalse(self.granted)
        self.broker.unlock.side_effect = lambda: "Canceled"
        self.assertFalse(self.protection.unlock(self.cfg)["unlocked"])
        self.assertTrue(self.protection.locked(self.cfg))

    def test_manual_lock_during_confirmation_cancels_the_returned_grant(self):
        def interrupted():
            self.protection.lock()
            return self.verify()
        self.broker.unlock.side_effect = interrupted
        self.assertFalse(self.protection.unlock(self.cfg)["unlocked"])
        self.assertTrue(self.protection.locked(self.cfg))
        self.assertFalse(self.granted)

    def test_configured_timer_and_repeated_status_do_not_extend_it(self):
        self.cfg["lock_minutes"] = 17
        with patch.object(mr.time, "monotonic", return_value=100):
            self.assertTrue(self.protection.unlock(self.cfg)["unlocked"])
        with patch.object(mr.time, "monotonic", return_value=160):
            self.assertEqual(16, self.protection.status(self.cfg)["minutes_left"])
            self.protection.unlock(self.cfg)
        with patch.object(mr.time, "monotonic", return_value=1120):
            self.assertTrue(self.protection.locked(self.cfg))
        self.broker.unlock.assert_called_once()

    def test_apply_preserves_existing_timeouts_and_rejects_invalid_session_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"lock_minutes": 37}', encoding="utf-8")
            cfg = dict(self.cfg, lock_minutes=37)
            with patch.object(mr, "CONFIG_PATH", path), patch.object(mr, "get_prefs", return_value={}), \
                    patch.object(mr.LOCK, "lock") as revoke:
                for value in (-1, False, 0.1, 241, "forever", None):
                    self.assertEqual([], mr.set_prefs(cfg, {"lock_minutes": value})["changed"])
                self.assertEqual(37, json.loads(path.read_text())["lock_minutes"])
                revoke.assert_not_called()
                self.assertEqual(["lock_minutes"], mr.set_prefs(cfg, {"lock_minutes": 0})["changed"])
                self.assertEqual(0, json.loads(path.read_text())["lock_minutes"])
                revoke.assert_called_once()

    def test_unknown_availability_and_fresh_confirmation(self):
        self.protection.available = None
        self.assertTrue(self.protection.locked(self.cfg))
        self.protection.available = "DeviceBusy"
        self.assertTrue(self.protection.locked(self.cfg))
        self.protection.available = "Available"
        self.protection.unlock(self.cfg)
        with patch.object(mr.capyplatform.current().unlock, "_ps", return_value="Canceled") as verifier:
            self.assertFalse(self.protection.confirm())
            self.assertEqual("verify", verifier.call_args.args[0])

class Grounding(unittest.TestCase):

    # Each row specifies the minibar and Hub entry points respectively.
    WEATHER_ROUTES = (
        ("What was the temperature in Harbor City yesterday?", "web", "chat"),
        ("Tell me what the weather was in Denver last night.", "web", "chat"),
        ("I was wondering what the temperature was in Denver yesterday.", "web", "chat"),
        ("I was wondering what forecast I read yesterday.", "recall", "recall"),
        ("Did it rain in Seattle yesterday?", "web", "chat"),
        ("How cold was it in Denver last week?", "web", "chat"),
        ("Seattle rainfall yesterday", "web", "chat"),
        ("What was the wind speed in Seattle on Tuesday?", "web", "chat"),
        ("What was the weather like on my trip yesterday?", "recall", "recall"),
        ("What did the forecast I opened yesterday say?", "recall", "recall"),
        ("Which forecast did we look at in Seattle last night?", "recall", "recall"),
        ("What did my thermostat record yesterday?", "recall", "recall"),
        ("What was the temperature on the screen yesterday?", "recall", "recall"),
        ("Was it raining in the screenshot I saved?", "recall", "recall"),
        ("What was the temperature in the photo from yesterday?", "recall", "recall"),
        ("What was the score of the rain-delayed game yesterday?", "web", "chat"),
        ("What was on my screen yesterday?", "recall", "recall"),
        ("What was the temperature in my weather notes?", "files", "askfiles"),
    )

    def test_historical_weather_routes_in_minibar(self):
        self.assertIsNone(web.historical_weather_route("What was the score of the rain-delayed game yesterday?"))
        for q, expected, _ in self.WEATHER_ROUTES:
            for allow_web in (False, True):
                with self.subTest(q=q, allow_web=allow_web):
                    self.assertEqual(mr.quick_route(q, self.turn, allow_web=allow_web), expected)

    def test_historical_public_weather_abstains_before_forecast_or_recall(self):
        with patch.object(web, "fetch", side_effect=AssertionError("historical question reached a provider")), \
             patch.object(mr, "life_sources", side_effect=AssertionError("public question reached Recall")):
            for path in ("/api/quick", "/api/webchat"):
                q = "What was the wind speed in Seattle on Tuesday?"
                status, raw, _ = self.http(path, {"q": q, "messages": [{"role": "user", "content": q}], "events": True})
                self.assertEqual(status, 200)
                rows = [json.loads(line) for line in raw.splitlines()]
                self.assertIn("historical observations", "".join(row.get("t", "") for row in rows))
        with patch.object(web, "grounded_lookup", side_effect=AssertionError("private question reached web lookup")):
            for q, route, _ in self.WEATHER_ROUTES:
                if route == "recall" and ("forecast" in q or "screen" in q):
                    self.assertIsNone(mr.public_answer(self.cfg, q, previous=self.turn))

    def test_historical_weather_routes_in_hub(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the production Hub route")
        fixture = Path(__file__).parent / "agent_pilot_fixtures" / "hub.cjs"
        result = subprocess.run([node, str(fixture), str(APP / "web")],
                                input=json.dumps({"routeQuestions": [row[0] for row in self.WEATHER_ROUTES]})+"\n",
                                capture_output=True, text=True, check=True, timeout=15)
        routes = json.loads(result.stdout)["routes"]
        self.assertEqual(len(routes), len(self.WEATHER_ROUTES))
        for (q, _, expected), actual in zip(self.WEATHER_ROUTES, routes):
            with self.subTest(q=q):
                self.assertEqual(actual, expected)

    def test_dated_score_queries_the_requested_schedule_with_resolved_ids(self):
        teams = {"blue": [{"id": "7", "league": "baseball"}], "gold": [{"id": "8", "league": "baseball"}]}
        game = {"id":"event", "league":"baseball", "date":"2025-05-09T19:00:00Z",
                "state":"post", "completed":True,
                "home":{"id":"8","full":"Golden Cranes","score":"2"},
                "away":{"id":"7","full":"Blue Jays","score":"5"}}
        with patch.object(web, "team_index", return_value=teams), patch.object(web, "scoreboard", return_value=[game]) as get:
            info = web.dated_score_evidence("Fixture final score", ["Blue","Gold"], "2025-05-09")
            league, date = get.call_args.args
            self.assertEqual((league,date.date().isoformat()), ("baseball","2025-05-09"))
            receipt = agent._score_receipt(["Blue","Gold"],"2025-05-09", info)
            self.assertEqual(receipt["event_id"], "event")
            self.assertIsNone(agent._score_receipt(["Blue","Gold"],"2025-05-08", info))
            teams["blue"].append({"id":"6","league":"baseball"})
            self.assertEqual(web.dated_score_evidence("Fixture final score", ["Blue","Gold"],"2025-05-09")["cards"], [])
            self.assertEqual(get.call_count, 1)
            self.assertNotIn("requested_alias", game["away"])

    def setUp(self):
        self.cfg = dict(mr.DEFAULT_CONFIG, capy_memory=False, capy_learn=False, screen_aware=False, llm_autostart=False)
        self.lock = self.enterContext(patch.object(mr.LOCK, "locked", return_value=False))
        for obj, method in ((web._S, "get"), (mr, "ensure_llm"), (mr, "ensure_deep")):
            self.enterContext(patch.object(obj, method, side_effect=AssertionError("live dependency")))
        self.enterContext(patch.object(web, "spec", return_value={}))
        self.team = {"id": "11", "name": "River Otters", "league": "nba"}
        self.game = {"id": "77", "league": "nba", "date": "2020-04-10T20:00:00Z", "completed": True,
                     "state": "post", "home": {"id": "11", "score": "72", "winner": True, "postgame_record": "8-4"},
                     "away": {"id": "22", "score": "69", "winner": False}}
        self.turn = "a" * 32
        web.STORE.put("turn:" + self.turn, {"kind": "sports", "team": self.team, "event": self.game})
        self.work = []
        self.ps = [{"name": "Gallery.txt", "text": "The exhibit sponsor is Alder."},
                   {"name": "Gallery.txt", "text": "The exhibit opens on May 14."}]

    def http(self, path, body=None, token="test", db=None):
        state = Mock(last_capture=None, last_skip_reason=None)
        state.get.return_value = False
        handler = mr.make_handler(self.cfg, state, None, "test", threading.Event())
        h = handler.__new__(handler)
        data = json.dumps(body).encode()
        h.path, h.wfile, h.rfile = path, io.BytesIO(), io.BytesIO(data)
        h.headers = {"Host": "localhost", "X-MyRecall": "1", "X-MyRecall-Token": token, "Content-Length": str(len(data))}
        h.send_response, h.send_header, h.end_headers = Mock(), Mock(), Mock()
        with patch.object(mr, "db", return_value=db) if db is not None else nullcontext():
            (h.do_GET if body is None else h.do_POST)()
        return h.send_response.call_args.args[0], h.wfile.getvalue().decode(), dict(c.args for c in h.send_header.call_args_list)

    def test_score_plugin_keeps_followups_on_the_verified_event(self):
        import scorefeed
        today = date.today()
        played = today - timedelta(days=1)
        away = {"id": "4", "name": "Bulls", "full": "Chicago Bulls", "abbr": "CHI",
                "winner": True, "score": "108", "record": "14-5", "postgame_record": "11-5"}
        home = {"id": "9", "name": "Knicks", "full": "New York Knicks", "abbr": "NYK",
                "winner": False, "score": "101", "record": "9-8"}
        game = {"id": "77", "league": "nba", "source": "ESPN",
                "date": datetime.combine(played, game_time(18)).astimezone().isoformat(),
                "local_date": played.isoformat(), "state": "post", "completed": True, "detail": "Final",
                "home": home, "away": away, "fetched_at": time.time(), "stale": False}
        snapshot = {"live": True, "healthy": True, "today": today.isoformat(), "leagues": ["nba"], "games": [game],
                    "feeds": {"nba": {"start_date": played.isoformat(), "end_date": today.isoformat(),
                                      "fetched_at": game["fetched_at"], "stale": False}}}
        with patch.object(web.shieldpolicy, "_state", return_value=(True, "fixture")), \
                patch.object(scorefeed, "snapshot", side_effect=AssertionError("read saved scores")), \
                patch.object(scorefeed, "live_snapshot", return_value=snapshot) as fetch_live, \
                patch.object(web, "grounded_lookup", side_effect=AssertionError("unexpected network route")):
            first = {"messages": [{"role": "user", "content": "Did the Bulls win last night?"}]}
            status, raw, _ = self.http("/api/webchat", first)
            self.assertEqual(status, 200)
            events = [json.loads(line) for line in raw.splitlines()]
            answer = "".join(e.get("t", "") for e in events)
            self.assertIn("won", answer.lower())
            self.assertIn("108", answer)
            self.assertIn("ESPN live request", answer)
            meta = next(e["web"] for e in events if "web" in e)
            self.assertEqual("scoreboard", meta["kind"])
            self.assertIsInstance(meta["turn"], str)
            status, raw, _ = self.http("/api/quick", {"q": "What was their record after that game?",
                                                      "previous_turn": meta["turn"], "events": True})
            self.assertEqual(status, 200)
            answer = "".join(json.loads(line).get("t", "") for line in raw.splitlines())
            self.assertIn("11-5", answer)
            self.assertNotIn("14-5", answer)
            self.assertIn("ESPN", answer)

            home["winner"] = True
            question = "Did they win last night?"
            record_question = "What was their record after that game?"
            for path, q in (("/api/webchat", question), ("/api/quick", record_question)):
                status, raw, _ = self.http(path, {"q": q, "messages": [{"role": "user", "content": q}],
                    "previous_turn": meta["turn"], "events": True})
                self.assertEqual(status, 200)
                answer = "".join(json.loads(line).get("t", "") for line in raw.splitlines())
                self.assertIn("Conflicting result", answer)
                self.assertNotRegex(answer, r"\b(?:won|lost|108|101|11-5)\b")
            conversation = convo.Conversation()
            conversation.configure({"cfg": self.cfg, "route": mr.quick_route, "locked": lambda: False,
                                    "grounded_web": lambda q, prev, deep: mr.public_answer(self.cfg, q, prev, deep)})
            conversation.previous_turn = meta["turn"]
            conversation._say = lambda text: conversation.turns.append({"who": "ai", "text": text})
            conversation._respond(question)
            spoken = conversation.turns[-1]["text"]
            self.assertIn("Conflicting result", spoken)
            self.assertNotRegex(spoken, r"\b(?:won|lost|108|101|11-5)\b")
            self.assertEqual(fetch_live.call_count, 5)

    def test_live_feed_failure_reaches_chat_minibar_and_voice_without_fallback(self):
        import scorefeed
        unavailable = {"live": True, "healthy": True, "leagues": ["nba"], "games": [],
                       "feeds": {"nba": {"error": "Feed unavailable"}}}
        with patch.object(web.shieldpolicy, "_state", return_value=(True, "fixture")), \
                patch.object(scorefeed, "snapshot", side_effect=AssertionError("read saved scores")), \
                patch.object(scorefeed, "live_snapshot", return_value=unavailable) as fetch_live, \
                patch.object(web, "grounded_lookup", side_effect=AssertionError("a score question reached the web")):
            question = "What are the live NBA scores?"
            for path in ("/api/webchat", "/api/quick"):
                response, raw, _ = self.http(path, {"q": question, "events": True,
                    "messages": [{"role": "user", "content": question}]})
                self.assertEqual(response, 200)
                events = [json.loads(line) for line in raw.splitlines()]
                answer = "".join(event.get("t", "") for event in events)
                self.assertIn("couldn't get a live scoreboard", answer)
                self.assertIn("ESPN live request", answer)
            conversation = convo.Conversation()
            conversation.configure({"cfg": self.cfg, "route": mr.quick_route, "locked": lambda: False,
                                    "grounded_web": lambda q, prev, deep: mr.public_answer(self.cfg, q, prev, deep)})
            conversation._say = lambda text: conversation.turns.append({"who": "ai", "text": text})
            conversation._respond(question)
            self.assertIn("couldn't get a live scoreboard", conversation.turns[-1]["text"])
            self.assertEqual(fetch_live.call_count, 3)

    def test_office_term_followup_survives_chat_and_quick_ndjson(self):
        sources = [{"title": "Cedar Works - Wikidata", "url": "https://example.invalid/cedar", "site": "example.invalid"}]
        fact = {"answer": "Cedar Works' CEO is Dana Vale (since 2024). [1]", "context": "Cedar Works CEO: Dana Vale.",
                "sources": sources, "facts": {"entity":"Cedar Works","role":"CEO","who":"Dana Vale","since":"2024"}}
        with patch.object(web, "find_teams", return_value=[]), patch.object(web, "wikidata_fact", return_value=fact) as fetch:
            status, raw, _ = self.http("/api/webchat", {"messages":[{"role":"user","content":"Who is the CEO of Cedar Works?"}]})
            self.assertEqual(status, 200)
            rows = [json.loads(line) for line in raw.splitlines()]
            turn = next(row["web"]["turn"] for row in rows if "web" in row)
            self.assertRegex(turn, r"^[a-f0-9]{32}$")
            for path in ("/api/quick", "/api/webchat"):
                q = "When did they take office?"
                status, raw, _ = self.http(path, {"q":q, "events":True, "previous_turn":turn,
                                                  "messages":[{"role":"user","content":q}]})
                self.assertEqual(status, 200)
                rows = [json.loads(line) for line in raw.splitlines()]
                self.assertIn("Dana Vale's current term as CEO of Cedar Works began in 2024. [1]",
                              "".join(row.get("t", "") for row in rows))
                meta = next(row.get("web") or row.get("grounding") for row in rows if "web" in row or "grounding" in row)
                self.assertEqual(meta["turn"], turn)
            fetch.assert_called_once()

    @patch("scoreanswers.live_answer", return_value=None)
    def test_general_web_chat_mini_voice_same_event_and_current_record(self, _live_answer):
        previous = self.turn
        with patch.object(web, "team_info", return_value={"record": "18-9"}) as current:
            for path in ("/api/webchat", "/api/quick"):
                for q, expected in [("What was their record afterward?", "8-4"), ("And their record now?", "18-9")]:
                    body = {"q": q, "messages": [{"role": "user", "content": q}], "events": True, "previous_turn": previous}
                    status, raw, _ = self.http(path, body)
                    self.assertEqual(status, 200)
                    events = [json.loads(line) for line in raw.splitlines()]
                    self.assertIn(expected, "".join(e.get("t", "") for e in events))
                    meta = next(e.get("grounding") or e.get("web") for e in events if "grounding" in e or "web" in e)
                    self.assertEqual(meta["work"], [])
                    previous = meta["turn"]
            c = convo.Conversation()
            c.previous_turn = self.turn
            c.configure({"cfg": self.cfg, "route": mr.quick_route, "locked": lambda: False,
                         "grounded_web": lambda q, prev, deep: mr.public_answer(self.cfg, q, prev, deep)})
            c._say = lambda t: c.turns.append({"who": "ai", "text": t})
            c._respond("What was their record afterward?")
            self.assertIn("8-4", c.turns[-1]["text"])
            self.assertEqual(current.call_count, 2)

    def test_win_loss_tally_uses_date_without_inference(self):
        decide = Mock(side_effect=AssertionError("An explicit statistic needs no model"))
        with patch.object(web, "team_info", return_value={"record":"12-6"}) as current:
            for question, record in [("Their win-loss tally afterward?", "8-4"), ("Their win loss tally now?", "12-6")]:
                info = web.grounded_lookup(web.resolve_request(question, self.turn), self.cfg, decide=decide)
                self.assertIn(record, info["answer"])
                self.assertEqual(info["work"], [])
            self.assertEqual(current.call_count, 1)
            decide.assert_not_called()

    @patch("scoreanswers.live_answer", return_value=None)
    def test_general_web_missing_record_second_source_must_match_event_and_team(self, _live_answer):
        other = copy.deepcopy(self.game)
        self.game["home"]["postgame_record"] = None
        for key, wrong in [("id", "999"), ("date", "2019-04-10T20:00:00Z"), ("league", "mlb")]:
            with self.subTest(key=key), patch.object(web, "scoreboard", return_value=[dict(other, **{key: wrong})]) as board:
                info = mr.public_answer(self.cfg, "What was their record afterward?", self.turn)
                self.assertEqual(info["outcome"], "absent_evidence")
                board.assert_called_once()
        with patch.object(web, "scoreboard", return_value=[other]) as board:
            self.assertIn("8-4", mr.public_answer(self.cfg, "Their record afterward?", self.turn)["answer"])
            board.assert_called_once()

    @patch("scoreanswers.live_answer", return_value=None)
    def test_general_web_history_cannot_override_new_date_or_forge_evidence(self, _live_answer):
        for question, prior in [("Their record after a different game?", self.turn), ("Their record now?", {"team": self.team}),
                                ("What was their record afterward?", None)]:
            self.assertEqual(mr.public_answer(self.cfg, question, prior)["outcome"], "ambiguous_identity")
        self.assertEqual(mr.public_answer(dict(self.cfg, web_auto=False), "Their record now?", self.turn)["outcome"], "source_disabled")

    def test_paraphrase_and_multipart_keep_separate_citations(self):
        choose = lambda question, choices, work: choices[1]
        with patch.object(mr, "local_decider", return_value=choose):
            for q in ("Who is funding the exhibit?", "Who is funding the exhibit and when does it open?"):
                result = mr.file_answer(self.cfg, q, self.ps)
                self.assertIn("sponsor is Alder. [1]", result["answer"])
                if "when" in q:
                    self.assertIn("May 14. [2]", result["answer"])
                self.assertEqual(result["outcome"], "quoted")

    def test_file_partial_conflict_missing_and_lock(self):
        with patch.object(mr, "local_decider", return_value=lambda q, choices, w: choices[1]):
            result = mr.file_answer(self.cfg, "Who is funding the exhibit and what is the exhibit fee?", self.ps)
            self.assertEqual(result["outcome"], "partial")
            self.assertIn("[1]", result["answer"])
            self.assertIn("couldn't find", result["answer"])
            more = self.ps + [{"name": "Other.txt", "text": "The exhibit sponsor is Birch."}]
            self.assertEqual(mr.file_answer(self.cfg, "Who funds the exhibit?", more)["outcome"], "conflicting_evidence")
        self.lock.return_value = True
        with patch.object(mr, "files_passages", side_effect=AssertionError("read while locked")):
            self.assertEqual(mr.indexed_answer(self.cfg, None, "Which file?")["outcome"], "locked")
            self.assertEqual(self.http("/api/quick", {"q": "summarize", "file": "synthetic.txt"})[0], 423)

    def test_ignored_schema_invalid_index_then_one_repair(self):
        endpoint = {"url": "http://127.0.0.1:9/v1", "model": "tiny", "attribution": {}}
        backend._schema_cache.clear()
        out = iter([{"choice": 0}, {"choice": True}, {"choice": 1}])
        def complete(ep, prompt, schema, work, phase, profile):
            work.append({"phase": phase, "schema": schema})
            return next(out)
        with patch.object(backend, "_completion", side_effect=complete):
            answer = backend.bounded_choice("fixture", ["a", "b"], lambda n: endpoint, self.work)
        self.assertEqual(answer, "b")
        self.assertEqual([e["phase"] for e in self.work], ["schema_probe", "decision", "repair"])
        self.assertIsNone(self.work[-1]["schema"])

    def test_enforced_schema_and_off_device_refusal(self):
        endpoint = {"url": "http://127.0.0.1:8/v1", "model": "other", "attribution": {}}
        backend._schema_cache.clear()
        def complete(ep, prompt, schema, work, phase, profile):
            self.assertIsNotNone(schema)
            return {"choice": schema["properties"]["choice"]["enum"][0]}
        with patch.object(backend, "_completion", side_effect=complete) as calls:
            self.assertEqual(backend.bounded_choice("test", ["ok"], lambda n: endpoint, []), "ok")
            self.assertEqual(calls.call_count, 2)
            self.assertIsNone(backend.bounded_choice("test", ["ok"], lambda n: dict(endpoint, url="https://external.invalid"), []))
            self.assertEqual(calls.call_count, 2)

    def test_attribution_uses_dispatched_command(self):
        proc = SimpleNamespace(args=["llama-server.exe", "-m", "small-Q4_K_M.gguf", "-ngl", "0", "-c", "2048"],
                               poll=lambda: None)
        info = backend.attribution(proc, "served-alias")
        self.assertEqual((info["backend"], info["device"], info["quantization"], info["context"]),
                         ("llamacpp", "CPU", "Q4_K_M", "2048"))
        self.assertEqual(info["model"], "served-alias")
        self.assertIsNone(backend.attribution(None, "external-alias")["device"])

    def test_locked_agent_status_decline_stop_and_voice_transcript(self):
        self.lock.return_value = True
        secret = "PRIVATE-FIXTURE-RECEIPT"
        run = Mock(run_id="active")
        run.public.return_value = {"run_id": "active", "state": "waiting", "task": secret, "receipts": [secret],
                                   "summary": secret, "steps": [secret], "pending": {"id": "active:1", "describe": secret}}
        run.decide.return_value = True
        with patch.object(agent, "CURRENT", run):
            for path, body in [("status", None), ("stop", {"run_id": "active"}),
                               ("decide", {"approve": False, "decision_id": "active:1"})]:
                status, raw, _ = self.http("/api/agent/" + path, body)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw), {"run_id": "active", "state": "waiting", "steps": []})
            run.decide.assert_called_once_with(False, None, decision_id="active:1")
            self.assertEqual(self.http("/api/agent/decide", {"approve": True, "decision_id": "active:1"})[0], 423)
        with patch.object(convo.CONVO, "status", return_value={"active": True, "state": "listening", "turns": [secret],
                                                              "partial": secret}), patch.object(mr, "deep_available", return_value=False):
            status, raw, _ = self.http("/api/convo/status")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["turns"], [])
            self.assertNotIn(secret, raw)

    def test_stale_approval_and_stop(self):
        run = Mock(run_id="B")
        run.public.return_value = {"state": "waiting"}
        run.decide.return_value = False
        with patch.object(agent, "CURRENT", run):
            self.assertEqual(self.http("/api/agent/stop", {"run_id": "A"})[0], 409)
            run.stop.assert_not_called()
            self.assertEqual(self.http("/api/agent/decide", {"approve": True, "decision_id": "A:1"})[0], 409)
            self.assertEqual(self.http("/api/agent/decide", {"approve": "false", "decision_id": "B:1"})[0], 400)
        with patch.object(agent, "CURRENT", None):
            self.assertEqual(self.http("/api/agent/stop", {"run_id": "A"})[0], 409)

    def test_experimental_ambiguity_requires_observed_profile_on_every_attempt(self):
        identity = {"model": "tiny-Q4.gguf", "artifact": "tiny-Q4.gguf", "backend": "llamacpp",
                    "quantization": "Q4", "device": "CPU"}
        endpoint = {"url": "http://127.0.0.1:9/v1", "attribution": identity, "model": "requested"}
        with patch.object(mr, "decision_endpoint", return_value=endpoint) as prepare, \
             patch.object(backend, "schema_supported", return_value=False), \
             patch.object(backend, "_completion", return_value={"choice": 2}) as generate:
            def answer(**prefs):
                return mr.public_answer(dict(self.cfg, **prefs), "Their tally afterward?", self.turn)
            self.assertEqual(answer()["outcome"], "ambiguous_identity")
            prepare.assert_not_called()
            for field in identity:
                with self.subTest(field=field):
                    self.assertEqual(answer(grounding_ambiguity_profiles=[dict(identity, **{field: "other"})])["outcome"], "ambiguous_identity")
            generate.assert_not_called()
            self.assertIn("8-4", answer(grounding_ambiguity_profiles=[identity])["answer"])
            generate.assert_called_once()
            generate.reset_mock()
            generate.return_value = {"choice": -1}
            prepare.side_effect = [endpoint, dict(endpoint, attribution=dict(identity, backend="geniex"))]
            self.assertIn("Do you mean", answer(grounding_ambiguity_profiles=[identity])["need"])
            generate.assert_called_once()

    def test_sim_file_digests_and_saved_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, exe = root / "tiny-Q4_K_M.gguf", root / "llama-server.exe"
            model.write_bytes(b"synthetic model")
            exe.write_bytes(b"synthetic backend")
            cmd = [str(exe), "-m", str(model)]
            proc = SimpleNamespace(launch_files=backend.launch_files(cmd), poll=lambda: None)
            identity = backend.sim_identity(proc)
            self.assertEqual(identity["artifact_sha256"], hashlib.sha256(model.read_bytes()).hexdigest())
            self.assertEqual(identity["backend_build_sha256"], hashlib.sha256(exe.read_bytes()).hexdigest())
            self.assertIsNone(backend.sim_identity(None)["artifact_sha256"])
            with patch.object(mr, "CONFIG_PATH", root / "fixture.json"):
                self.assertEqual(mr.load_config()["sim_mode"], "suggest")
                for mode in ["auto", "suggest"]:
                    mr.CONFIG_PATH.write_text(json.dumps({"sim_mode": mode}), encoding="utf8")
                    self.assertEqual(mr.load_config()["sim_mode"], mode)

    def test_locked_conversation_start_stop_response_redaction(self):
        self.lock.return_value = True
        status = {"active": True, "state": "listening", "turns": [{"text": "private fixture"}], "partial": "private partial"}
        tts = SimpleNamespace(speaker=lambda: Mock())
        with patch.dict(sys.modules, {"tts": tts}), patch.object(convo.CONVO, "start", return_value=status), \
             patch.object(convo.CONVO, "stop", return_value=status):
            for path in ("start", "stop"):
                code, raw, _ = self.http("/api/convo/" + path, {})
                self.assertEqual(code, 200)
                self.assertNotIn("private", raw)

    def test_escalation_and_power_preferences(self):
        import powermodes
        cfg = dict(self.cfg, grounding_escalate=True)
        with patch.object(mr, "deep_available", return_value=True), patch.object(mr, "ensure_deep", return_value=None) as deep, \
             patch.object(mr, "ensure_llm", return_value=None), patch.object(backend, "runtime_profile", return_value={}), \
             patch.object(powermodes, "load", return_value={}), patch.object(powermodes, "effective_mode", return_value="balanced"), \
             patch.object(mr.power, "status", return_value={"ac": False, "saver": False}) as status:
            self.assertEqual(mr.decision_endpoint(cfg, 1, False)["model"], cfg["llm_model"])
            deep.assert_not_called()
            self.assertEqual(mr.decision_endpoint(cfg, 0, True)["model"], "inkling-2-mini")
            status.return_value = {"ac": True, "saver": False}
            self.assertEqual(mr.decision_endpoint(cfg, 1, False)["model"], "inkling-2-mini")
            self.assertEqual(mr.decision_endpoint(dict(cfg, grounding_escalate=False), 1, False)["model"], cfg["llm_model"])

    def test_status_fingerprint_is_authenticated_and_cached(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE frames(ts REAL, emb BLOB)")
        with patch.object(mr, "source_fingerprint", side_effect=AssertionError("rehash")), patch.object(mr, "_port_open", return_value=False), \
             patch.object(mr, "quiet", return_value=None), patch.object(mr.power, "describe", return_value={}), \
             patch.object(mr.meetings.REC, "status", return_value={}):
            self.assertEqual(self.http("/api/status", token="wrong")[0], 403)
            status, raw, _ = self.http("/api/status", db=db)
        self.assertEqual(status, 200)
        fp = json.loads(raw)["startup_fingerprint"]
        self.assertEqual(fp, mr.STARTUP_FINGERPRINT)
        self.assertEqual(fp["files"]["websearch.py"], hashlib.sha256((APP / "websearch.py").read_bytes()).hexdigest())



def tearDownModule():
    # pytest never runs unittest's module cleanups on its own; without this, the patches above leak into later files.
    unittest.case.doModuleCleanups()

if __name__ == "__main__":
    unittest.main()
