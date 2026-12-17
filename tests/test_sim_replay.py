"""Run with a disposable LOCALAPPDATA and venv/Scripts/python.exe -B -m unittest discover -s tests."""
from contextlib import closing
import contextlib
import io
import json
import signal
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import sys

# The app's own modules import each other by bare name (osenv, capyplatform ...), as when app/ is the script folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from app import qualify_sim_replay as q
from app import sim_replay as r


class ReplayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.sqlite"
        self.db = r.TrialLedger(self.path)
        self.a, self.b = q.option("screen", id=1), q.option("screen", id=2)
        self.profile = q.Scripted().profile
        self.state = dict(episode="synthetic sample 1", split="development", options=[self.a, self.b],
                          visible={"observation": "invented-tile"}, fixture=r.fingerprint("case"),
                          tools=r.fingerprint([]), prompt=r.fingerprint("query"), harness=r.fingerprint("checkpoint"))
        self.kw = dict(source="synthetic", profile=self.profile, state=self.state, action=self.a)
        self.out = dict(status="observed", verified=True, evidence="synthetic evidence XYZ",
                        elapsed_ms=1.5, calls=dict(proposer=0, reviewer=0, evaluator=1),
                        predicted=["family"], fixed=["family"], regressed=[], next_state=None)

    def session(self):
        return r.ReplaySession(self.db, source="synthetic", profile=self.profile)

    def test_payload_encryption_and_complete_receipt(self):
        tid = self.db.record(**self.kw, outcome={**self.out, "problem": "P1", "missed": []})
        with closing(sqlite3.connect(self.path)) as db:
            encrypted, = db.execute("SELECT payload FROM trials").fetchone()
        for plain in (b"XYZ", b"invented-tile", b"evaluator"):
            self.assertNotIn(plain, encrypted)
            self.assertNotIn(plain, self.path.read_bytes())
        row = r.TrialLedger(self.path).trial(tid)
        self.assertEqual(row["outcome"]["problem"], "P1")
        self.assertEqual(row["state"]["options"], [self.a, self.b])
        self.assertEqual(row["profile"], self.profile)
        self.assertEqual(row["version"], r.VERSION)

    def test_invalid_source_split_profile_action_and_cost_fail_closed(self):
        bad = [dict(source="trace"), dict(state={**self.state, "split": "sealed"}),
               dict(profile={**self.profile, "artifact_sha256": "model label"}),
               dict(action=q.option("tool", id=1)), dict(state={**self.state, "fixture": "mutable-id"})]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.db.record(**{**self.kw, **change}, outcome=self.out)
        for change in [dict(elapsed_ms=-1), dict(calls={}), dict(verified="yes"),
                       dict(elapsed_ms=float("nan")), dict(status="rejected", verified=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.db.record(**self.kw, outcome={**self.out, **change})

    def test_retry_is_idempotent_conflict_preserves_first(self):
        tid = self.db.record(**self.kw, outcome=self.out)
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(lambda _: self.db.record(**self.kw, outcome=self.out), range(8)))
        self.assertEqual(ids, [tid] * 8)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.db.record(**self.kw, outcome={**self.out, "elapsed_ms": 2})
        self.assertEqual(self.db.replay(**self.kw)["outcome"], self.out)

    def test_unsupported_receipt_and_later_live_collection(self):
        tid = self.db.record(**self.kw, outcome={**self.out, "status": "unsupported", "verified": False})
        self.assertIsNone(self.db.replay(**self.kw))
        live = r.FixtureSession(self.db, source="synthetic", profile=self.profile, execute=lambda *_: self.out)
        observed = live.step(self.state, self.a)
        self.assertNotEqual(observed["id"], tid)
        self.assertTrue(self.db.replay(**self.kw)["outcome"]["verified"])
        self.assertEqual(self.db.trial(tid)["outcome"]["status"], "unsupported")

    def test_every_compatibility_dimension(self):
        self.db.record(**self.kw, outcome=self.out)
        for key, value in [("fixture", r.fingerprint("new data")), ("prompt", r.fingerprint("new prompt")),
                           ("harness", r.fingerprint("new checkpoint")), ("tools", r.fingerprint("other schema")),
                           ("visible", {"observation": "later"}), ("options", [self.b, self.a]),
                           ("split", "validation"), ("episode", "new draw")]:
            kw = {**self.kw, "state": {**self.state, key: value}}
            with self.subTest(key=key):
                self.assertIsNone(self.db.replay(**kw))
        for key, value in [("backend", "different build"), ("artifact_sha256", r.fingerprint("other bytes")),
                           ("power", "battery"), ("settings", {"temperature": 1}), ("context", 42),
                           ("quantization", "q8"), ("device", "CPU")]:
            with self.subTest(key=key):
                self.assertIsNone(self.db.replay(**{**self.kw, "profile": {**self.profile, key: value}}))
        self.assertIsNone(self.db.replay(**{**self.kw, "source": "public"}))
        self.assertIsNone(self.db.replay(**{**self.kw, "action": self.b}))

    def test_replay_reveals_only_chosen_observed_children_without_dispatch(self):
        child = {**self.state, "visible": "revealed-only-after-screen"}
        tid = self.db.record(**self.kw, outcome={**self.out, "next_state": child})
        self.db.record(**{**self.kw, "state": child}, parent=tid, outcome=self.out)
        with self.assertRaisesRegex(ValueError, "parent"):
            self.db.record(**self.kw, parent=tid, outcome=self.out)
        with patch("socket.socket", side_effect=AssertionError), patch("subprocess.Popen", side_effect=AssertionError), \
             patch.object(r.FixtureSession, "step", side_effect=AssertionError):
            session = self.session()
            self.assertIsNone(session.step(child, self.a, tid))
            self.assertIsNone(session.step(self.state, self.b))
            first = session.step(self.state, self.a)
            self.assertEqual(first["outcome"]["next_state"], child)
            self.assertIsNone(session.step(child, self.b, tid))
            self.assertTrue(session.step(child, self.a, tid)["outcome"]["verified"])
        self.assertEqual(session.coverage()["matched"], 2)
        self.assertEqual(session.coverage()["unsupported"], 3)
        self.assertAlmostEqual(session.coverage()["fraction"], .4)

    def test_pause_and_resume_do_not_repeat_completed_steps(self):
        issued = []
        ready = [True]
        def execute(_, action):
            issued.append(action)
            return self.out
        live = r.FixtureSession(self.db, source="synthetic", profile=self.profile,
                                execute=execute, may_continue=lambda: ready[0])
        first = live.step(self.state, self.a)
        ready[0] = False
        with self.assertRaises(InterruptedError):
            live.step(self.state, self.b)
        resumed = r.FixtureSession(r.TrialLedger(self.path), source="synthetic", profile=self.profile, execute=execute)
        self.assertEqual(resumed.step(self.state, self.a), first)
        resumed.step(self.state, self.b)
        self.assertEqual(issued, [self.a, self.b])

    def test_inflight_reservation_after_crash_does_not_retry(self):
        with patch.object(self.db, "record", side_effect=KeyboardInterrupt):
            live = r.FixtureSession(self.db, source="synthetic", profile=self.profile, execute=lambda *_: self.out)
            with self.assertRaises(KeyboardInterrupt):
                live.step(self.state, self.a)
        with self.assertRaisesRegex(InterruptedError, "uncertain"):
            live.step(self.state, self.a)
        self.assertIsNone(self.db.replay(**self.kw))
        self.db.record(**self.kw, outcome=self.out)
        self.assertEqual(live.step(self.state, self.a)["outcome"], self.out)

    def test_simultaneous_collection_executes_once(self):
        entered, finish = threading.Event(), threading.Event()
        def execute(*_):
            entered.set()
            self.assertTrue(finish.wait(4))
            return self.out
        live = r.FixtureSession(self.db, source="synthetic", profile=self.profile, execute=execute)
        with ThreadPoolExecutor(2) as pool:
            running = pool.submit(live.step, self.state, self.a)
            try:
                self.assertTrue(entered.wait(4))
                with self.assertRaises(InterruptedError):
                    live.step(self.state, self.a)
            finally:
                finish.set()
            self.assertEqual(running.result()["outcome"], self.out)

    def test_legacy_records_preserve_misses_with_unknown_metadata(self):
        attempt = dict(round=2, accepted=False, fixed=["a"], also_fixed=["b"], predicted=["a", "c"],
                       missed=["c"], edits=["synthetic edit"], what="synthetic rationale", trial_id="link")
        memory = {"problems": [{"id": "P2", "attempts": [attempt]}]}
        old = r.legacy_trials(memory, [{"round": 1, "candidates": [{"passed": "screened out"}]}])
        self.assertEqual(old[0]["fixed"], ["a", "b"])
        self.assertEqual(old[0]["missed"], ["c"])
        self.assertEqual(old[0]["evidence"], "link")
        self.assertFalse(old[0]["accepted"])
        self.assertIsNone(old[1]["calls"])
        self.assertFalse(any(a["replayable"] for a in old))

    def test_cli_playback_works_with_no_model_callbacks_or_writes(self):
        tid = self.db.record(**self.kw, outcome={**self.out, "value": "verified fixture"})
        data = self.path.read_bytes()
        for choice, rc, status in [("0", 0, "observed"), ("1", 2, "unsupported")]:
            buf = io.StringIO()
            with patch.object(q, "LocalModel", side_effect=AssertionError), patch.object(q, "Scripted", side_effect=AssertionError), \
                    patch("socket.socket", side_effect=AssertionError), contextlib.redirect_stdout(buf):
                self.assertEqual(q.main(["--ledger", str(self.path), "--replay-root", tid, "--choices", choice]), rc)
            result = json.loads(buf.getvalue())
            self.assertEqual(result["status"], status)
            self.assertEqual(result["live_calls"], 0)
        self.assertEqual(self.path.read_bytes(), data)
        with self.assertRaisesRegex(ValueError, "read-only"):
            r.TrialLedger.open_readonly(self.path).record(**self.kw, outcome=self.out)
        absent = self.path.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            r.TrialLedger.open_readonly(absent)
        self.assertFalse(absent.exists())

    def test_clean_interrupt_finishes_current_decision(self):
        previous = signal.getsignal(signal.SIGINT)
        with q.cooperative_interrupt() as interrupted:
            def complete(*_):
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
                return self.out
            live = r.FixtureSession(self.db, source="synthetic", profile=self.profile, execute=complete,
                                    may_continue=lambda: not interrupted)
            self.assertEqual(live.step(self.state, self.a)["outcome"], self.out)
            with self.assertRaises(InterruptedError):
                live.step(self.state, self.b)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        self.assertIsNotNone(self.db.replay(**self.kw))

    def test_unrecognized_database_is_preserved(self):
        path = Path(self.tmp.name) / "unrelated.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE existing (code TEXT)")
        with self.assertRaisesRegex(ValueError, "unknown ledger"):
            r.TrialLedger(path)


class QualificationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = r.TrialLedger(Path(self.tmp.name) / "qualify.db")

    def test_policy_budget_and_finalist_confirmation(self):
        engine = q.Scripted()
        with patch.object(engine, "answer", wraps=engine.answer) as answer:
            report = q.experiment(self.db, engine, run="paired", pairs=4, fixture_memory=True)
            seen = answer.call_count
            q.experiment(self.db, engine, run="paired", pairs=4, fixture_memory=True)
            self.assertEqual(answer.call_count, seen)
        self.assertTrue(report["replay"]["unsupported"])
        self.assertTrue(report["selected_source_memory"])
        for pair in report["pairs"]:
            for name in ("fixed", "adaptive"):
                arm = pair["arms"][name]
                self.assertLessEqual(arm["screen"]["steps"], report["live_screen_cap"])
                self.assertEqual(arm["validation"]["steps"], 1)
            self.assertEqual(pair["arms"]["harness_only"]["memory_entries"], 0)
            self.assertGreater(pair["arms"]["full"]["memory_entries"], 0)
        self.assertEqual(report["adaptive_including_discovery"]["steps"],
                         report["discovery"]["steps"] + report["summary"]["adaptive"]["cost"]["steps"])
        self.assertEqual(sum(report["calls_this_invocation"].values()), 0)

    def test_collect_missing_increases_paid_discovery_and_coverage(self):
        partial = q.experiment(self.db, q.Scripted(), run="partial", pairs=1)
        complete = q.experiment(self.db, q.Scripted(), run="complete", pairs=1, collect_missing=True)
        self.assertGreater(complete["discovery"]["steps"], partial["discovery"]["steps"])
        # Initial failed probes remain in the denominator even after a subsequent collection.
        self.assertGreater(complete["replay"]["matched"], partial["replay"]["matched"])
        self.assertGreaterEqual(complete["replay"]["unsupported"], 1)

    def test_only_delivered_answer_scores_and_every_attempt_is_charged(self):
        routes = q.route_experiment(self.db, "route", 4, lambda: True)
        self.assertEqual(routes["summary"]["adaptive"]["fresh_verified"], 4)
        self.assertLess(routes["summary"]["fixed_direct"]["fresh_verified"], 4)
        self.assertLess(routes["summary"]["adaptive"]["fresh_cost"]["steps"],
                        routes["summary"]["fixed_lookup"]["fresh_cost"]["steps"])
        for row in routes["pairs"]:
            self.assertEqual(row["replay"]["verified"], row["fresh"]["verified"])
            self.assertEqual(row["replay"]["attempts"], row["fresh"]["cost"]["steps"])
        failed = routes["pairs"][0]["replay"]
        better = routes["pairs"][1]["replay"]
        self.assertFalse(failed["verified"])
        self.assertTrue(better["verified"])
        self.assertNotEqual(failed["delivered"], better["delivered"])
        self.assertEqual(routes["replay"]["fraction"], 1.0)

    def test_negative_transfer_requires_fresh_checks_on_both_profiles(self):
        engine = q.Scripted()
        engine.profile = {**engine.profile, "backend": "alternate scripted engine"}
        engine.answer = lambda *_: "invalid"
        report = q.experiment(self.db, engine, run="transfer", pairs=1)
        row, = report["transfer"]
        self.assertTrue(row["source"]["inherited"]["verified"])
        self.assertFalse(row["target"]["inherited"]["verified"])
        self.assertFalse(report["transfer_passes_both_profiles"])
        self.assertNotEqual(row["source"]["inherited"]["trial_id"], row["target"]["inherited"]["trial_id"])

    def test_context_overflow_and_malformed_answers_count_in_denominator(self):
        report = q.experiment(self.db, q.Scripted(), run="short", pairs=1, context_chars=1, fixture_memory=True)
        for arm in ("harness_only", "full", "compact"):
            row = report["pairs"][0]["arms"][arm]
            self.assertEqual(row["proposal_error"], "context_limit")
            self.assertEqual(row["validation"]["steps"], 1)
            self.assertEqual(report["summary"][arm]["episodes"], 1)

    def test_background_mode_yields_before_opening_ledger(self):
        path = Path(self.tmp.name) / "paused.db"
        with patch.object(q, "power_line", return_value="battery"):
            self.assertEqual(q.main(["--background-idle", "60", "--ledger", str(path), "--run", "pause"]), 75)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
