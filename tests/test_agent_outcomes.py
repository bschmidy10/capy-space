"""Offline Windows regressions. Run with venv/Scripts/python.exe -B tests/test_agent_outcomes.py."""
import shutil
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def call(tool, **args):
    return json.dumps({"tool": tool, "args": args})


DONE = call("done", summary="Everything is done.")


class AgentOutcomes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="capy-receipt-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root), USERPROFILE=str(self.root)))
        global agent, settings_agent, convo
        import agent
        self.enterContext(patch.object(agent.shieldpolicy, "_STATE_PATH", self.root / "shield.json"))
        agent.shieldpolicy.set_enabled(False)
        import settings_agent
        import convo
        self.enterContext(patch.object(agent, "system_prompt", return_value=agent.SYSTEM))
        self.enterContext(patch.object(agent.AgentRun, "_init_desktop", side_effect=AssertionError("live UI")))
        self.src = self.root / "note.txt"
        self.src.write_text("The exhibit opens on 14 May. The sponsor is Alder.", encoding="utf-8")
        self.dest = self.root / "Archive"
        self.move = call("move_file", path=str(self.src), to_folder=str(self.dest))
        self.task = f"Move {self.src} into {self.dest}."
        self.read = call("read_file", path=str(self.src))
        self.file_task = f"Read {self.src} and tell me the exhibit sponsor."
        self.dispatches = []
        self.waits = []

    def episode(self, task, replies, decide=None, dispatch=None, **ctx):
        script = iter(replies)
        def think(_system, _history):
            return next(script, DONE)

        # Never consult the real desktop, settings, models, memory, web or files.
        original = agent.AgentRun._run
        def guarded(run, tool, args):
            self.dispatches.append(tool)
            if dispatch:
                return dispatch(run, tool, args)
            if tool in ("move_file", "rename_file", "read_file"):
                for k in ("path", "to_folder"):
                    if k in args:
                        self.assertTrue(Path(args[k]).resolve().is_relative_to(self.root))
                return original(run, tool, args)
            raise AssertionError("Unexpected dispatch: " + tool)
        context = {"think": think, "file_context": lambda p: (Path(p).read_text(encoding="utf-8"), None),
                   "locked": lambda: False, **ctx}
        with patch.object(agent.AgentRun, "_run", guarded):
            run = agent.AgentRun(task, context)
            deadline = time.monotonic() + 8
            seen = set()
            try:
                while run._thread.is_alive() and time.monotonic() < deadline:
                    status = run.public()
                    pending = status["pending"]
                    if pending and pending["id"] not in seen:
                        self.waits.append(status)
                        seen.add(pending["id"])
                        if decide:
                            decide(run, pending)
                        else:
                            self.assertTrue(run.decide(True, decision_id=pending["id"]))
                    run._thread.join(.005)
                self.assertFalse(run._thread.is_alive(), run.public())
            finally:
                if run._thread.is_alive():
                    run.stop()
                    run._thread.join(1)
        self.assertFalse(run.decide(True), "late approval")
        state = run.public()
        self.assertIsNone(state["pending"])
        self.assertEqual(state["state"] == "done", state["outcome"] == "verified")
        return run

    def test_approved_move_identity_and_payload(self):
        identity = self.src.stat().st_ino
        run = self.episode(self.task, [self.move])
        self.assertEqual(run.outcome, "verified")
        self.assertEqual(self.dispatches, ["move_file"])
        self.assertFalse(self.src.exists())
        self.assertEqual((self.dest / self.src.name).stat().st_ino, identity)
        receipt, = run.public()["receipts"]
        self.assertEqual(receipt["file_id"], str(identity))
        self.assertEqual(receipt["destination"], str(self.dest / self.src.name))
        self.assertEqual(run.summary, receipt["summary"])

    def test_literal_move_proposes_exact_paths_without_planning(self):
        self.dest.mkdir()
        self.src = self.src.rename(self.root / "quote into review.txt")
        identity = self.src.stat().st_ino
        def approve(run, pending):
            self.assertTrue(self.src.exists())
            self.assertFalse((self.dest / self.src.name).exists())
            self.assertEqual(run.receipts, [])
            self.assertEqual({"path": str(self.src), "to_folder": str(self.dest)}, pending["args"])
            self.assertFalse(run.decide(True, decision_id="other"))
            self.assertTrue(run.decide(True, decision_id=pending["id"]))
            self.assertFalse(run.decide(True, decision_id=pending["id"]))
        task = f'Please move "{self.src}" into "{self.dest}".'
        run = self.episode(task, [DONE], approve)
        self.assertEqual((run.model_calls, run.outcome), (0, "verified"))
        self.assertEqual(self.dispatches, ["move_file"])
        self.assertEqual((self.dest / self.src.name).stat().st_ino, identity)
        self.assertEqual(run.receipts[0]["file_id"], str(identity))
        self.assertTrue(run.receipts[0]["matches_task"])

    def test_literal_move_rejects_ambiguous_or_special_operands(self):
        paths = (str(self.src), str(self.dest))
        self.assertEqual(agent._literal_move(self.task), paths)
        self.assertEqual(agent._literal_move(f'Move "{self.src}" to "{self.dest}"'), paths)
        for task in (self.task + " Open the report.", self.task.rstrip(".") + " and open it",
                     f"Move two files into {self.dest}", f"Move {self.src} to Archive",
                     f"Move {self.src} to {self.dest} if it is empty", f'Move "{self.src} to "{self.dest}"',
                     f'Move "{self.src}:stream" into "{self.dest}"', f'Move "{self.src.parent}\\*.txt" to "{self.dest}"',
                     f'Move "{self.src.parent}\\..\\file.txt" to "{self.dest}"',
                     f'Move "\\\\example.invalid\\folder\\file.txt" to "{self.dest}"',
                     self.task + " " * 1000 + " only if approved by finance"):
            with self.subTest(task=task):
                self.assertIsNone(agent._literal_move(task))
        if os.name != "nt":
            for source in (f"{self.root}/../file.txt", "//example.invalid/folder/file.txt"):
                with self.subTest(source=source):
                    self.assertIsNone(agent._literal_move(f'Move "{source}" to "{self.dest}"'))
        # A complete-looking target that is absent might be a new filename.
        self.assertEqual(self.episode(self.task, [DONE]).model_calls, 1)
        self.assertEqual(self.dispatches, [])

    def test_literal_move_skip_stop_and_lock(self):
        self.dest.mkdir()
        for action, outcome in (("skip", "skipped"), ("stop", "cancelled"), ("lock", "refused")):
            locked = threading.Event()
            def decide(run, card):
                if action == "stop":
                    run.stop()
                else:
                    if action == "lock":
                        locked.set()
                    self.assertTrue(run.decide(action != "skip", decision_id=card["id"]))
            run = self.episode(self.task, [DONE], decide, locked=locked.is_set)
            self.assertEqual((run.outcome, run.model_calls, run.receipts), (outcome, 0, []))
            self.assertTrue(self.src.is_file())
            self.assertEqual(self.dispatches, [])

    def test_literal_move_rechecks_file_and_directory_after_approval(self):
        self.dest.mkdir()
        for change in ("folder", "file", "permission"):
            def replace(run, card):
                if change == "folder":
                    self.dest.rename(self.root / "old-folder")
                    self.dest.mkdir()
                elif change == "file":
                    self.src.rename(self.root / "original")
                    self.src.write_text("replacement")
                else:
                    self.enterContext(patch.object(agent.shieldpolicy, "require_local_storage_path",
                                                   side_effect=PermissionError("local access revoked")))
                self.assertTrue(run.decide(True, decision_id=card["id"]))
            run = self.episode(self.task, [DONE], replace)
            self.assertEqual((run.model_calls, run.outcome), (0, "verification_failed"))
            self.assertFalse(run.receipts)
            self.assertEqual(self.dispatches, [])
            self.assertFalse((self.dest / self.src.name).exists())

    def test_literal_move_retry_needs_new_decision_and_stops_at_two(self):
        self.dest.mkdir()
        def decide(run, card):
            if len(self.waits) == 2:
                self.assertFalse(run.decide(True, decision_id=self.waits[0]["pending"]["id"]))
            self.assertTrue(run.decide(True, decision_id=card["id"]))
        run = self.episode(self.task, [DONE], decide, dispatch=lambda *_: "claimed success")
        self.assertEqual((run.model_calls, run.outcome), (0, "verification_failed"))
        self.assertEqual(self.dispatches, ["move_file", "move_file"])
        self.assertEqual(len(self.waits), 2)
        self.assertFalse(run.receipts)
        self.assertTrue(self.src.is_file())

    def test_preexisting_destination(self):
        self.dest.mkdir()
        other = self.dest / self.src.name
        other.write_text("different item", encoding="utf-8")
        run = self.episode(self.task, [self.move, DONE])
        self.assertEqual(run.state, "verification_failed")
        self.assertTrue(self.src.exists())
        self.assertEqual(other.read_text(), "different item")
        self.assertEqual(self.dispatches, [])

    def test_already_satisfied_requires_observed_source_identity(self):
        run = self.episode(f"Move {self.src} to {self.root}", [
            call("move_file", path=str(self.src), to_folder=str(self.root))])
        self.assertTrue(run.receipts[0]["already_satisfied"])
        self.assertEqual(run.state, "done")
        self.assertEqual(self.dispatches, [])
        self.dest.mkdir()
        self.src.rename(self.dest / self.src.name)
        run = self.episode(self.task, [self.move])
        self.assertEqual(run.state, "verification_failed")

    def test_calling_it_the_file_names_the_same_file(self):
        for task, want in (("Rename the file /a b/x.txt to y.txt", ("rename_file", ("/a b/x.txt", "y.txt"))),
                           ("Please rename my file called x.txt to y.txt", ("rename_file", ("x.txt", "y.txt"))),
                           ("Move file x.txt into Docs", ("move_file", ("x.txt", "Docs"))),
                           ("Read the file x.txt and tell me the rent", ("file_answer", ("x.txt", "the rent"))),
                           ("Rename the files x.txt to y.txt", ("rename_file", ("the files x.txt", "y.txt"))),
                           ("Rename the file to y.txt", ("rename_file", ("the file", "y.txt")))):
            with self.subTest(task=task):
                self.assertEqual(want, agent._goal(task))

    def test_rename_and_wrong_action_or_arguments(self):
        rename = call("rename_file", path=str(self.src), new_name="renamed.txt")
        run = self.episode(self.task, [rename, DONE])
        self.assertEqual(run.state, "partial")
        self.assertFalse(run.receipts[0]["matches_task"])
        renamed = self.root / "renamed.txt"
        self.assertTrue(renamed.is_file())
        renamed.rename(self.src)
        run = self.episode(f"Rename {self.src} to renamed.txt", [rename])
        self.assertEqual(run.state, "done")

    def test_wrong_file_wrong_folder_compound_task(self):
        for task in [f"Move other.txt to {self.dest}", f"Move {self.src} to Other",
                     self.task.rstrip(".") + " and open the report"]:
            with self.subTest(task=task):
                run = self.episode(task, [self.move, DONE])
                self.assertEqual(run.state, "partial")
                self.assertFalse(run.receipts[0]["matches_task"])
                (self.dest / self.src.name).rename(self.src)

    def test_skip_stop_and_decision_ids(self):
        for stop, expected in [(False, "skipped"), (True, "stopped")]:
            def decide(run, p):
                self.assertFalse(run.decide(True, decision_id="different-run:1"))
                self.assertFalse(run.decide(True))
                self.assertFalse(run.decide("yes", decision_id=p["id"]))
                if stop:
                    run.stop()
                else:
                    self.assertTrue(run.decide(False, decision_id=p["id"]))
                    self.assertFalse(run.decide(True, decision_id=p["id"]))
            run = self.episode(self.task, [self.move, DONE], decide)
            self.assertEqual(run.state, expected)
            self.assertEqual(run.model_calls, 1)
            self.assertEqual(self.dispatches, [])
            self.assertTrue(self.src.exists())

    def test_failed_tool_and_successful_no_op(self):
        for fails in (True, False):
            def dispatch(*args):
                if fails:
                    raise OSError("fixture denied")
                return "moved to Archive"
            run = self.episode(self.task, [self.move, DONE], dispatch=dispatch)
            self.assertEqual(run.state, "verification_failed")
            self.assertFalse(run.receipts)
            self.assertTrue(self.src.is_file())
            self.assertNotIn("Everything is done", run.summary)

    def test_retry_bound_and_fresh_approval(self):
        run = self.episode(self.task, [self.move] * 5, dispatch=lambda *_: "ok")
        self.assertEqual(run.state, "verification_failed")
        self.assertEqual(len(self.dispatches), 2)
        self.assertEqual(len({s["pending"]["id"] for s in self.waits}), 2)

    def test_retry_checks_original_identity(self):
        def replace_source(*_):
            self.src.rename(self.root / "original.txt")
            self.src.write_text("replacement")
        run = self.episode(self.task, [self.move, self.move], dispatch=replace_source)
        self.assertEqual(run.state, "verification_failed")
        self.assertEqual(len(self.dispatches), 1)
        self.assertEqual(self.src.read_text(), "replacement")

    def test_collision_during_approval(self):
        def decide(run, p):
            self.dest.mkdir()
            (self.dest / self.src.name).write_text("arrived while waiting")
            run.decide(True, decision_id=p["id"])
        run = self.episode(self.task, [self.move, DONE], decide)
        self.assertEqual(run.outcome, "verification_failed")
        self.assertEqual(self.dispatches, [])

    def test_completed_despite_late_exception_never_repeats_write(self):
        def dispatch(run, tool, args):
            run.t_move_file(**args)
            raise OSError("late failure")
        run = self.episode(self.task, [self.move, self.move], dispatch=dispatch)
        self.assertEqual(run.state, "done")
        self.assertEqual(self.dispatches, ["move_file"])

    def test_retry_succeeds_only_with_second_decision(self):
        def dispatch(run, tool, args):
            if len(self.dispatches) == 2:
                run.t_move_file(**args)
        def decide(run, p):
            if len(self.waits) == 2:
                self.assertFalse(run.decide(True, decision_id=self.waits[0]["pending"]["id"]))
            self.assertTrue(run.decide(True, decision_id=p["id"]))
        run = self.episode(self.task, [self.move, self.move], decide, dispatch)
        self.assertEqual(run.state, "done")
        self.assertEqual(len(self.waits), 2)
        self.assertEqual(run.receipts[0]["step"], 2)

    def test_wrong_file_id_at_destination(self):
        def dispatch(*_):
            self.src.rename(self.root / "original.txt")
            self.dest.mkdir()
            (self.dest / self.src.name).write_bytes((self.root / "original.txt").read_bytes())
        run = self.episode(self.task, [self.move, DONE], dispatch=dispatch)
        self.assertEqual(run.state, "verification_failed")

    def test_premature_and_invalid_budget(self):
        run = self.episode(self.task, [DONE])
        self.assertEqual(run.state, "verification_failed")
        with patch.object(agent, "MAX_STEPS", 3):
            run = self.episode(self.task, ["bad", '{"tool":[]}', '{"tool":"done","args":5}'])
        self.assertEqual(run.state, "budget_exhausted")
        self.assertEqual(run.model_calls, 3)
        self.assertEqual(run.steps, [])
        self.assertEqual(self.dispatches, [])

    def test_general_read_file_answer_returns_only_relevant_source_literal(self):
        for answer in ["Alder", "The exhibit is sponsored by Alder.", "Birch. And it costs $15."]:
            run = self.episode(self.file_task, [self.read, call("done", summary=answer)])
            self.assertEqual(run.state, "done")
            self.assertEqual(run.summary, "note.txt reads: The sponsor is Alder.")
            self.assertEqual(run.receipts[0]["passage"], "The sponsor is Alder.")
            self.assertEqual(run.receipts[0]["step"], 1)

    def test_blank_refusal_wrong_source_conflict_and_missing_fact(self):
        # A bare name still requires the planner to resolve the file and identify evidence.
        self.file_task = "Read note.txt and tell me the exhibit sponsor."
        for answer in ["", "  ", "I don't know.", "The file does not give a sponsor."]:
            self.assertEqual(self.episode(self.file_task, [self.read, call("done", summary=answer)]).state,
                             "verification_failed")
        wrong = self.root / "other.txt"
        wrong.write_bytes(self.src.read_bytes())
        self.assertEqual(self.episode(self.file_task, [call("read_file", path=str(wrong)), DONE]).state,
                         "verification_failed")
        task = f"Read {self.src} and tell me the exhibit ticket price. Say if the file doesn't give a price."
        self.assertEqual(self.episode(task, [self.read, call("done", summary="$15")]).state, "verification_failed")
        self.src.write_text("The exhibit sponsor is Alder. The exhibit sponsor is Birch.")
        self.assertEqual(self.episode(self.file_task, [self.read, DONE]).state, "verification_failed")

    def test_named_file_operation_does_not_consult_personal_memory(self):
        memory = Mock(side_effect=AssertionError("The requested file operation has a complete scope"))
        run = self.episode(self.task, [self.move], memory=memory)
        self.assertEqual(run.state, "done")
        memory.assert_not_called()

    def test_named_document_ends_on_evidence_even_if_planner_would_ask(self):
        question = f"Read {self.src} and tell me the ceremony date."
        for passage, result in [("The ceremony date is in another notice.", "verification_failed"),
                                ("The ceremony date is 14 May.", "done")]:
            self.src.write_text(passage)
            self.dispatches.clear()
            run = self.episode(question, [call("ask_user", question="Can you supply the date?")])
            self.assertEqual(run.state, result)
            self.assertEqual(self.dispatches, ["read_file"])
            self.assertEqual(run.model_calls, 0)
            self.assertEqual(self.waits, [])

    def test_file_paraphrase_unknown_subject_and_price(self):
        task = f'Read "{self.src}" and tell me who funds the exhibit.'
        run = self.episode(task, [self.read, call("done", summary="Alder")])
        self.assertEqual(run.summary, "note.txt reads: The sponsor is Alder.")
        for source in ["The exhibit opens in May. The museum sponsor is Birch.",
                       "The exhibit sponsor is not specified.", "Who is the exhibit sponsor?"]:
            with self.subTest(source=source):
                self.src.write_text(source)
                self.assertEqual(self.episode(task, [self.read, DONE]).state, "verification_failed")
        self.src.write_text("The exhibit price will be announced in future.")
        self.assertEqual(self.episode(f"Read {self.src} and tell me the exhibit price.",
                                      [self.read, DONE]).state, "verification_failed")

    def test_locked_status_hides_old_passage(self):
        locked = threading.Event()
        run = self.episode(self.file_task, [self.read, call("done", summary="Alder")], locked=locked.is_set)
        self.assertIn("Alder", run.public()["summary"])
        locked.set()
        self.assertNotIn("Alder", json.dumps(run.public()))
        self.assertEqual(run.public()["receipts"], [])

    def test_positive_and_conflicting_field(self):
        task = f"What is the sponsor in {self.src}?"
        self.src.write_text("Sponsor: Alder\nDate: May")
        self.assertEqual(self.episode(task, [self.read]).state, "done")
        self.src.write_text("Sponsor: Alder\nSponsor: Birch")
        self.assertEqual(self.episode(task, [self.read, DONE]).state, "verification_failed")

    def test_focus_observed_and_unobserved(self):
        # The Win32 foreground check; on a Mac agent_mac reads the frontmost window instead.
        with patch.object(agent, "MAC", False), patch.object(agent.AgentRun, "_find", return_value=(29, "Fixture window")):
            for foreground, expected in [(29, "done"), (31, "verification_failed")]:
                with patch.object(agent, "user32", GetForegroundWindow=lambda: foreground):
                    run = self.episode("Focus Fixture window", [call("focus_window", title="Fixture window"), DONE],
                                       dispatch=lambda *_: "focused")
                    self.assertEqual(run.state, expected)

    def test_unknown_id_and_no_verify_for_dispatch(self):
        self.enterContext(patch.object(agent, "MAC", False))  # Win32 dispatch checks; agent_mac does its own
        for tool in ("click", "type_text"):
            run = self.episode("Click Save", [call(tool, id="e190", text="hello"), DONE])
            self.assertEqual(run.state, "verification_failed")
            self.assertEqual(self.dispatches, [])
        run = self.episode("Press Tab", [call("press_keys", keys="tab"), DONE], dispatch=lambda *_: "ok")
        self.assertEqual(run.state, "partial")

    def test_dated_final_score_requires_event_teams_status_and_statistic(self):
        task = "What was the final score for Owls vs Foxes on 2026-01-20?"
        game = {"id": "7", "date": "2026-01-20T18:00:00Z", "completed": True, "state": "post",
                "away": {"id":"a","name":"Owls","score":"4"}, "home":{"id":"b","name":"Foxes","score":"2"}}
        for change, expected in [({}, "done"), ({"id": ""}, "verification_failed"),
                                 ({"date":"2026-01-21T18:00:00Z"}, "verification_failed"),
                                 ({"completed":False}, "verification_failed"),
                                 ({"home":{"id":"b","name":"Bears","score":"2"}}, "verification_failed"),
                                 ({"away":{"id":"a","name":"Owls"}}, "verification_failed")]:
            info = {"cards":[{"games":[dict(game, **change)]}]}
            run = self.episode(task, [call("web_search", q=task), DONE], event_lookup=lambda q: info)
            self.assertEqual(run.state, expected)
            if run.receipts:
                self.assertEqual(run.receipts[0]["event_id"], "7")
                self.assertIn("Owls 4, Foxes 2", run.summary)

    def test_complete_public_lookup_preserves_source_scope_without_planning(self):
        question = "Final score of Jades vs Loons on 2025-04-09"
        source = Mock(return_value={"cards": []})
        personal = Mock(side_effect=AssertionError("No personal memory for a public fact"))
        result = self.episode(question, [], event_lookup=source, memory=personal)
        self.assertEqual(result.state, "verification_failed")
        self.assertEqual(result.model_calls, 0)
        source.assert_called_once_with(question)
        personal.assert_not_called()
        source.reset_mock()
        result = self.episode(question, [], event_lookup=source, memory=personal, web_enabled=False)
        self.assertEqual(result.state, "refused")
        self.assertEqual(result.model_calls, 0)
        source.assert_not_called()

    def test_lock_after_approval_and_outbound_approval_after_read(self):
        locked = threading.Event()
        def on_approve(run, p):
            locked.set()
            run.decide(True, decision_id=p["id"])
        self.assertEqual(self.episode(self.task, [self.move], on_approve, locked=locked.is_set).state, "refused")
        self.assertFalse(self.dispatches)
        self.episode("Research something", [self.read, call("web_search", q="fiction")],
                     decide=lambda run, p: run.decide(False, decision_id=p["id"]))
        self.assertEqual(self.waits[-1]["pending"]["tool"], "web_search")
        self.assertEqual(self.dispatches, ["read_file"])

    @patch("agent.AgentRun._init_desktop", new=lambda self: None)
    def test_direct_lookups_do_not_invent_completion_or_consult_memory(self):
        memory = Mock(side_effect=AssertionError("memory"))
        for task, tool, args in (("Which windows are open?", "list_windows", {}),
                                 ("Find files named Annual Report.pdf", "search_files", {"q": 'name:"Annual Report.pdf"'}),
                                 ("Search my screen history for June budget", "search_history", {"q": "June budget"})):
            dispatch = Mock(return_value="- Example")
            run = self.episode(task, [], dispatch=dispatch, memory=memory)
            dispatch.assert_called_once_with(run, tool, args)
            self.assertEqual((run.state, run.model_calls, run.summary, run.receipts), ("answered", 0, "- Example", []))
        self.assertEqual(self.episode("Calculate 28 * 4", []).summary, "28 * 4 = 112")
        self.assertEqual(self.episode("List open windows", [], locked=lambda: True).state, "refused")
        for task in ("Find files named report and email them", "Search my files for PDF then move it", "List open windows and close Mail"):
            self.assertIsNone(agent._lookup(task))
        memory.assert_not_called()

    def test_pinned_task_and_correction_survive_many_tool_results(self):
        calls = [call("ask_user", question="Which folder?")]
        calls.extend(call("search_files", q=str(i)) for i in range(9))
        histories = []
        def think(system, history):
            histories.append(history)
            return calls.pop(0) if calls else DONE
        task = "Locate the proposal. Leave the originals alone."
        self.episode(task, [], think=think, dispatch=lambda run, tool, args: "data" * 950 + args["q"],
                     decide=lambda run, p: run.decide(True, "Use Archive B", decision_id=p["id"]))
        self.assertEqual(len(histories), 11)
        last = histories[-1]
        self.assertLessEqual(len(last), 11)
        self.assertIn(task, last[0]["content"])
        self.assertIn("Use Archive B", last[0]["content"])
        self.assertIn('"q": "8"', last[-2]["content"])
        self.assertTrue(last[-1]["content"].endswith("</data>"))
        self.assertLessEqual(sum(len(m["content"]) for m in last), 11500)

    def test_repeated_lookups_and_invalid_steps_stop_early(self):
        run = self.episode("Look around", [call("list_windows")] * 8, dispatch=lambda *_: "Same")
        self.assertEqual((run.state, run.model_calls), ("verification_failed", 3))
        run = self.episode("Look around", ["malformed"] * 10)
        self.assertEqual((run.state, run.model_calls), ("budget_exhausted", 3))

    @patch("agent.AgentRun._init_desktop", new=lambda self: None)
    def test_public_step_label_and_private_window_title(self):
        run = self.episode("Look around", [json.dumps({"tool": "list_windows", "thought": "Wrong label"}),
                                           call("web_search", q="example")], dispatch=lambda *_: "Private title",
                           decide=lambda run, p: run.decide(False, decision_id=p["id"]))
        self.assertEqual(run.steps[0]["thought"], "List open windows")
        self.assertEqual(self.waits[-1]["pending"]["tool"], "web_search")
        self.assertEqual(self.dispatches, ["list_windows"])

    def test_informational_and_refusal(self):
        self.assertEqual(self.episode("Explain gravity", [call("done", summary="Masses attract.")]).state, "answered")
        self.assertEqual(self.episode("Type my password", [DONE]).state, "refused")
        self.assertFalse(self.dispatches)

    @unittest.skipUnless(sys.platform in ("win32", "darwin"), "device settings change on Windows and macOS")
    def test_settings_readback_and_voice_apply(self):
        c = convo.Conversation()
        c.ctx = {"cfg": {}, "agent": lambda: None, "apply_setting": settings_agent.apply}
        c._say = Mock()
        with patch.object(settings_agent, "_set_volume") as write, patch.object(settings_agent.time, "sleep"):
            for readings, success in [([10, 20], True), ([10, 10, 20], True), ([10, 10, 10], False),
                                      ([10, None, None], False)]:
                c.pending = {"title": "volume", "action": "volume", "value": 20}
                with patch.object(settings_agent, "_read", side_effect=readings):
                    c._respond("yes")
                self.assertEqual(c._say.call_args.args[0].startswith("Verified"), success)
            self.assertEqual(write.call_count, 4)
            with self.assertRaises(ValueError):
                settings_agent.apply("volume", True)
            self.assertEqual(write.call_count, 4)

    def test_voice_approves_only_the_narrated_decision(self):
        c = convo.Conversation()
        c.active.set()
        spoken = []
        def decide(run, p):
            c.ctx = {"cfg": {}, "agent": lambda: run, "locked": lambda: False}
            def say(text):
                spoken.append(text)
                if text.endswith("Should I?"):
                    c._respond("yes", (run.run_id, "old-step", "approve"))
                    self.assertFalse(run._decision.is_set())
                    c._respond("yes", c.agent_asked)
            c._say = say
            with patch.dict(sys.modules, {"tts": types.SimpleNamespace(speaker=lambda: Mock(busy=lambda: False))}):
                c._narrate_agent()
        run = self.episode(self.task, [self.move], decide)
        self.assertEqual(run.outcome, "verified")
        self.assertIn("That request is no longer pending.", spoken)
        self.assertEqual(spoken[-1], run.summary)
        self.assertEqual(self.dispatches, ["move_file"])

    def test_voice_narrates_terminal_summary(self):
        c = convo.Conversation()
        c.active.set()
        c._say = Mock()
        with patch.dict(sys.modules, {"tts": types.SimpleNamespace()}):
            for run in [self.episode(self.task, [DONE]), self.episode(self.file_task, [self.read, call("done", summary="Alder")]),
                        self.episode(self.task, [self.move], lambda r, p: r.stop())]:
                c.ctx = {"agent": lambda: run}
                c._narrate_agent()
                c._say.assert_called_with(run.summary)

    @unittest.skipUnless(shutil.which("node"), "drives the overlay page with Node.js, which isn't installed")
    @unittest.skipUnless(sys.platform == "win32", "the pilot worker simulates a Windows process and file system")
    def test_overlay_dom_with_real_http_decision_and_stop(self):
        import agent_pilot
        node = shutil.which("node")
        for case in agent_pilot.CASES:
            if case["id"] in ("successful_move", "cancellation", "premature_completion"):
                with self.subTest(case=case["id"]):
                    row = agent_pilot.episode(case, APP, node, self.root / case["id"])
                    self.assertTrue(row["passed"], (row["errors"], row.get("error")))
                    self.assertEqual("✓" in row["terminal_display"], case["id"] == "successful_move")


if __name__ == "__main__":
    unittest.main(verbosity=2)
