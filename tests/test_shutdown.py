"""The server must start without its embedding engine and must always end after SIGTERM."""
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())

import myrecall  # noqa: E402


class MissingEngine(unittest.TestCase):
    def tearDown(self):
        myrecall.HEALTH.pop("embeddings_error", None)

    def test_a_refused_engine_is_recorded_instead_of_raised(self):
        embedder = myrecall.Embedder({"embed_port": myrecall.shieldlocal.EMBED, "embed_model": "models/embed.gguf"})
        with patch.object(myrecall.shieldlocal, "engine",
                          side_effect=PermissionError("not the installed Capy engine")):
            self.assertFalse(myrecall.start_embedder(embedder))
        self.assertIn("installed Capy engine", myrecall.HEALTH["embeddings_error"])

    def test_a_later_successful_start_clears_the_error(self):
        myrecall.HEALTH["embeddings_error"] = "old"
        embedder = myrecall.Embedder({"embed_port": myrecall.shieldlocal.EMBED, "embed_model": "models/embed.gguf"})
        with patch.object(embedder, "_start"):
            self.assertTrue(myrecall.start_embedder(embedder))
        self.assertNotIn("embeddings_error", myrecall.HEALTH)


@unittest.skipIf(sys.platform == "win32", "POSIX signals")
class ShutdownDeadline(unittest.TestCase):
    def test_a_stuck_main_thread_still_ends_and_stops_children(self):
        """A main thread blocked in native code never sees KeyboardInterrupt: the deadline ends the process anyway."""
        script = textwrap.dedent(f"""
            import os, signal, subprocess, sys, threading, time
            sys.path.insert(0, {str(APP)!r})
            import myrecall
            myrecall.SHUTDOWN_GRACE_SECONDS = 0.5
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            myrecall.HELPERS["fixture"] = child
            def handler(signum, frame):
                myrecall._SHUTDOWN_DEADLINE.set()
                threading.Thread(target=myrecall._exit_after_deadline, daemon=True).start()
            signal.signal(signal.SIGTERM, handler)
            print(child.pid, flush=True)
            threading.Event().wait()  # stands in for a blocking native call that never returns
        """)
        env = dict(os.environ, LOCALAPPDATA=tempfile.mkdtemp())
        proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, env=env)
        try:
            child = int(proc.stdout.readline())
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=10), 0)
            deadline = time.time() + 5
            while time.time() < deadline:
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(child, signal.SIGKILL)
                self.fail("the helper process outlived the server")
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
