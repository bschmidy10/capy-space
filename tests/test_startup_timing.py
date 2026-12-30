"""The chat model starts loading (and reads Capy's instructions) when someone is about to ask; first-word times are kept."""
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


class _Now:
    """threading.Thread stand-in that runs the target at start()."""
    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class PrepareChatModel(unittest.TestCase):
    cfg = {"llm_autostart": True, "llm_url": "http://127.0.0.1:8090/v1", "llm_model": "fixture"}

    def test_loads_the_model_then_caches_the_instructions(self):
        with patch.object(mr, "_port_open", return_value=False), patch.object(mr, "ensure_llm", return_value=None) as ensure, \
             patch.object(mr, "prime_chat") as prime, patch.object(mr.threading, "Thread", _Now):
            self.assertTrue(mr.prepare_llm(self.cfg))
        ensure.assert_called_once_with(self.cfg)
        prime.assert_called_once_with(self.cfg)

    def test_a_failed_load_does_not_prime(self):
        with patch.object(mr, "_port_open", return_value=False), patch.object(mr, "ensure_llm", return_value="no model"), \
             patch.object(mr, "prime_chat") as prime, patch.object(mr.threading, "Thread", _Now):
            mr.prepare_llm(self.cfg)
        prime.assert_not_called()

    def test_loaded_model_only_refreshes_the_cache_when_due(self):
        with patch.object(mr, "_port_open", return_value=True), patch.object(mr, "ensure_llm") as ensure, \
             patch.object(mr, "prime_chat") as prime, patch.object(mr.threading, "Thread", _Now):
            with patch.object(mr, "_prime_due", return_value=True):
                self.assertFalse(mr.prepare_llm(self.cfg))
            prime.assert_called_once_with(self.cfg)
            with patch.object(mr, "_prime_due", return_value=False):
                self.assertFalse(mr.prepare_llm(self.cfg))
            self.assertEqual(prime.call_count, 1)
        ensure.assert_not_called()

    def test_does_nothing_when_loading_or_not_ours_to_start(self):
        with patch.object(mr.threading, "Thread", side_effect=AssertionError("started a load")):
            with patch.object(mr, "_port_open", return_value=False):
                self.assertFalse(mr.prepare_llm(dict(self.cfg, llm_autostart=False)))
                self.assertFalse(mr.prepare_llm(dict(self.cfg, llm_url="https://example.invalid/v1")))
                with mr._llm_start_lock:
                    self.assertFalse(mr.prepare_llm(self.cfg))


class PrimeChat(unittest.TestCase):
    cfg = PrepareChatModel.cfg

    def setUp(self):
        mr._primed.update(key="", at=0.0)

    def test_sends_the_everyday_instructions_once(self):
        import contextlib
        import io
        import json
        sent = []

        @contextlib.contextmanager
        def model(req, timeout):
            sent.append(json.loads(req.data))
            yield io.BytesIO(b"{}")
        with patch.object(mr.shieldlocal, "open_model", model), patch.object(mr, "memory_block", return_value="\n- Likes tea"), \
             patch("llmbackend.choose", return_value="llamacpp"):
            self.assertTrue(mr.prime_chat(self.cfg))
            self.assertFalse(mr.prime_chat(self.cfg))  # same instructions, just cached
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["max_tokens"], 1)
        self.assertTrue(sent[0]["cache_prompt"])
        self.assertEqual(sent[0]["messages"][0], {"role": "system",
                                                  "content": mr.chat_system("\n- Likes tea") + mr.capyguide.guidance({})})

    def test_geniex_has_no_prompt_cache_to_fill(self):
        with patch("llmbackend.choose", return_value="geniex"), \
             patch.object(mr.shieldlocal, "open_model", side_effect=AssertionError("sent")):
            self.assertFalse(mr.prime_chat(self.cfg))

    def test_a_model_error_is_quiet(self):
        with patch("llmbackend.choose", return_value="llamacpp"), patch.object(mr, "memory_block", return_value=""), \
             patch.object(mr.shieldlocal, "open_model", side_effect=OSError("refused")):
            self.assertFalse(mr.prime_chat(self.cfg))
        self.assertEqual(mr._primed["key"], "")


class FirstWordTimes(unittest.TestCase):
    def test_recent_first_words_are_summarized_against_the_target(self):
        mr.HEALTH.pop("first_words", None)
        self.assertEqual(mr.first_word_summary(), {})
        for seconds in (0.4, 0.6, 2.5, 0.8):
            mr.record_first_word(seconds)
        self.assertEqual(mr.first_word_summary(), {"answers": 4, "median_s": 0.8, "slowest_s": 2.5, "under_target": 3,
                                                   "target_s": 1.0})


class WindowReadAheadRoute(unittest.TestCase):
    def test_reads_ahead_only_with_window_context_on_and_unlocked(self):
        import screenctx
        cfg = {"screen_aware": True}
        with patch.object(mr, "CAPTURE_OS", True), patch.object(mr, "capture_available", return_value=True), \
             patch.object(screenctx, "prefetch", return_value=True) as read:
            with patch.object(mr.LOCK, "grant_id", return_value=b"g"):
                self.assertTrue(mr.prefetch_window(cfg))
                self.assertFalse(mr.prefetch_window({"screen_aware": False}))
                self.assertFalse(mr.prefetch_window({**cfg, "config_recovery_required": True}))
            with patch.object(mr.LOCK, "grant_id", return_value=None):
                self.assertFalse(mr.prefetch_window(cfg))
        read.assert_called_once()


if __name__ == "__main__":
    unittest.main()
