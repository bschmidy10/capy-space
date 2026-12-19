"""The Mac menu-bar icon's live state: the server pushes screen history, Screen Recording access, meeting notes and its
own state over the app's control socket (app/hubmac.py), so the icon is right whichever surface changed it."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import hubmac  # noqa: E402


class _Stop:
    """stop.wait() that lets the loop run `rounds` times."""
    def __init__(self, rounds):
        self.rounds = rounds

    def wait(self, _seconds):
        self.rounds -= 1
        return self.rounds < 0


class MenubarChanges(unittest.TestCase):
    def test_only_changed_known_words(self):
        now = {"history": "paused", "permission": "granted", "notes": "on", "service": "ready"}
        self.assertEqual(hubmac.menubar_changes({}, now),
                         ["history paused", "permission granted", "notes on", "service ready"])
        self.assertEqual(hubmac.menubar_changes(now, {**now, "notes": "off"}), ["notes off"])
        self.assertEqual(hubmac.menubar_changes(now, now), [])

    def test_unknown_words_never_cross(self):
        self.assertEqual(hubmac.menubar_changes({}, {"history": "rm -rf", "notes": "maybe", "other": "on"}), [])


class WatchMenubar(unittest.TestCase):
    def test_pushes_changes_once_and_says_stopping(self):
        states = iter([
            {"history": "on", "permission": "granted", "notes": "off"},
            {"history": "on", "permission": "granted", "notes": "off"},
            {"history": "paused", "permission": "granted", "notes": "on"},  # paused and notes started on the web
        ])
        with patch.object(hubmac, "_send", return_value=True) as send:
            hubmac.watch_menubar(_Stop(2), lambda: next(states), interval=0)
        sent = [call.args[0] for call in send.call_args_list]
        self.assertEqual(sent, ["history on", "permission granted", "notes off", "service ready",
                                "history paused", "notes on", "service stopping"])

    def test_retries_what_the_app_did_not_take(self):
        answers = iter([False, False, False, False, True, True, True, True, True])
        with patch.object(hubmac, "_send", side_effect=lambda _cmd: next(answers)) as send:
            hubmac.watch_menubar(_Stop(1), lambda: {"history": "on", "permission": "granted", "notes": "off"},
                                 interval=0)
        sent = [call.args[0] for call in send.call_args_list]
        self.assertEqual(sent[:4], sent[4:8])  # the app wasn't listening yet: the same four again
        self.assertEqual(sent[-1], "service stopping")

    def test_a_failing_read_sends_nothing(self):
        def broken():
            raise OSError("database is locked")
        with patch.object(hubmac, "_send", return_value=True) as send:
            hubmac.watch_menubar(_Stop(0), broken, interval=0)
        self.assertEqual([call.args[0] for call in send.call_args_list], ["service stopping"])


if __name__ == "__main__":
    unittest.main()
