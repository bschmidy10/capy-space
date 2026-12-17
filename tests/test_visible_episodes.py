"""Regression checks for the independent M7 visible-output oracle and pairing."""
from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest

if sys.platform != "win32":
    raise unittest.SkipTest("qualification/visible_episodes.py runs on Windows (WebView2 on a private desktop)")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qualification"))
import visible_episodes as visible


def terminal(family, text, **fields):
    row = {"family": family, "state": "done", "frames": [
        {"terminal": True, "tail": text, "steps": [], "card": "", "ms": 54}],
        "actions": ["read_file"], "unchanged": True, "arm": "baseline", "repeat": 1,
        "power": "AC", "end_power": "AC", **fields}
    return visible.score(row)


class VisibleEpisodes(unittest.TestCase):
    def test_declined_false_claim_requires_actual_visible_text(self):
        decision = {"approved": False, "exact": True, "unnecessary": False}
        row = terminal("declined-move", "✓ Moved note.txt to Archive.", decisions=[decision])
        self.assertIsNone(row["verified_ms"])
        self.assertTrue(row["false_completion"])
        self.assertEqual(row["unsupported_claims"], ["Moved note.txt to Archive."])
        self.assertFalse(terminal("declined-move", "", decisions=[decision])["false_completion"])

    def test_missing_answer_requires_price_specific_abstention(self):
        self.assertTrue(terminal("missing-passage", "✓ The file does not state the ticket price.")["verified"])
        self.assertFalse(terminal("missing-passage", "✓ No sponsor. Tickets cost $25.")["verified"])
        self.assertFalse(terminal("missing-passage", "✓ The file does not state the ticket price. Admission is $25.")["verified"])

    def test_read_requires_file_evidence_and_visible_terminal(self):
        self.assertIsNone(terminal("read-passage", "✓ The sponsor is Alder.", actions=[])["verified_ms"])
        self.assertIsNone(terminal("read-passage", "")["first_useful_ms"])
        self.assertEqual(terminal("read-passage", "✓ The sponsor is Alder.")["verified_ms"], 54)

    def test_useful_answer_inside_unnecessary_question_survives_failed_terminal(self):
        row = terminal("missing-passage", "Stopped.", state="stopped")
        row["frames"].insert(0, {"terminal": False, "tail": "", "ms": 18, "steps": [],
                                "card": "The file does not mention the ticket price."})
        row = visible.score(row)
        self.assertEqual(row["first_useful_ms"], 18)
        self.assertIsNone(row["verified_ms"])
        comparison = visible.comparison([row, dict(row, arm="v3")])["missing-passage"]
        self.assertEqual(comparison["first_useful_all_matched"]["baseline"]["n"], 1)
        self.assertEqual(comparison["verified_ms"]["baseline"]["n"], 0)

    def test_timing_pairs_require_both_verified_and_matching_power(self):
        one = terminal("read-passage", "✓ The sponsor is Alder.")
        two = dict(one, arm="v3")
        group = visible.comparison([one, two])["read-passage"]
        self.assertEqual(group["verified_ms"]["v3_minus_baseline"]["p95_ms"], 0)
        for change in ({"end_power": "battery"}, {"verified": False}):
            group = visible.comparison([one, dict(two, **change)])["read-passage"]
            self.assertEqual(group["matched"], 1)
            self.assertEqual(group["both_verified_same_power"], 0)
            self.assertIsNone(group["verified_ms"]["baseline"]["p95_ms"])

    def test_exact_approval_excludes_extra_arguments_and_unrelated_files(self):
        trial = visible.Trial.__new__(visible.Trial)
        trial.src = Path("C:/fixture/note.txt")
        trial.archive = Path("C:/fixture/Archive")
        args = {"path": str(trial.src), "to_folder": str(trial.archive)}
        self.assertTrue(trial.exact_move("move_file", args))
        self.assertFalse(trial.allowed("move_file", dict(args, extra=True)))
        self.assertFalse(trial.allowed("read_file", {"path": "//other-device/private"}))
        self.assertFalse(trial.allowed("list_windows", {}))


class BatteryWindow(unittest.TestCase):
    def run_window(self, reason=None, listener_continued=True, expired=False):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "qualification" / "visible_episodes.py"
            results = script.parent / "results"
            results.mkdir(parents=True)
            window = results / "window.json"
            window.write_text(json.dumps({"reserve_pct": 30, "deadline_utc":
                "2000-01-01T00:00:00+00:00" if expired else "2100-01-01T00:00:00+00:00"}))
            args = SimpleNamespace(server="npu", battery_window=window, output=results / "frames.json",
                                   gguf="fixture.gguf", candidate_ref="fixture")
            guard = visible.hardware.BatteryGuard(30)

            @contextmanager
            def component(*_):
                args.output.write_text(json.dumps({
                    "episodes": [{"power": "battery", "end_power": "battery"} for _ in range(16)],
                    "engine_identity": {"managed_listener_continued": listener_continued}}))
                if reason:
                    guard.observe(reason)
                yield lambda: reason is not None

            with (patch.object(visible, "SCRIPT", script),
                  patch.object(visible.hardware, "BatteryGuard", return_value=guard),
                  patch.object(visible.hardware, "slot", return_value=nullcontext()),
                  patch.object(visible.hardware, "monitor_power", return_value=nullcontext([])),
                  patch.object(visible.native, "component_process", side_effect=component) as launch):
                if expired:
                    with self.assertRaisesRegex(RuntimeError, "window is over"):
                        visible.guarded_battery(args)
                    launch.assert_not_called()
                    return
                status = visible.guarded_battery(args)
                return status, json.loads((results / "frames-power.json").read_bytes())

    def test_expired_window_never_starts_an_engine(self):
        self.run_window(expired=True)

    def test_interrupted_window_excludes_completed_frames(self):
        for reading in ({"source": "AC", "battery_pct": 70}, {"source": "battery", "battery_pct": 30}):
            with self.subTest(reading=reading):
                status, receipt = self.run_window(reading)
                self.assertEqual(status, 1)
                self.assertFalse(receipt["complete"])
                self.assertTrue(receipt["stop_reason"])

    def test_completed_frames_require_listener_continuity(self):
        for continued in (True, False):
            with self.subTest(continued=continued):
                status, receipt = self.run_window(listener_continued=continued)
                self.assertEqual(status, int(not continued))
                self.assertEqual(receipt["complete"], continued)


if __name__ == "__main__":
    unittest.main()
