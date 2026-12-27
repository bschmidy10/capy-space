"""What Ask Capy knows about the chat model's download (llmbackend.setup_state) and says when it isn't here yet."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import capyguide  # noqa: E402
import llmbackend  # noqa: E402
import myrecall  # noqa: E402

CFG = {"llm_url": "http://127.0.0.1:18181/v1", "llm_model": "local/capy-chat-vl:Q4_0", "llm_backend": "llamacpp"}


class SetupState(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.root = self.home / "MyRecall"
        self.chat = self.home / ".cache/geniex/models/local/capy-chat-vl"
        for path in (self.root / "data", self.root / "models", self.chat):
            path.mkdir(parents=True)
        self.paths = (None, None)
        for target in (patch.object(llmbackend, "ROOT", self.root), patch.object(llmbackend, "IS_MAC", True),
                       patch.object(llmbackend.Path, "home", return_value=self.home),
                       patch.object(llmbackend, "gguf_paths", side_effect=lambda cfg: self.paths)):
            target.start()
            self.addCleanup(target.stop)

    def progress(self, label, total, done, age=0):
        part = self.chat / "capy-chat-Q4_0.gguf.part"
        part.write_bytes(b"x" * done)
        line = self.root / "data/setup-progress.tsv"
        line.write_text(f"{label}\t{total}\t{part}\n", encoding="utf-8")
        for path in (part, line):
            os.utime(path, (time.time() - age,) * 2)

    def state(self):
        s = llmbackend.setup_state(CFG)
        return s["state"], s["part"], s["percent"]

    def test_missing_until_a_download_starts(self):
        self.assertEqual(self.state(), ("missing", "", None))
        self.assertIn("Download AI models…", llmbackend.setup_message(CFG))

    def test_percent_of_the_chat_model(self):
        self.progress("chat model Gemma 4 E4B (Apache-2.0)", 200, 84)
        self.assertEqual(self.state(), ("downloading", "chat", 42))
        self.assertIn("still downloading (42%", llmbackend.setup_message(CFG))

    def test_checking_the_finished_search_model_is_still_downloading(self):
        part = self.root / "models/embeddinggemma-300M-Q8_0.gguf.part"
        part.write_bytes(b"x")
        self.assertEqual(self.state(), ("downloading", "other", None))
        os.utime(part, (time.time() - 600,) * 2)
        self.assertEqual(self.state()[0], "missing")

    def test_quitting_stops_the_download_at_once(self):
        self.progress("chat model Gemma 4 E4B (Apache-2.0)", 200, 84)
        (self.root / "data/setup-progress.tsv").write_text("stopped\n", encoding="utf-8")
        self.assertEqual(self.state(), ("missing", "", None))

    def test_a_stopped_download_is_not_in_progress(self):
        self.progress("chat model Gemma 4 E4B (Apache-2.0)", 200, 84, age=600)
        self.assertEqual(self.state()[0], "missing")

    def test_an_unknown_size_has_no_percent(self):
        self.progress("search model EmbeddingGemma 300M", 0, 10)
        self.assertEqual(self.state(), ("downloading", "other", None))

    def test_still_downloading_between_two_files(self):
        (self.root / "models/embeddinggemma-300M-Q8_0.gguf").write_bytes(b"x")
        self.assertEqual(self.state(), ("downloading", "other", None))

    def test_ready_waits_for_the_vision_projector_only_while_it_downloads(self):
        self.paths = (self.chat / "capy-chat-Q4_0.gguf", None)
        self.assertEqual(self.state()[0], "ready")  # someone's own text-only model
        self.progress("Gemma 4 E4B vision projector", 100, 50)
        self.assertEqual(self.state(), ("downloading", "other", 50))
        self.paths = (self.chat / "capy-chat-Q4_0.gguf", self.chat / "capy-chat-mmproj-Q8_0.gguf")
        self.assertEqual(self.state()[0], "ready")

    def test_other_engines_are_ready(self):
        self.assertEqual(llmbackend.setup_state(dict(CFG, llm_backend="geniex"))["state"], "ready")
        self.assertEqual(llmbackend.setup_state(dict(CFG, llm_url="https://models.example/v1"))["state"], "ready")

    def test_a_question_asked_too_early_gets_a_plain_answer(self):
        missing = FileNotFoundError("no chat model (GGUF) found for llama.cpp - set llm_gguf in config.json")
        with patch.object(myrecall, "_port_open", return_value=False), \
             patch.object(myrecall.shieldlocal, "chat_config", return_value=18181), \
             patch.object(myrecall.shieldlocal, "launch_inputs"), \
             patch.object(llmbackend, "command", side_effect=missing):
            reply = myrecall.ensure_llm(dict(CFG, llm_autostart=True))
        self.assertIn("Capy needs its chat model", reply)
        self.assertNotIn("GGUF", reply)

    def test_the_questions_offered_meanwhile_need_no_model(self):
        for question in ("What can you do?", "What’s a 20% tip on $64?", "How many days until New Year’s Day?"):
            with self.subTest(question=question):
                self.assertTrue(capyguide.local_answer(question, {}))


if __name__ == "__main__":
    unittest.main()
