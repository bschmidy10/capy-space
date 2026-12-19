"""Full Agent page in headless Edge with a real AgentRun constrained to one disposable note."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

if sys.platform != "win32":
    raise unittest.SkipTest("the Agent page fixture drives qualification/visible_episodes.py, which runs on Windows (WebView2)")

import test_capyplugins_ui as browser_fixture

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "qualification"), str(ROOT / "app")]
import visible_episodes as visible


class AgentPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        browser_fixture.PluginsBrowserTests.setUpClass()
        cls.browser = browser_fixture.PluginsBrowserTests.config["browser"]
        cls.node = browser_fixture.PluginsBrowserTests.node
        cls.env = browser_fixture.PluginsBrowserTests.env

    def episode(self, check_races=False):
        with tempfile.TemporaryDirectory(prefix="capy-agent-ui-") as tmp, patch.dict(os.environ,
                USERPROFILE=tmp, LOCALAPPDATA=tmp, MYRECALL_ROOT=str(Path(tmp) / "MyRecall")):
            import agent
            trial = visible.Trial({"family": "approved-move", "server": "fixture"}, agent)
            cls = agent.AgentRun
            trial.original_block, trial.original_run = cls._blocked, cls._run
            token = secrets.token_urlsafe(32)
            with visible.service(trial, ROOT / "app", token) as server, \
                    patch.object(cls, "_blocked", lambda run, tool, args: trial.fenced(run, tool, args)), \
                    patch.object(cls, "_run", lambda run, tool, args: trial.dispatch(run, tool, args)), \
                    patch.object(agent.shieldpolicy, "_STATE_PATH", Path(tmp) / "shield.json"):
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                cfg = dict(browser=self.browser, url=f"http://127.0.0.1:{server.server_port}/?view=agent&t={token}",
                           task=trial.task, card=trial.exact_card, receipt="\u2713 Verified file at " + str(trial.dest),
                           checkRaces=check_races)
                try:
                    result = subprocess.run([self.node, str(Path(__file__).with_name("agent_poll_fixture.cjs"))],
                                            input=json.dumps(cfg), text=True, env=self.env, capture_output=True, timeout=35)
                finally:
                    if trial.run:
                        trial.run.stop()
                        trial.run._thread.join(2)
                    server.shutdown()
                    thread.join()
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("verified", trial.run.outcome)
            self.assertTrue(trial.same_file(trial.dest))
            self.assertFalse(trial.src.exists())
            self.assertEqual(trial.actions, ["move_file"])
            self.assertEqual(len(trial.decisions), 1)
            self.assertEqual(trial.run.model_calls, 0)
            return json.loads(result.stdout)

    def test_stale_actions_and_poll_cadence(self):
        self.episode(check_races=True)

    def test_visible_approved_move(self):
        power = os.environ.get("CAPY_AGENT_UI_POWER") or visible.episodes.power_source()
        count = int(os.environ.get("CAPY_AGENT_UI_SAMPLES", "1"))
        self.assertIn(count, range(1, 9))
        with visible.hardware.monitor_power(power) as events:
            rows = [self.episode() for _ in range(count)]
        self.assertTrue(all(e["source"] == power for e in events), events)
        print(json.dumps({"trials": rows, "power_events": events}), flush=True)


if __name__ == "__main__":
    unittest.main()
