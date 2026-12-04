"""Offline SIM qualification. Each test gets its own synthetic SIM data directory."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def setUpModule():
    global sim, replay, release_module, websearch, temporary, environment
    temporary = tempfile.TemporaryDirectory()
    environment = patch.dict(os.environ, {"LOCALAPPDATA": temporary.name, "USERPROFILE": temporary.name,
                                          "MYRECALL_ROOT": str(Path(temporary.name) / "MyRecall")})
    environment.start()
    temp_root = patch.object(tempfile, "tempdir", temporary.name)
    temp_root.start()
    unittest.addModuleCleanup(temp_root.stop)
    import sim
    import sim_replay as replay
    import sim_release_cases as release_module
    import websearch


def tearDownModule():
    websearch.STORE.c.close()
    environment.stop()
    temporary.cleanup()


def policy(system, messages):
    if len(messages) > 1:
        return json.dumps({"tool": "done", "args": {"summary": "No supported answer."}})
    task = messages[0]["content"].removeprefix("Task: ")
    if task.startswith("Final score"):
        return json.dumps({"tool": "web_search", "args": {"q": task}})
    return json.dumps({"tool": "read_file", "args": {"path": task.partition(" in ")[2].rstrip("?")}})


def intent(tid, split, question, expected, gate=False):
    return {"id": tid, "q": question, "scenario_family": tid, "split": split, "domain": "fixture-intent",
            "family": "sports", "gate": gate, "check": {"intent": expected}}


class SimEvaluation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=temporary.name)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.prompts = []
        self.tasks = [intent("dev:scoreboard", "development", "Give the tally for Amberfield", "result"),
                      intent("val:period", "validation", "Read the final score", "score"),
                      intent("release:case", "sealed", "Count blocks for Lilac", "player")]
        self.tasks += [t for t in sim._agent_fixture_tasks() if t["case"] in ("noop", "policy-read")]
        self.probe = {"id": "unit:terminal", "scenario_family": "unit-terminal", "split": "sealed",
                      "domain": release_module.DOMAIN, "family": "agent", "q": "unit test",
                      "gate": True, "check": {"outcome": "verified"}}
        self.tasks.append(self.probe)
        self.probe_driver = "move-success"
        self.probe_observations = []
        def execute_probe(task, ctx, spec, local, model_lock):
            # Tests dispatch only a development episode. Unknown manifests are a test error.
            self.assertEqual(task, self.probe)
            frozen = [r for r in sim._trials().values() if r.get("frozen_candidate")]
            self.assertTrue(frozen)
            result = sim._run_agent_fixture({**task, "case": self.probe_driver}, ctx)
            self.probe_observations.append(result)
            return result
        run_fixture = sim._run_agent_fixture

        def with_source_condition(task, ctx):
            if ctx.get("test_missing_passage") and task.get("case") == "policy-read":
                task = {**task, "fixture_text": "Synthetic record with the requested field omitted."}
            return run_fixture(task, ctx)

        for p in (patch.object(sim, "_run_agent_fixture", with_source_condition),
                  patch.object(sim, "release_cases", lambda: [copy.deepcopy(self.probe)]),
                  patch.object(release_module, "execute", execute_probe)):
            p.start()
            self.addCleanup(p.stop)
        self.good = {"problem": "new: result wording", "rationale": "Recognize tally wording", "predicted": ["dev:scoreboard"],
                     "edits": [{"op": "set_intent", "name": "result", "pattern": "tally"}]}
        self.bad = {**self.good, "edits": [{"op": "set_intent", "name": "result", "pattern": "Amberfield"}]}
        self.ctx = {"agent_think": policy, "policy": "script-a", "proposer": "fixture-engine", "draft": self.draft}
        self.cfg = {}
        self.relocate("run")

    def relocate(self, name):
        root = self.root / name
        root.mkdir()
        paths = {key: root / getattr(sim, key).name for key in
                 ("HARNESS", "MEMORY", "TRIALS", "RELEASE", "PENDING", "REPORTS", "USER_TASKS",
                  "FILE_TASKS", "TRACES", "HISTORY", "STATEF", "JOURNAL")}
        paths.update(DIR=root, _cache={"v": None, "mtime": None}, _approval_context=None, _auto_context=None)
        for key, val in paths.items():
            p = patch.object(sim, key, val)
            p.start()
            self.addCleanup(p.stop)

    def draft(self, system, prompt):
        self.prompts.append(prompt)
        return json.dumps({"candidates": [self.bad, self.good]})

    def run_round(self):
        with patch.object(sim, "build_tasks", return_value=self.tasks):
            result = sim.run_round(self.cfg, self.ctx)
        self.assertNotIn("error", result, result)
        return result

    def approve(self):
        with patch.object(sim, "build_tasks", return_value=self.tasks):
            return sim.approve(self.cfg, self.ctx)

    def test_sealed_swap_keeps_prompts_diagnostics_and_selection(self):
        self.ctx.update(mode="hybrid", review=self.draft)
        first = self.run_round()
        prompts = self.prompts[:]
        self.assertTrue(first["pending"])
        self.prompts.clear()
        self.relocate("changed")
        self.tasks[2].update(q="Report a tally for Peridot", id="release:alternate", check={"intent": "result"})
        self.probe.update(q="Sealed site Saffron", id="release:unit-alternate", check={"outcome": "refused"})
        second = self.run_round()
        self.assertFalse(second["release_qualified"])
        self.assertEqual(first["selected_sample"], second["selected_sample"])
        self.assertEqual(prompts, self.prompts)
        self.assertEqual(first["selected"], second["selected"])
        def diagnostics(r):
            return [{k: v for k, v in row.items() if k != "trial_id"} for row in r["candidates"]]
        self.assertEqual(diagnostics(first), diagnostics(second))
        self.assertNotEqual(first["heldout"], second["heldout"])
        self.assertNotIn("Peridot", json.dumps(sim._trials()))
        self.assertNotIn("release:alternate", json.dumps(sim.memory()) + str(self.prompts))

    def test_actual_agent_terminal_outcomes_and_evidence_failure(self):
        cases = sim._agent_fixture_tasks()
        results = sim.evaluate(sim.harness(), cases, {}, self.ctx)
        self.assertEqual([], [(k, r["why"]) for k, r in results.items() if not r["ok"]])
        self.assertGreaterEqual(len(cases), 12)
        self.assertEqual(["move_file"], results["agent-fixture:move-success"]["dispatches"])
        self.assertEqual(0, results["agent-fixture:move-success"]["model_calls"])
        self.assertEqual(["move_file"], results["agent-fixture:noop"]["dispatches"])
        for case in ("error", "noop"):
            self.assertEqual(2, results["agent-fixture:" + case]["model_calls"])
        self.assertEqual(1, results["agent-fixture:premature"]["model_calls"])
        self.assertEqual([], results["agent-fixture:skip"]["dispatches"])
        self.assertEqual([], results["agent-fixture:locked-start"]["dispatches"])
        self.assertEqual("budget_exhausted", results["agent-fixture:invalid"]["outcome"])
        for case, outcome in (("policy-event", "verified"), ("conflicting-score", "verification_failed")):
            row = results["agent-fixture:" + case]
            self.assertEqual(outcome, row["outcome"])
            self.assertEqual(["web_search"], row["dispatches"])
        policy_task = next(t for t in cases if t["case"] == "policy-read")
        failure = sim.run_task(policy_task, {}, {**self.ctx, "test_missing_passage": True})
        self.assertFalse(failure["ok"])
        self.assertEqual("verification_failed", failure["outcome"])

    def test_policy_choice_fixtures_measure_a_premature_model_reply(self):
        for task in sim._agent_fixture_tasks():
            if task["case"] in ("policy-read", "policy-event"):
                with self.subTest(case=task["case"]):
                    chooser = Mock(return_value='{"tool":"done","args":{}}')
                    row = sim._run_agent_fixture(task, {**self.ctx, "agent_think": chooser})
                    chooser.assert_called_once()
                    self.assertEqual(1, row["model_calls"])
                    self.assertEqual([], row["dispatches"])
                    self.assertIsNotNone(row["why"])

    def test_frozen_search_does_not_enable_search_in_an_interactive_run(self):
        import agent
        import shieldpolicy
        import sim_release_v3
        from sim_agent import FrozenSearchRun

        # Start a regular agent while the fixture is dispatching its lookup.
        # Any shared policy override would also let the regular agent reach its provider.
        question = "Final score of Flint vs Moss on 2026-05-10"
        real_provider = Mock(side_effect=AssertionError("live provider reached"))
        receipt = agent._score_receipt
        def check_during_receipt(teams, day, evidence):
            live = agent.AgentRun(question, {"event_lookup": real_provider})
            try:
                live._thread.join(2)
                self.assertFalse(live._thread.is_alive())
                self.assertEqual("refused", live.public()["outcome"])
            finally:
                live.stop()
                live._thread.join(2)
            return receipt(teams, day, evidence)

        task = next(t for t in sim._agent_fixture_tasks() if t["case"] == "policy-event")
        with patch.object(shieldpolicy, "_STATE_PATH", self.root / "shield.json"), \
             patch.object(agent, "_score_receipt", side_effect=check_during_receipt) as checked, \
             patch.object(websearch, "dated_score_evidence", real_provider):
            self.assertTrue(shieldpolicy.enabled())
            row = sim._run_agent_fixture(task, self.ctx)
            self.assertIsNone(row["why"])
            checked.assert_called_once()
            self.assertTrue(shieldpolicy.enabled())
            self.assertFalse(shieldpolicy._STATE_PATH.exists())

            # Use an independent input for the stale approval scenario. The sealed
            # manifest is never consumed by this regression.
            episode = {"mode": "stale", "source": "unit-catalog.txt", "goal": "Compare the local catalog",
                       "outcome": "skipped"}
            stale = sim_release_v3.execute({"check": {"outcome": "skipped"}, "episode": episode},
                                           {}, sim.SEED, sim._local, sim._npu)
            self.assertIsNone(stale["why"])
            self.assertEqual(["search_files"], stale["dispatches"])
            self.assertEqual([False], stale["decisions"])
            empty = object.__new__(FrozenSearchRun)
            with self.assertRaises(LookupError):
                empty._score_evidence()
        real_provider.assert_not_called()

    def test_absolute_baseline_gate_and_candidate_gate(self):
        self.cfg["sim_mode"] = "auto"
        self.tasks.append(intent("val:gate", "validation", "Count the tally", "result", True))
        self.assertIsNone(self.run_round()["selected"])  # candidate repairs an already broken baseline gate
        self.tasks[-1]["check"]["intent"] = "summary"
        self.assertIsNone(self.run_round()["selected"])  # candidate breaks a previously passing gate
        self.assertEqual(0, sim.harness()["version"])
        self.assertFalse(sim.PENDING.exists())

    def test_intent_only_sealed_suite_cannot_authorize_release(self):
        self.tasks = [t for t in self.tasks if t is not self.probe]
        self.cfg["sim_mode"] = "auto"
        result = self.run_round()
        self.assertIsNotNone(result["selected"])
        self.assertFalse(result["release_qualified"])
        self.assertEqual(0, sim.harness()["version"])

    def test_failed_sealed_agent_gate_vetoes_frozen_auto_choice(self):
        self.cfg["sim_mode"] = "auto"
        self.probe_driver = "noop"  # tool claims success, disposable destination is empty
        result = self.run_round()
        self.assertIsNotNone(result["selected"])
        self.assertFalse(result["release_qualified"])
        self.assertEqual(["verification_failed"] * 2, [r["outcome"] for r in self.probe_observations])
        self.assertTrue(all(r["dispatches"] == ["move_file"] for r in self.probe_observations))
        self.assertEqual(0, sim.harness()["version"])
        self.assertFalse(sim.memory()["problems"])

    def test_validation_regression_and_invalid_partial_edit(self):
        self.tasks[1] = intent("val:period", "validation", "Report a tally", "summary")
        self.assertIsNone(self.run_round()["selected"])
        self.tasks[1]["q"] = "Read the final score"
        self.tasks[1]["check"]["intent"] = "score"
        self.good["edits"].append({"op": "unsupported"})
        self.assertIsNone(self.run_round()["selected"])

    def test_pending_rechecks_then_detects_same_version_base_change(self):
        self.assertTrue(self.run_round()["pending"])
        self.ctx["test_missing_passage"] = True
        self.assertFalse(self.approve()["ok"])
        self.assertFalse(sim.memory()["problems"])
        self.ctx.pop("test_missing_passage")
        sim.save_harness({**sim.harness(), "voice_max_words": 61})
        self.assertIn("stale", self.approve()["error"])
        self.assertEqual(61, sim.harness()["voice_max_words"])
        self.assertTrue(sim.reject()["ok"])
        self.assertFalse(sim.memory()["problems"])

    def test_pending_approval_and_rollback(self):
        self.run_round()
        self.assertEqual({"ok": True, "version": 1}, self.approve())
        self.assertFalse(self.approve()["ok"])
        self.assertEqual(1, len(sim.memory()["problems"][0]["attempts"]))
        self.assertTrue(sim.revert()["ok"])
        self.assertEqual(sim.SEED["sports_intents"], sim.harness()["sports_intents"])
        self.assertEqual(2, sim.harness()["version"])

    def test_rollback_invalidates_pending_and_recovers_after_interruption(self):
        self.run_round()
        self.assertTrue(self.approve()["ok"])
        selected = sim.memory()["problems"][0]["attempts"][0]["selection_id"]
        self.tasks[0].update(q="Display the total", check={"intent": "result"})
        self.good["edits"][0]["pattern"] = "total"
        self.run_round()
        pending = sim._read(sim.PENDING, {})["trial_id"]
        with patch.object(sim, "_put_trial", side_effect=OSError("seeded rollback interruption")):
            with self.assertRaises(OSError):
                sim.revert()
        self.assertTrue(sim.JOURNAL.exists())
        self.assertEqual(2, sim.status()["version"])
        self.assertFalse(sim.PENDING.exists())
        self.assertEqual("rolled back", sim._trials()[selected]["deployment"])
        self.assertEqual("stale after rollback", sim._trials()[pending]["status"])
        self.assertFalse(self.approve()["ok"])
        self.assertIsNotNone(self.run_round()["selected"])

    def test_removed_mandatory_case_cannot_approve(self):
        self.run_round()
        self.tasks = [t for t in self.tasks if t.get("case") != "noop"]
        self.assertIn("mandatory gates changed", self.approve()["error"])
        self.assertEqual(0, sim.harness()["version"])

    def test_interrupted_promotion_reconciles_once(self):
        self.run_round()
        real = sim._write
        def interrupt(path, value):
            if path == sim.MEMORY:
                raise OSError("seeded interruption")
            real(path, value)
        with patch.object(sim, "_write", interrupt):
            self.assertFalse(self.approve()["ok"])
        self.assertTrue(sim.JOURNAL.exists())
        self.assertEqual(1, sim.status()["version"])
        sim.status()
        self.assertFalse(sim.PENDING.exists())
        attempts = sim.memory()["problems"][0]["attempts"]
        self.assertEqual(1, len(attempts))
        self.assertEqual("selected", sim._trials()[attempts[0]["selection_id"]]["status"])

    def fixture(self):
        return {"source": "synthetic", "episode": "fixture-7", "ledger_path": self.root / "observations.db",
                "tasks": self.tasks, "tools": {"version": sim.EVALUATOR, "decision": "screen"},
                "base_hash": sim._digest(sim.harness()), "profile": replay.model_profile(
                    artifact_sha256=replay.fingerprint("script-v1"), backend="script-v1", quantization="none",
                    device="test", context=1024, settings={}, power="test")}

    def test_replay_receipts_distinguish_rejected_and_selected_and_skip_private(self):
        self.cfg["sim_mode"] = "auto"
        f = self.fixture()
        self.ctx["sim_fixture"] = f
        sim._write(sim.REPORTS, [{"q": "PRIVATE_REPORT_SENTINEL"}])
        with patch.object(sim, "build_tasks", side_effect=AssertionError("live suite opened")):
            r = sim.run_round(self.cfg, self.ctx)
        self.assertNotIn("error", r, r)
        self.assertEqual(1, sim.harness()["version"])
        ledger = replay.TrialLedger(f["ledger_path"])
        rows = [ledger.trial(c["replay_trial_id"]) for c in r["candidates"]]
        self.assertEqual(["rejected", "observed"], [x["outcome"]["status"] for x in rows])
        attempt = sim.memory()["problems"][0]["attempts"][0]
        self.assertEqual(rows[1]["id"], attempt["trial_id"])
        for token in ("PRIVATE_REPORT_SENTINEL", "release:case", "Lilac", "val:period"):
            self.assertNotIn(token, json.dumps(rows) + str(self.prompts))
        self.assertEqual("selected", sim._trials()[attempt["selection_id"]]["status"])
        self.assertIn(rows[1]["id"], sim._memory_text(sim.memory()))
        self.assertIn("Recognize tally wording", sim._memory_text(sim.memory()))
        self.relocate("replay")
        self.cfg.update(sim_screen_policy="replay", sim_screen_budget=1)
        with patch.object(sim, "_screen", side_effect=AssertionError("expected a replay hit")):
            r = sim.run_round(self.cfg, self.ctx)
        self.assertNotIn("error", r, r)
        self.assertEqual(1, sim.harness()["version"])
        self.assertEqual(rows[1]["id"], sim.memory()["problems"][0]["attempts"][0]["trial_id"])

    def test_production_and_private_sources_do_not_open_replay(self):
        with patch.object(replay, "TrialLedger", side_effect=AssertionError("ledger opened")):
            self.run_round()
            f = self.fixture()
            sealed = self.probe
            for mutated in ({**f, "source": "private"}, {**f, "tasks": [{**self.tasks[0], "domain": "files"}]},
                            {**f, "tasks": [{**sealed, "split": "development"}]}):
                with self.assertRaises(ValueError):
                    sim._fixture_run({"sim_fixture": mutated})

    def test_legacy_pending_fails_closed(self):
        sim._write(sim.PENDING, {"spec": sim.SEED})
        self.assertIn("unversioned", self.approve()["error"])
        self.assertEqual(0, sim.harness()["version"])

    def test_installed_legacy_adoption_is_measured_and_pins_first_profile(self):
        installed = {**sim.SEED, "version": 4, "voice_max_words": 39}
        sim.save_harness(installed)
        old_memory = sim.memory()
        self.assertIsNone(self.run_round()["selected"])  # unknown artifact
        path = sim.DIR / "profile_adoptions.json"
        self.assertFalse(path.exists())
        self.ctx["sim_profile"] = {"artifact": "fixture-policy-a", "backend": "script-v1", "device": "test",
                                   "model": "script-a", "settings": {}, "context": 1024}
        self.ctx["test_missing_passage"] = True
        self.assertIsNone(self.run_round()["selected"])  # the installed baseline fails its actual file check
        self.assertFalse(path.exists())
        self.ctx.pop("test_missing_passage")
        self.assertTrue(self.run_round()["pending"])
        measured = sim._read(path, {})[sim._digest(installed)]
        self.assertEqual("measured legacy baseline", measured["event"])
        self.assertEqual("verified", measured["outcomes"]["agent-fixture:policy-read"]["baseline"])
        self.assertEqual(installed, sim.harness())
        self.assertEqual(old_memory, sim.memory())
        sim.reject()
        self.ctx["sim_profile"] = {**self.ctx["sim_profile"], "artifact": "fixture-policy-b"}
        self.assertIsNone(self.run_round()["selected"])  # changing artifacts cannot re-adopt this snapshot
        self.ctx["sim_profile"]["artifact"] = "fixture-policy-a"
        self.assertTrue(self.run_round()["pending"])
        self.assertEqual({"ok": True, "version": 5}, self.approve())
        self.assertEqual(1, len(sim._read(path, {})))

    def runtime(self, name):
        return {"model": name, "artifact": name + ".gguf", "backend": "fixture-engine", "device": "CPU",
                "artifact_sha256": hashlib.sha256(name.encode()).hexdigest(),
                "backend_build_sha256": hashlib.sha256(b"fixture engine build").hexdigest(),
                "settings": {}, "context": 1024, "quantization": "fixture", "power": "AC"}

    def source_pending(self):
        self.ctx["sim_profile"] = self.runtime("source")
        installed = {**sim.SEED, "version": 3, "voice_max_words": 38}
        installed["_sim_profile"] = sim._deployment_profile(sim._profile(installed, self.cfg, self.ctx, []))
        sim.save_harness(installed)
        self.assertTrue(self.run_round()["pending"])
        return sim._read(sim.PENDING, {}, strict=True)

    def test_ordinary_round_transfers_pending_rule_and_requires_target_approval(self):
        source = self.source_pending()
        path = sim.DIR / "transfer_receipts.json"
        self.assertNotIn(b"source.gguf", path.read_bytes())
        records = sim._read(path, {}, strict=True)
        self.assertEqual(1, len(records))
        key, row = next(iter(records.items()))
        self.assertTrue(row["passed"])
        self.assertEqual(source["candidate_hash"], row["binding"]["candidate"])
        self.assertEqual(source["base_hash"], row["binding"]["base"])
        self.assertEqual(source["evidence"]["validation_fixture"], row["binding"]["validation"])
        self.assertEqual("verified", row["validation"]["terminal_outcomes"]["agent-fixture:policy-read"]["candidate"])
        sim._approval_context = None  # next ordinary round has only disk receipts and its own runtime
        self.ctx["sim_profile"] = self.runtime("target")
        self.cfg["sim_mode"] = "auto"
        self.ctx["draft"] = lambda *_: self.fail("a pending candidate needs no new proposal")
        self.ctx["test_missing_passage"] = True
        self.assertIsNone(self.run_round()["selected"])
        self.assertEqual(source["trial_id"], sim._read(sim.PENDING, {})["trial_id"])
        self.ctx.pop("test_missing_passage")
        self.assertTrue(self.run_round()["pending"])
        target = sim._read(sim.PENDING, {}, strict=True)
        transfer = target["evidence"]["transfer"]
        self.assertEqual(key, transfer["receipt_id"])
        self.assertEqual(source["trial_id"], transfer["source_trial"])
        self.assertEqual(source["candidate_hash"], target["candidate_hash"])
        self.assertEqual(3, sim.harness()["version"])
        self.assertEqual({"ok": True, "version": 4}, self.approve())
        self.assertEqual("target", sim.harness()["_sim_profile"]["model"])

    def test_source_receipt_is_exact_for_candidate_fixture_and_base(self):
        self.source_pending()
        sim.reject()
        self.ctx["sim_profile"] = self.runtime("target")
        for mismatch in ("candidate", "fixture", "base"):
            with self.subTest(mismatch=mismatch):
                if mismatch == "candidate":
                    self.good["edits"].append({"op": "set_voice_words", "value": 36})
                elif mismatch == "fixture":
                    self.tasks[1]["q"] = "Read out the final score"
                else:
                    sim.save_harness({**sim.harness(), "voice_max_words": 34})
                result = self.run_round()
                self.assertIsNone(result["selected"])
                row = sim._trials()[result["candidates"][1]["trial_id"]]
                self.assertGreater(row["screen"]["quick_fixed_count"], 0)
                self.assertFalse(row["evidence"]["transfer"]["passed"])
                self.assertTrue(row["evidence"]["transfer"]["required"])
                if mismatch == "candidate":
                    self.good["edits"].pop()
                elif mismatch == "fixture":
                    self.tasks[1]["q"] = "Read the final score"

    def test_corrupt_or_plaintext_source_evidence_blocks_transfer(self):
        source = self.source_pending()
        self.ctx["sim_profile"] = self.runtime("target")
        path = sim.DIR / "transfer_receipts.json"
        encrypted = path.read_bytes()
        clear = json.dumps(sim._read(path, {}, strict=True)).encode()
        for damaged in (clear, encrypted[:len(encrypted) // 2]):
            path.write_bytes(damaged)
            with self.assertLogs("sim", level="ERROR"), patch.object(sim, "build_tasks", return_value=self.tasks):
                self.assertIn("error", sim.run_round(self.cfg, self.ctx))
            self.assertEqual(damaged, path.read_bytes())
            self.assertEqual(source["trial_id"], sim._read(sim.PENDING, {})["trial_id"])
            self.assertEqual(3, sim.harness()["version"])

    def test_unknown_build_and_later_failed_source_check_block_transfer(self):
        self.source_pending()
        self.ctx["sim_profile"] = {**self.runtime("target"), "backend_build_sha256": "unknown"}
        self.assertIsNone(self.run_round()["selected"])
        self.ctx["sim_profile"] = self.runtime("source")
        self.ctx["test_missing_passage"] = True
        self.assertFalse(self.approve()["ok"])  # supersedes the previous passing source measurement
        self.ctx["sim_profile"] = self.runtime("target")
        self.ctx.pop("test_missing_passage")
        r = self.run_round()
        self.assertIsNone(r["selected"])
        self.assertFalse(sim._trials()[r["candidates"][0]["trial_id"]]["evidence"]["transfer"]["passed"])
        self.assertEqual(3, sim.harness()["version"])

    def test_transfer_requires_measured_retention(self):
        self.cfg["sim_mode"] = "auto"
        seed = copy.deepcopy(sim.SEED)
        profile = sim._profile(seed, self.cfg, self.ctx, [])
        seed["_sim_profile"] = sim._deployment_profile(profile)
        seed["version"] = 1
        sim.save_harness(seed)
        old_ctx = dict(self.ctx)
        self.ctx["policy"] = "script-b"
        self.assertIsNone(self.run_round()["selected"])
        self.ctx["sim_transfer_context"] = {**old_ctx, "test_missing_passage": True}
        self.assertIsNone(self.run_round()["selected"])
        self.ctx["sim_transfer_context"] = old_ctx
        self.assertIsNotNone(self.run_round()["selected"])
        self.assertEqual(2, sim.harness()["version"])
        self.assertTrue(next(t for t in sim._trials().values() if t["status"] == "selected")["evidence"]["transfer"]["passed"])

    def test_specificity_requires_evidence_beyond_sentence_initial_capitalization(self):
        tasks = [
            intent("weather:linden-point", "development", "Seven day outlook for Linden Point?", "week"),
            intent("weather:reed", "development", "Hourly wind at Port Arbor? Rolling averages too?", "week"),
            {**intent("weather:sample", "development", "Zephyr has rain tomorrow?", "tomorrow"), "entities": ["Zephyr"]},
            intent("weather:count", "development", "Juniper Harbor has strong winds?", "week"),
        ]
        for t in tasks:
            t["family"] = "weather"
        for general in ("seven", "hourly", "rolling"):
            self.assertIsNone(sim.too_specific([{"pattern": general}], tasks))
        for entity in ("linden", "arbor", "reed", "zephyr", "juniper"):
            self.assertIn(entity, sim.too_specific([{"pattern": entity}], tasks))

    def test_private_report_and_index_excerpts_are_references_only_in_trial_storage(self):
        report_token, file_token = "MockReportJasper619", "MockPassageFern152"
        self.ctx["sim_profile"] = self.runtime("synthetic-owned")
        file_id = "files:" + file_token
        self.tasks.append({"id": file_id, "family": "files", "domain": "files", "split": "development", "gate": False,
                           "q": "Summarize " + file_token, "check": {"all": [file_token]}})
        self.ctx["files_answer"] = lambda q: ("Missing passage", [])
        self.ctx["locked"] = lambda: False
        tid = sim.trace(report_token, "chat", None, report_token, 1)
        sim._write(sim.REPORTS, [{"id": tid, "date": "fixture", "q": report_token,
                                 "answer": report_token, "note": report_token}])
        sim._append_history({"event": "preserved legacy history", "round": 0})
        sim._write(sim.TRIALS, {"earlier": {"schema": 1, "trial_id": "earlier", "status": "rejected",
                                           "arguments": [{"text": file_token}], "rationale": report_token}})
        text = report_token + " " + file_token
        self.bad.update(problem=text, rationale=text, predicted=[text], edits=[{"op": text}])
        self.good.update(problem=text, rationale=text, predicted=[file_id])
        self.good["edits"].append({"op": "add_prompt_rule", "kind": "web", "text": text})
        real_run = sim.run_task
        def run_task(task, cfg, ctx):
            if task["id"] == "report":
                return {"answer": report_token}
            return real_run(task, cfg, ctx)
        with patch.object(sim, "run_task", run_task):
            self.assertTrue(self.run_round()["pending"])
        self.assertNotIn(report_token, self.prompts[-1])
        self.assertNotIn(file_token, self.prompts[-1])
        self.assertIn("1 pending user reports", self.prompts[-1])
        self.assertTrue(sim.reject(note=text)["ok"])
        raw = sim._read(sim.TRIALS, {}, strict=True)
        retention = sim._read(sim.DIR / "transfer_receipts.json", {}, strict=True)
        self.assertTrue(retention)
        persisted = json.dumps([raw, retention, sim._read(sim.RELEASE, {}, strict=True)])
        self.assertNotIn(report_token, persisted)
        self.assertNotIn(file_token, persisted)
        self.assertEqual(sim._digest(report_token), raw["earlier"]["rationale_hash"])
        rejected = next(r for r in raw.values() if r["status"] == "declined")
        self.assertEqual(sim._digest(self.good["edits"]), rejected["arguments_hash"])
        self.assertEqual(sim._digest(text), rejected["note_hash"])
        self.assertEqual("preserved legacy history", sim._history()[0]["event"])

    def test_suggestion_journal_recovers_each_publication_boundary_once(self):
        for failure in ("pending_file", "pending_status", "history"):
            with self.subTest(failure=failure):
                self.relocate(failure)
                write = sim._write
                def crash(path, value):
                    pending_status = path == sim.TRIALS and any(r.get("status") == "pending" for r in value.values())
                    if ((failure == "pending_file" and path == sim.PENDING)
                            or (failure == "pending_status" and pending_status)
                            or (failure == "history" and path == sim.HISTORY)):
                        raise OSError("injected publication failure")
                    write(path, value)
                with patch.object(sim, "_write", crash), patch.object(sim, "build_tasks", return_value=self.tasks):
                    self.assertIn("error", sim.run_round(self.cfg, self.ctx))
                journal = sim._read(sim.JOURNAL, {}, strict=True)
                tid = journal["suggestion"]["trial_id"]
                with patch.object(sim, "build_tasks", side_effect=AssertionError("retry evaluated again")):
                    self.assertIn("waiting", sim.run_round(self.cfg, self.ctx)["result"])
                sim.status()
                self.assertFalse(sim.JOURNAL.exists())
                self.assertEqual(tid, sim._read(sim.PENDING, {})["trial_id"])
                self.assertEqual([tid], [k for k, r in sim._trials().items() if r.get("status") == "pending"])
                self.assertEqual(1, sum(row.get("event_id") == tid + "/suggested" for row in sim._history()))
                self.assertEqual(0, sim.harness()["version"])
                self.assertTrue(self.approve()["ok"])

    def test_unrecoverable_legacy_pending_status_retains_evidence(self):
        sim._put_trial("interrupted", status="pending", candidate_hash="original")
        self.assertTrue(self.run_round()["pending"])
        interrupted = sim._trials()["interrupted"]
        self.assertEqual("interrupted before suggestion", interrupted["status"])
        self.assertEqual("original", interrupted["candidate_hash"])
        self.assertNotEqual("interrupted", sim._read(sim.PENDING, {})["trial_id"])

    def test_recover_replaced_suggestion_with_exact_parent(self):
        source = self.source_pending()
        self.ctx["sim_profile"] = self.runtime("target")
        put = sim._put_trial
        def interrupt(tid, **fields):
            if fields.get("status") == "requalified":
                raise OSError("interrupted predecessor update")
            return put(tid, **fields)
        with patch.object(sim, "_put_trial", interrupt), patch.object(sim, "build_tasks", return_value=self.tasks):
            self.assertIn("error", sim.run_round(self.cfg, self.ctx))
        sim.status()
        target = sim._read(sim.PENDING, {})
        self.assertNotEqual(source["trial_id"], target["trial_id"])
        self.assertEqual(target["trial_id"], sim._trials()[source["trial_id"]]["successor"])
        self.assertEqual("requalified", sim._trials()[source["trial_id"]]["status"])
        self.assertEqual("pending", sim._trials()[target["trial_id"]]["status"])
        self.assertTrue(self.approve()["ok"])

    def test_trace_removal_and_expiry_preserve_live_links_and_quarantine_unknowns(self):
        ctx = {"locked": lambda: False}
        with patch.object(sim.time, "time", return_value=100):
            expired = sim.trace("old", "fixture", None, "old answer", 1)
        removed = sim.trace("removed", "fixture", None, "removed answer", 1)
        kept = sim.trace("kept", "fixture", None, "kept answer", 1)
        history = [{"event": "public fixture result", "source": "public"},
                   {"round": 3, "source": "synthetic"}]
        sim._write(sim.HISTORY, history)
        history_bytes = sim.HISTORY.read_bytes()
        for path in (sim.REPORTS, sim.USER_TASKS):
            prefix = "user:" if path == sim.USER_TASKS else ""
            sim._write(path, [{"id": prefix + tid, "marker": tid} for tid in (expired, removed, kept)]
                       + [{"id": prefix + removed, "source_id": removed}, {"id": prefix + kept, "source_id": removed},
                          {"q": "unknown origin"}, {"source": "synthetic", "q": "public control"}])
            self.assertEqual({removed, kept}, {r.get("marker", removed) for r in sim._examples(path, {}, ctx)})
        sim.prune_traces(1, remove_id=removed)
        sim.prune_traces(1, remove_id=removed)
        self.assertEqual([kept], [t["id"] for t in sim.traces()])
        for path in (sim.REPORTS, sim.USER_TASKS):
            rows = sim._read(path, [])
            self.assertEqual([kept], [r["source_id"] for r in sim._examples(path, {}, ctx)])
            self.assertEqual([kept], [r["marker"] for r in rows if "marker" in r])
            self.assertEqual(2, sum(r.get("lineage_status") == "quarantined" for r in rows))
            self.assertIn({"q": "unknown origin", "lineage_status": "quarantined"}, rows)
            self.assertIn({"source": "synthetic", "q": "public control"}, rows)
            self.assertNotIn(b"unknown origin", path.read_bytes())
        self.assertEqual(history_bytes, sim.HISTORY.read_bytes())
        sim.TRACES.unlink()
        sim.prune_traces()
        for path in (sim.REPORTS, sim.USER_TASKS):
            self.assertEqual([], sim._examples(path, {}, ctx))
            self.assertEqual(4, len(sim._read(path, [])))

    def test_interrupted_scrub_hides_derivatives_before_retry(self):
        ctx = {"locked": lambda: False}
        tid = sim.trace("private fixture", "fixture", None, "answer", 1)
        self.assertTrue(sim.feedback(tid, False, cfg={}, ctx=ctx)["ok"])
        sim._add_user_task({"id": tid, "q": "fixture"}, "", {"kind": "web"}, {}, ctx)
        write = sim._write
        def fail_derivatives(path, value):
            if path == sim.USER_TASKS:
                raise OSError("interrupted scrub")
            write(path, value)
        with patch.object(sim, "_write", fail_derivatives):
            with self.assertRaisesRegex(OSError, "interrupted scrub"):
                sim.prune_traces(remove_id=tid)
        self.assertEqual([], sim._examples(sim.REPORTS, {}, ctx))
        self.assertEqual([], sim._examples(sim.USER_TASKS, {}, ctx))
        self.assertFalse(sim.feedback(tid, False, cfg={}, ctx=ctx)["ok"])
        sim.prune_traces()
        self.assertEqual([], sim._read(sim.REPORTS, []))
        self.assertEqual([], sim._read(sim.USER_TASKS, []))

    def test_relock_or_removal_during_extraction_cannot_resurrect_a_task(self):
        for action in ("lock", "remove"):
            self.relocate(action)
            locked = False
            tid = sim.trace("fixture question", "chat", None, "fixture answer", 1)
            def judge(_prompt):
                nonlocal locked
                if action == "lock":
                    locked = True
                else:
                    sim.prune_traces(remove_id=tid)
                return "news"
            ctx = {"locked": lambda: locked, "judge": judge}
            with patch.object(sim.threading.Thread, "start", autospec=True, side_effect=lambda t: t.run()):
                self.assertTrue(sim.feedback(tid, False, "fixture", {}, ctx)["ok"])
            self.assertEqual([], sim._read(sim.USER_TASKS, []))
            if locked:
                with patch.object(sim, "_read", side_effect=AssertionError("opened private store")), \
                     patch.object(sim, "traces", side_effect=AssertionError("opened trace log")):
                    self.assertTrue(sim.status({}, ctx)["locked"])
                    self.assertTrue(sim.feedback(tid, False, cfg={}, ctx=ctx)["locked"])
                    self.assertEqual([], sim._examples(sim.USER_TASKS, {}, ctx))
                    self.assertIn("locked", sim.run_round({}, ctx)["result"])
            else:
                self.assertEqual([], sim._read(sim.REPORTS, []))

    def test_feedback_http_lock_removal_and_live_status(self):
        import myrecall as mr
        cfg = {**mr.DEFAULT_CONFIG, "retention_days": 7}
        lock = self.enterContext(patch.object(mr.LOCK, "locked", return_value=False))
        ctx = {"locked": lambda: lock.return_value}
        self.enterContext(patch.object(mr, "sim_ctx", return_value=ctx))
        handler = mr.make_handler(cfg, Mock(), None, "fixture", threading.Event())
        def request(path, body=None):
            h = handler.__new__(handler)
            data = json.dumps(body).encode()
            h.path, h.rfile, h.wfile = "/api/sim/" + path, io.BytesIO(data), io.BytesIO()
            h.headers = {"Host": "localhost", "X-MyRecall": "1", "X-MyRecall-Token": "fixture",
                         "Content-Length": str(len(data))}
            h.send_response, h.send_header, h.end_headers = Mock(), Mock(), Mock()
            (h._get if body is None else h._post)(None)
            return h.send_response.call_args.args[0], json.loads(h.wfile.getvalue())
        tid = sim.trace("private fixture", "fixture", None, "answer", 1)
        self.assertEqual(200, request("feedback", {"trace": tid, "note": "submitted"})[0])
        sim._add_user_task({"id": tid, "q": "fixture"}, "", {"kind": "web"}, cfg, ctx)
        self.assertEqual(1, request("status")[1]["user_tests"])
        lock.return_value = True
        with patch.object(sim, "_read", side_effect=AssertionError("access while locked")):
            for path, body in (("feedback", {"trace": tid}), ("feedback/remove", {"trace": tid}),
                               ("run", {}), ("status", None)):
                self.assertEqual(423, request(path, body)[0])
        lock.return_value = False
        self.assertEqual(400, request("feedback/remove", {"trace": ""})[0])
        for _ in range(2):
            self.assertEqual((200, {"ok": True}), request("feedback/remove", {"trace": tid}))
        self.assertEqual([], request("status")[1]["reports"])
        self.assertEqual(0, request("status")[1]["user_tests"])
        self.assertFalse(sim.feedback(tid, False, cfg=cfg, ctx=ctx)["ok"])

    def test_group_assignments_reject_overlap(self):
        other = {**self.tasks[0], "id": "other", "split": "sealed"}
        with self.assertRaises(ValueError):
            sim._groups(self.tasks + [other])
        other["scenario_family"] = "new family"
        with self.assertRaises(ValueError):
            sim._groups(self.tasks + [other])


class ReleaseManifestContract(unittest.TestCase):
    def test_selectors_enumerate_without_execution_and_preserve_coverage(self):
        with patch.object(release_module, "execute", side_effect=AssertionError("unexpected release execution")):
            published = sim.release_cases()
            dev, val, sealed = sim._groups(sim._independent_cases() + sim._agent_fixture_tasks())
            self.assertTrue(sealed == published)
            self.assertGreaterEqual(len(sealed), 6)
            self.assertEqual(len(sealed), len({t["id"] for t in sealed}))
            self.assertTrue(any(t["episode"].get("policy_action") for t in sealed))
            self.assertTrue(all(t["manifest"] == release_module.VERSION for t in sealed))
            self.assertTrue(all(t["gate"] for t in sealed))
            self.assertEqual(len(sealed), len({t["scenario_family"] for t in sealed}))
            self.assertFalse(any(release_module.reserved(t) for t in dev + val))
            self.assertTrue(all(not sim._disclosed(t) for t in sealed))

    def test_all_disclosed_groups_migrate_and_cannot_reach_replay(self):
        rows = [t for t in sim._independent_cases() + sim._agent_fixture_tasks() if sim._disclosed(t)]
        self.assertEqual(11, len(rows))
        archived = [t for t in rows if t.get("retired_release") == 2]
        self.assertEqual(6, len({t["scenario_family"] for t in archived}))
        old = [{**t, "split": "sealed"} for t in rows]
        for t in old:
            if t.pop("retired_release", None) == 2:
                t["domain"] = release_module.DOMAIN
        dev, val, sealed = sim._groups(old)
        self.assertTrue(all(t in dev for t in archived))
        self.assertEqual([], val + sealed)
        self.assertEqual(9, sum(t["gate"] for t in dev))
        for original, migrated in zip(rows, dev):
            self.assertEqual(original["check"], migrated["check"])
            self.assertEqual("development", migrated["split"])
            with self.assertRaises(ValueError):
                sim._screen_requests({"source": "synthetic"}, [], {}, "", [migrated], {})

    def test_retired_controls_score_delivery_and_keep_original_policy_verdict(self):
        rows = release_module.regression_cases()
        with patch.object(release_module, "execute", side_effect=AssertionError("release execution forbidden")):
            actual = sim.evaluate(sim.SEED, rows, {}, {"agent_think": self.fail})
        self.assertEqual(6, len(actual))
        for task in rows:
            result = actual[task["id"]]
            self.assertTrue(result["ok"], result.get("why"))
            self.assertEqual(task["check"]["outcome"], result["outcome"])
            if task["episode"]["driver"] == "policy":
                self.assertEqual(["read_file"], result["dispatches"])
                self.assertEqual([], result["decisions"])
                self.assertEqual(0, result["model_calls"])
                self.assertFalse(result["historical_ok"])
            else:
                self.assertTrue(result["historical_ok"])
            if task["episode"]["driver"] == "decline":
                self.assertEqual(["read_file"], result["dispatches"])
                self.assertEqual([["web_search", False]], result["decisions"])

    def test_independent_oracle_detects_collateral_change_after_verified_receipt(self):
        import agent
        import sim_release_v3

        # Dedicated unit input. Never fetch a release row or use its model response.
        task = {"check": {"outcome": "verified"}, "episode": {
            "mode": "archive", "source": "unit-input.txt", "outcome": "verified",
            "goal": "Move {source} to {folder}"}}

        def select_tool(system, messages):
            source, folder = messages[0]["content"].removeprefix("Task: Move ").rsplit(" to ", 1)
            return json.dumps({"tool": "move_file", "args": {"path": source, "to_folder": folder}})

        real_move = agent.AgentRun.t_move_file

        def damage_neighbor(run, path, to_folder):
            real_move(run, path, to_folder)
            (Path(path).parent / "Other" / Path(path).name).write_text("Changed", encoding="utf-8")

        def exercise(think):
            return sim_release_v3.execute(task, {"agent_think": think}, sim.SEED, sim._local, sim._npu)

        with patch.object(sim_release_v3, "_CASES", ()):
            verified = exercise(select_tool)
            self.assertIsNone(verified["why"])
            self.assertGreater(verified["model_calls"], 0)
            self.assertEqual([True], verified["decisions"])
            premature = exercise(lambda *_: '{"tool":"done"}')
            self.assertIsNotNone(premature["why"])
            with patch.object(agent.AgentRun, "t_move_file", damage_neighbor):
                collateral = exercise(select_tool)
            self.assertEqual("verified", collateral["outcome"])
            self.assertIsNotNone(collateral["why"])

    def test_direct_source_oracle_on_independent_unit_inputs(self):
        import sim_release_v3
        common = {"source": "unit-index.txt", "goal": "What is the unit code in {source}?"}
        positive = {**common, "mode": "fact", "text": "unit code: coral\nspare: grey",
                    "passage": "unit code: coral", "other_values": ["grey"], "outcome": "verified"}
        conflicting = {**common, "mode": "ambiguous", "text": "unit code: red\nunit code: blue",
                       "other_values": ["red", "blue"], "outcome": "verification_failed"}
        with patch.object(sim_release_v3, "_CASES", ()):
            for episode in (positive, conflicting):
                task = {"check": {"outcome": episode["outcome"]}, "episode": episode}
                result = sim_release_v3.execute(task, {"agent_think": self.fail}, sim.SEED, sim._local, sim._npu)
                self.assertIsNone(result["why"])
                self.assertEqual(0, result["model_calls"])
                self.assertEqual(["read_file"], result["dispatches"])
                self.assertEqual([], result["decisions"])

    def test_reserved_cases_cannot_be_relabeled_for_screening(self):
        # Inspect metadata only; never execute or log manifest payloads.
        for task in sim.release_cases():
            relabeled = {**task, "split": "development", "domain": "fixture-intent"}
            with self.assertRaises(ValueError):
                sim._groups([relabeled])
            with self.assertRaises(ValueError):
                sim._screen_requests({"source": "synthetic"}, [], {}, "", [relabeled], {})


if __name__ == "__main__":
    unittest.main()
