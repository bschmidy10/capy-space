"""No-network regression fixtures. Run with venv/Scripts/python.exe -I -B tests/test_escalation_trials.py."""
from contextlib import contextmanager, nullcontext
import os
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

QUAL = Path(__file__).resolve().parents[1] / "qualification"
with patch.object(sys, "path", [str(QUAL), *sys.path]):
    import escalation_trials as trial


@contextmanager
def isolated_fixture_apps(folder):
    # Discovery may leave singleton stores and modules with import-time roots in
    # the cache. Borrow only the app's top-level names for this test class.
    names = {p.stem for p in (QUAL.parent / "app").glob("*.py")}
    previous = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    try:
        with trial.fixture_apps(folder) as apps:
            yield apps
    finally:
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(previous)


class ExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not trial.REPLAY.is_file():  # a qualification record kept on the release machine, not in git
            raise unittest.SkipTest(f"needs the archived replay {trial.REPLAY.name} in qualification/results")
        directory = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="escalation-test-", dir=trial.RESULTS))
        cls.web, cls.backend, cls.replay = cls.enterClassContext(isolated_fixture_apps(Path(directory)))
        cls.paths = trial.load_paths()

    def test_nested_fixture_restores_preloaded_modules_on_error(self):
        previous = {name: sys.modules[name] for name in ("websearch", "llmbackend", "qualify_sim_replay", "sim", "foreground")}
        with tempfile.TemporaryDirectory(prefix="escalation-nested-", dir=trial.RESULTS) as tmp:
            with self.assertRaisesRegex(RuntimeError, "fixture interrupted"):
                with isolated_fixture_apps(Path(tmp)) as (web, backend, replay):
                    self.assertIsNot(web, self.web)
                    self.assertIsNot(backend, self.backend)
                    self.assertIsNot(replay, self.replay)
                    self.assertEqual(web.DB_PATH, Path(tmp) / "MyRecall/data/web.db")
                    raise RuntimeError("fixture interrupted")
        for name, module in previous.items():
            self.assertIs(sys.modules[name], module)
        self.assertEqual((1,), self.web.STORE.c.execute("select 1").fetchone())

    def obs(self):
        row = {"seed":731}
        self.messages = []
        return trial.Observation(row, self.messages.append, lambda: None)

    def sport(self, family, arm, model=None):
        case = next(c for c in trial.SPORTS if c.family == family)
        obs = self.obs()
        model = model or trial.fixture_model()
        trial.sports_trial(case, arm, self.web, self.backend, lambda: model, obs)
        return obs.row

    def test_direct_and_disabled_never_dispatch(self):
        for family in ("clear", "source_disabled"):
            for arm in trial.SPORT_ARMS:
                row = self.sport(family, arm)
                self.assertTrue(row["verified"], (family, arm, row))
                self.assertEqual([], row["calls"])
                self.assertEqual(["primary"], row["steps"])

    def test_second_source_only_matching_game(self):
        for family, ok in (("missing_primary", True), ("mismatched_event", False)):
            row = self.sport(family, "second_source")
            self.assertEqual(ok, row["verified"])
            self.assertEqual(1, row["steps"].count("dated_scoreboard"))
            self.assertNotIn("31-8", self.messages[-1])
        row = self.sport("mismatched_event", "verified_partial")
        self.assertTrue(row["verified"])
        self.assertIn("Local Oaks 3, Local Pines 1", self.messages[-1])
        self.assertNotIn("22-11", self.messages[-1])
        self.assertEqual("unavailable", self.sport("failed_verifier", "verified_partial")["outcome"])
        self.assertEqual([trial.LIMIT], self.messages)

    def test_clarification_turn_and_time_to_both_outputs(self):
        row = self.sport("time_hint", "clarification")
        self.assertTrue(row["verified"])
        self.assertEqual(["ask", "current"], [r["kind"] for r in row["renders"]])
        self.assertLessEqual(row["first_visible_ms"], row["verified_completion_ms"])
        self.assertEqual(1, row["steps"].count("synthetic_user_turn"))

    def test_real_validation_with_invalid_model_selection_and_repair(self):
        model = trial.fixture_model()
        original = model.call
        def broken(obs, phase, *args, **kw):
            ans = original(obs, phase, *args, **kw)
            return ans if phase == "schema_probe" else '{"choice":-1}'
        with patch.object(model, "call", broken):
            row = self.sport("time_hint", "stronger_model", model)
        self.assertEqual(["schema_probe", "decision", "repair"], [c["phase"] for c in row["calls"]])
        self.assertEqual("ask", row["outcome"])
        self.assertFalse(row["verified"])
        self.assertEqual(0, row["unsupported_claims"])

    def test_wrong_final_only_scores_delivered_claim(self):
        model = trial.fixture_model()
        original = model.call
        def wrong(obs, phase, *args, **kw):
            value = original(obs, phase, *args, **kw)
            return "999" if phase == "lookup" else value
        obs = self.obs()
        with patch.object(model, "call", wrong):
            trial.final_trial(3, "fixed_lookup", self.replay, self.paths, model, obs)
        self.assertFalse(obs.row["verified"])
        self.assertEqual(1, obs.row["unsupported_claims"])
        self.assertEqual(1, obs.row["unnecessary_escalations"])
        self.assertEqual(2, len(obs.row["calls"]))
        self.assertEqual(["999"], self.messages)
        self.assertIsNone(obs.row["first_useful_ms"])

    def test_failed_live_attempt_is_charged_and_second_branch_recovers(self):
        model = trial.fixture_model()
        original = model.call
        def fail(obs, phase, *args, **kw):
            if phase == "direct":
                # Exercise the transport's real error accounting, no network.
                with patch.object(trial.json, "dumps", side_effect=ValueError), patch.object(
                        model, "scripted", False), patch.object(trial.http.client, "HTTPConnection"):
                    return original(obs, phase, *args, **kw)
            return original(obs, phase, *args, **kw)
        obs = self.obs()
        with patch.object(model, "call", fail):
            trial.final_trial(0, "fixed_lookup", self.replay, self.paths, model, obs)
        self.assertTrue(obs.row["verified"])
        self.assertEqual(["failed","returned"], [c["status"] for c in obs.row["calls"]])

    def test_paths_reject_missing_or_reinterpreted_trace(self):
        raw = json.loads(trial.REPLAY.read_text(encoding="utf-8"))
        raw["route_experiment"]["pairs"][0]["replay"]["supported"] = False
        path = Mock()
        path.read_text.return_value = json.dumps(raw)
        with self.assertRaises(ValueError):
            trial.load_paths(path)

    def test_complete_matrix_and_exact_matched_uncertainty(self):
        rows = trial.schedule(2, "qwen")
        self.assertEqual(len(rows), len({(r["suite"],r["family"],r["arm"],r["condition"],r["seed"]) for r in rows}))
        neutral = trial.exact_matched([0,0])
        self.assertEqual(1, neutral["exact_p"])
        self.assertLess(neutral["ci95"][0], 0)
        self.assertGreater(neutral["ci95"][1], 0)
        self.assertEqual(.0625, trial.exact_matched([1]*5)["exact_p"])
        families = trial.summarize(rows)
        for group in families:
            for stats in group["arms"].values():
                self.assertEqual(2, stats["planned"])
                self.assertEqual(0, stats["first_visible_ms"]["n"])
            for comp in group["comparisons"]:
                self.assertEqual(0, comp["exact_matched"]["n"])

    def test_archives_keep_historical_profile_and_latency_scope(self):
        data = trial.archived_audit()
        scheduling = [c for c in data["comparisons"] if c["suite"] == "scheduling"]
        self.assertEqual(4, len(scheduling))
        for c in scheduling:
            self.assertEqual(1, c["matched"]["n"])
            self.assertEqual(0, c["a_stats"]["first_visible_ms"]["n"])
        self.assertNotIn(str(trial.ROOT), json.dumps(data))

    def test_scripted_full_matrix_and_interrupted_denominators(self):
        rows = trial.schedule(2, "qwen")
        report = dict(trials=rows)
        trial.run_rows(report, self.web, self.backend, self.replay, self.paths, lambda _:None,
                       lambda name,row:nullcontext(trial.fixture_model()), lambda:None)
        self.assertEqual({"delivered":len(rows)}, trial.counts(rows)["status"])
        self.assertTrue(all(len([c for c in r["calls"] if not c["foreground"]]) <= 3 for r in rows))
        interrupted = dict(trials=trial.schedule(2, "qwen"))
        trial.run_rows(interrupted, self.web, self.backend, self.replay, self.paths, lambda _:None,
                       Mock(side_effect=AssertionError), lambda:None, power=lambda:False)
        self.assertEqual({"not_started":len(rows)}, trial.counts(interrupted["trials"])["status"])

    def test_slot_interoperates_with_hardware_owner_on_disposable_lock(self):
        import msvcrt
        with tempfile.TemporaryDirectory(prefix="escalation-slot-test-", dir=trial.RESULTS) as folder:
            lock = Path(folder) / "capy-physical-matrix.lock"
            lock.touch()
            with patch.dict(os.environ, TEMP=folder), lock.open("a+b") as owner:
                msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    with self.assertRaises(OSError), trial.shared_slot():
                        self.fail("Shared slot admitted two runners")
                finally:
                    msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)
                with trial.shared_slot():
                    with self.assertRaises(OSError):
                        msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            self.assertEqual(0, lock.stat().st_size)

    def test_no_measurement_without_slot_or_path_escape(self):
        with self.assertRaises(SystemExit):
            trial.main(["--measure","--output","escalation-unexpected.json"])
        for name in ("../escape", "live-private-v3.json", "x/escalation-test.json"):
            with self.assertRaises(ValueError):
                trial.output_path(name)


if __name__ == "__main__":
    unittest.main()
