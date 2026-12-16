"""Call detection on a Mac ("Take meeting notes?"): Core Audio's answer mapped to call apps, the watcher using it,
and the commands the server sends the menu-bar app. Native calls are faked, so this runs on any OS; on a Mac the
last test also asks the real Core Audio."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import calls_mac  # noqa: E402
import hubmac  # noqa: E402
import meetings  # noqa: E402


class BundleNames(unittest.TestCase):
    def test_apps_and_their_helpers(self):
        cases = {
            "us.zoom.xos": "Zoom", "us.zoom.CptHost": "Zoom", "com.microsoft.teams2": "Teams",
            "com.microsoft.teams2.helper.Renderer": "Teams", "com.google.Chrome.helper": "Chrome",
            "com.apple.WebKit.GPU": "Safari", "com.apple.avconferenced": "FaceTime", "com.hnc.Discord.helper": "Discord",
            "Cisco-Systems.Spark": "Webex",
        }
        for bundle, name in cases.items():
            self.assertEqual(calls_mac.app_for_bundle(bundle), name, bundle)

    def test_unknown_and_lookalike_bundles(self):
        for bundle in ("", "org.python.python", "com.apple.dictation", "us.zoom.xosevil", "com.google.Chromecast"):
            self.assertIsNone(calls_mac.app_for_bundle(bundle), bundle)

    def test_browser_names_match_windows(self):
        import ast
        tree = ast.parse((APP / "calls.py").read_text(encoding="utf-8"))
        windows = next(ast.literal_eval(n.value) for n in tree.body
                       if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "BROWSERS")
        self.assertEqual(calls_mac.BROWSERS - windows, {"Safari"})  # same names, so "Never ask" lists carry over

    def test_four_character_codes(self):
        self.assertEqual(calls_mac.PROCESS_OBJECT_LIST, 0x70727323)  # 'prs#'
        self.assertEqual(calls_mac.PROCESS_IS_RUNNING_INPUT, 0x70697269)  # 'piri'
        self.assertEqual(calls_mac.SCOPE_GLOBAL, 0x676C6F62)  # 'glob'


class MicUsers(unittest.TestCase):
    def test_process_list_wins(self):
        rows = [{"pid": 7, "exe": "us.zoom.xos", "name": "us.zoom.xos", "app": "Zoom"}]
        with patch.object(calls_mac, "_process_users", return_value=rows), \
             patch.object(calls_mac, "_fallback_users", side_effect=AssertionError):
            self.assertEqual(calls_mac.mic_users(), rows)

    def test_fallback_without_process_list(self):
        apps = [(5, "us.zoom.xos"), (6, "com.google.Chrome"), (8, "com.apple.Notes")]
        with patch.object(calls_mac, "_process_users", return_value=None), \
             patch.object(calls_mac, "input_device_running", return_value=True), \
             patch.object(calls_mac, "running_apps", return_value=apps):
            users = calls_mac.mic_users()
        self.assertEqual([(u["pid"], u["app"]) for u in users], [(5, "Zoom")])

    def test_fallback_with_idle_microphone(self):
        with patch.object(calls_mac, "_process_users", return_value=None), \
             patch.object(calls_mac, "input_device_running", return_value=False), \
             patch.object(calls_mac, "running_apps", side_effect=AssertionError):
            self.assertEqual(calls_mac.mic_users(), [])

    @unittest.skipUnless(sys.platform == "darwin", "asks the real Core Audio")
    def test_real_core_audio_answers(self):
        users = calls_mac.mic_users()
        self.assertIsInstance(users, list)
        for user in users:
            self.assertGreater(user["pid"], 0)


class _Stop:
    """stop.wait() that lets the watcher loop `rounds` times, moving the clock 2 s each time."""
    def __init__(self, rounds, clock):
        self.rounds, self.clock = rounds, clock

    def wait(self, seconds):
        self.clock[0] += seconds
        self.rounds -= 1
        return self.rounds < 0


class WatcherOnMac(unittest.TestCase):
    def setUp(self):
        self.prompts, self.notices = [], []
        self.cfg = {"meetings_detect": "ask"}
        self.saved = (meetings._cfg, meetings._prompt, meetings._quiet, meetings._notify)
        meetings._cfg, meetings._prompt = self.cfg, lambda app: self.prompts.append(app) or True
        meetings._quiet, meetings._notify = (lambda: None), (lambda event, app: self.notices.append((event, app)))

    def tearDown(self):
        meetings._cfg, meetings._prompt, meetings._quiet, meetings._notify = self.saved

    def run_watcher(self, users, rounds, recorder=None):
        clock = [1000.0]
        watcher = meetings.CallWatcher()
        with patch.object(sys, "platform", "darwin"), \
             patch.object(calls_mac, "mic_users", side_effect=lambda: users(clock[0])), \
             patch.object(meetings.shieldpolicy, "enabled", return_value=False), \
             patch.object(meetings.time, "time", side_effect=lambda: clock[0]), \
             patch.object(meetings, "REC", recorder or meetings.Recorder()):
            watcher.run(_Stop(rounds, clock))
        return watcher

    def test_battery_and_off_mode_check_less_often(self):
        zoom = [{"pid": 9, "exe": "us.zoom.xos", "name": "", "app": "Zoom"}]
        for mode, on_battery, users, expected in (("ask", True, [], 5), ("ask", False, [], 2), ("ask", True, zoom, 2),
                                                  ("off", False, zoom, 10)):
            with self.subTest(mode=mode, on_battery=on_battery, call=bool(users)):
                self.cfg["meetings_detect"] = mode
                clock, waits = [1000.0], []
                stop = _Stop(3, clock)
                original = stop.wait
                stop.wait = lambda seconds: waits.append(seconds) or original(seconds)
                asked = []
                with patch.object(sys, "platform", "darwin"), \
                     patch.object(calls_mac, "mic_users", side_effect=lambda: asked.append(1) or users), \
                     patch.object(meetings.shieldpolicy, "enabled", return_value=False), \
                     patch.object(meetings, "_on_battery", return_value=on_battery), \
                     patch.object(meetings.time, "time", side_effect=lambda: clock[0]), \
                     patch.object(meetings, "REC", meetings.Recorder()):
                    meetings.CallWatcher().run(stop)
                self.assertEqual(waits[1:], [expected] * (len(waits) - 1))
                self.assertEqual(bool(asked), mode != "off")  # off: the OS isn't asked who has the mic at all

    def test_uses_core_audio_on_a_mac(self):
        with patch.object(sys, "platform", "darwin"):
            self.assertIs(meetings.mic_source(), calls_mac)

    def test_offers_notes_once_the_call_holds_the_mic(self):
        zoom = [{"pid": 9, "exe": "us.zoom.xos", "name": "us.zoom.xos", "app": "Zoom"}]
        watcher = self.run_watcher(lambda now: zoom, rounds=8)
        self.assertEqual(self.prompts, ["Zoom"])
        self.assertEqual(watcher.prompt["app"], "Zoom")

    def test_browsers_and_our_own_process_are_skipped(self):
        users = [{"pid": 4, "exe": "com.google.Chrome.helper", "name": "", "app": "Chrome"},
                 {"pid": os.getpid(), "exe": "us.zoom.xos", "name": "", "app": "Zoom"}]
        self.run_watcher(lambda now: users, rounds=8)
        self.assertEqual(self.prompts, [])

    def test_auto_notes_start_and_stop_with_notices(self):
        self.cfg["meetings_detect"] = "auto"
        zoom = [{"pid": 9, "exe": "us.zoom.xos", "name": "", "app": "Zoom"}]

        class Recorder:
            current = None

            def start(self, sources, title, auto_app=None):
                self.current = {"auto_app": auto_app}
                return {"recording": True}

            def stop(self, summarize=True):
                self.current = None
                return {"id": "abc"}

        recorder = Recorder()
        watcher = self.run_watcher(lambda now: zoom if now < 1030 else [], rounds=40, recorder=recorder)
        self.assertEqual(self.notices, [("started", "Zoom"), ("ended", "Zoom")])
        self.assertEqual(watcher.ended["app"], "Zoom")
        self.assertIsNone(recorder.current)


class MenuBarCommands(unittest.TestCase):
    def test_call_commands(self):
        with patch.object(hubmac, "_send", return_value=True) as send:
            self.assertTrue(hubmac.call_prompt("GoTo Meeting"))
            self.assertTrue(hubmac.call_notice("ended", "Zoom"))
            self.assertFalse(hubmac.call_notice("deleted", "Zoom"))
            self.assertFalse(hubmac.call_prompt("Zoom\nhide"))
            self.assertFalse(hubmac.call_prompt(""))
            self.assertFalse(hubmac.call_prompt("x" * 41))
        self.assertEqual([c.args[0] for c in send.call_args_list], ["callprompt GoTo Meeting", "callended Zoom"])


if __name__ == "__main__":
    unittest.main()
