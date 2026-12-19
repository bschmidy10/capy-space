"""The chat model starts loading when someone is about to ask, and startup timings reach the health report."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))


def setUpModule():
    global mr
    temp = tempfile.TemporaryDirectory(prefix="capy-startup-")
    unittest.addModuleCleanup(temp.cleanup)
    env = patch.dict(os.environ, LOCALAPPDATA=temp.name, MYRECALL_ROOT=str(Path(temp.name) / "MyRecall"),
                     USERPROFILE=temp.name)
    env.start()
    unittest.addModuleCleanup(env.stop)
    import myrecall as mr


class PrepareChatModel(unittest.TestCase):
    cfg = {"llm_autostart": True, "llm_url": "http://127.0.0.1:8090/v1"}

    def test_starts_one_background_load_when_the_model_is_down(self):
        with patch.object(mr, "_port_open", return_value=False), patch.object(mr, "ensure_llm") as ensure, \
             patch.object(mr.threading, "Thread") as thread:
            self.assertTrue(mr.prepare_llm(self.cfg))
        thread.assert_called_once_with(target=ensure, args=(self.cfg,), name="llm-prepare", daemon=True)
        thread.return_value.start.assert_called_once_with()

    def test_does_nothing_when_loaded_loading_or_not_ours_to_start(self):
        with patch.object(mr.threading, "Thread", side_effect=AssertionError("started a load")):
            with patch.object(mr, "_port_open", return_value=True):
                self.assertFalse(mr.prepare_llm(self.cfg))
            with patch.object(mr, "_port_open", return_value=False):
                self.assertFalse(mr.prepare_llm(dict(self.cfg, llm_autostart=False)))
                self.assertFalse(mr.prepare_llm(dict(self.cfg, llm_url="https://example.invalid/v1")))
                with mr._llm_start_lock:
                    self.assertFalse(mr.prepare_llm(self.cfg))


if __name__ == "__main__":
    unittest.main()
