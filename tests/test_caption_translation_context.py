"""Check delayed subtitle translation without audio capture or a model process."""
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"


class DrainingQueue(Queue):
    def get(self):
        return super().get(block=False)


def check_context():
    sys.path.insert(0, str(APP))
    import livecaptions

    cfg = {"captions_translate_to": "English", "llm_model": "local/fixture",
           "llm_url": "http://127.0.0.1:18181/v1"}
    with patch.object(livecaptions.Engine, "translator", lambda self: None):
        engine = livecaptions.Engine(cfg, Queue())
    engine.tr_q = DrainingQueue()
    engine.running.set()
    revision = "synthetic"
    engine.finish("Earlier subtitle.", "en", engine.running, revision)
    for sentence in ("Uno.", "Dos.", "Tres."):
        engine.finish(sentence, "es", engine.running, revision)

    requests = []

    def reply(request, timeout):
        requests.append(json.loads(request.data)["messages"][-1]["content"])
        return BytesIO(b'{"choices":[{"message":{"content":"Fixture translation."}}]}')

    with patch.object(livecaptions.mr, "ensure_llm", return_value=None), \
         patch.object(livecaptions.shieldlocal, "open_model", side_effect=reply):
        try:
            engine.translator()
        except Empty:
            return requests


class CaptionTranslationTests(unittest.TestCase):
    def test_delayed_subtitles_use_only_context_before_their_sentence(self):
        # Capy's module-level paths are fixed on first import. Isolate the app and its native dependencies.
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, MYRECALL_ROOT=home, LOCALAPPDATA=home, USERPROFILE=home)
            result = subprocess.run([sys.executable, "-I", "-B", __file__, "--fixture"],
                                    env=env, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [
            "(Previous context, do not translate: Earlier subtitle.)\n\nSentence: Uno.",
            "(Previous context, do not translate: Earlier subtitle. Uno.)\n\nSentence: Dos.",
            "(Previous context, do not translate: Uno. Dos.)\n\nSentence: Tres.",
        ])


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        sys.path.insert(0, str(APP))
        with patch("shieldpolicy.require_unprotected", return_value="synthetic"):
            print(json.dumps(check_context()))
    else:
        unittest.main()
