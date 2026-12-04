"""Private chat bridge parity using only ephemeral loopback, synthetic material and a spawned fixture engine."""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import nativemodel
import trustedlocal

BUILT_DLL = ROOT / "native/target/release/capy_model.dll"
MODEL = "local/capy-chat-vl:Q4_0"

ENGINE = """
import json, socket, sys
from pathlib import Path
mode, root = sys.argv[1], Path(sys.argv[2])
with socket.socket() as server:
    server.bind(('127.0.0.1', 0))
    server.listen()
    server.settimeout(5)
    print(server.getsockname()[1], flush=True)
    peer, _ = server.accept()
    with peer:
        peer.settimeout(3)
        reader = peer.makefile('rb')
        method = reader.readline()
        if not method:
            (root / 'observed').write_text('no bytes')
        else:
            assert method == b'POST /v1/chat/completions HTTP/1.1\\r\\n'
            headers = {}
            while True:
                line = reader.readline()
                if line == b'\\r\\n': break
                key, value = line.decode().split(':',1)
                headers[key.lower()] = value.strip()
            wire = reader.read(int(headers['content-length']))
            # Only test-generated payloads are stored in this disposable fixture.
            (root / 'request.json').write_bytes(wire)
            if mode == 'idle':
                peer.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: 100\\r\\n\\r\\n')
                try: closed = peer.recv(1) == b''
                except ConnectionResetError: closed = True
                (root / 'observed').write_text('closed' if closed else 'unexpected data')
            else:
                answer = {'model': 'different' if mode=='wrong-model' else 'capy-chat-Q4_0.gguf',
                          'choices':[{'message':{'content':'  Fixture answer \\u2603.\\n'}}]}
                data = json.dumps(answer).encode()
                if mode == 'oversize':
                    peer.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: 2000001\\r\\n\\r\\n')
                else:
                    peer.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: '
                                 + str(len(data)).encode() + b'\\r\\n\\r\\n' + data)
                (root / 'observed').write_text('replied')
print('finished fixture connection', flush=True)
sys.stdin.buffer.read(1)  # keep the attested process alive through the final grant check
"""


class Routing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {"llm_url": "http://127.0.0.1:18181/v1", "llm_model": MODEL}
        self.messages = [{"role":"user", "content":"Synthetic?"}]
        self.legacy = self.enterContext(patch.object(trustedlocal, "post", return_value={
            "choices":[{"message":{"content":"legacy answer"}}]}))
        self.owner = Mock()
        self.ensure = Mock(return_value=None)

    def chat(self, messages=None, tokens=650, schema=None):
        return trustedlocal.chat(self.cfg, self.root, self.ensure, lambda: self.owner, lambda: True,
                                 self.messages if messages is None else messages, tokens, response_schema=schema)

    def test_unsupported_or_unstaged_inputs_keep_their_payload(self):
        self.enterContext(patch.object(nativemodel, "_DLL", self.root / "absent.dll"))
        for model, tokens, schema, messages in [
            (MODEL, 650, None, self.messages), ("local/other", 401, None, self.messages),
            (MODEL, 300, {"type":"object"}, self.messages), (MODEL, 8192, None, self.messages),
            (MODEL, 420, None, [{"role":"user","name":"fixture","content":"Named sender"}]),
        ]:
            with self.subTest(model=model, limit=tokens, schema=schema):
                self.cfg["llm_model"] = model
                self.legacy.reset_mock()
                self.assertEqual(self.chat(messages, tokens, schema), "legacy answer")
                self.legacy.assert_called_once()
                payload = self.legacy.call_args.args[2]
                self.assertEqual(payload["messages"], messages)
                self.assertEqual(payload["max_tokens"], tokens)
                self.assertEqual(payload["temperature"], 0.2)
                self.assertIs(payload["stream"], False)
                if schema:
                    self.assertEqual(payload["response_format"]["json_schema"]["schema"], schema)

    @unittest.skipUnless(os.name == "nt", "Windows native bridge")
    def test_selection_finishes_before_loading_or_trusting_a_handle(self):
        staged = self.root / "synthetic.dll"
        staged.touch()
        with patch.object(nativemodel, "_DLL", staged), patch.object(nativemodel, "_load") as loader:
            for messages in [
                [{"role":"tool","content":"legacy tool text"}],
                [{"role":"user","content":"abc","name":"legacy sender"}],
                [{"role":"user","content":"s"*65537}],
                [{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/webp;base64,UklGRg=="}}]}],
            ]:
                self.assertEqual(self.chat(messages), "legacy answer")
            for value in (False, 8193, 0):
                self.assertEqual(self.chat(tokens=value), "legacy answer")
            self.assertEqual(self.chat(schema={"type":"object"}), "legacy answer")
            self.cfg["llm_model"] = "local/another"
            self.assertEqual(self.chat(), "legacy answer")
            loader.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows native bridge")
    def test_broken_staged_dll_is_terminal(self):
        bad = self.root / "bad.dll"
        bad.write_bytes(b"fixture")
        with patch.object(nativemodel, "_DLL", bad):
            with self.assertRaises(PermissionError):
                self.chat()
        self.legacy.assert_not_called()


@unittest.skipUnless(os.name == "nt" and BUILT_DLL.is_file(), "build release capy-model to run Win32 DLL fixtures")
class RealBridge(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="capy-native-model-")))
        self.engine = self.root / "bin" / "llama-server.exe"
        self.engine.parent.mkdir()
        shutil.copyfile(sys._base_executable, self.engine)
        self.enterContext(patch.object(nativemodel, "_DLL", BUILT_DLL))
        self.legacy = self.enterContext(patch.object(trustedlocal, "post", side_effect=AssertionError("unexpected retry")))
        self.ensure = Mock(return_value=None)
        self.messages = [{"role":"user","content":"Generated example"}]

    def start(self, mode, trusted=True):
        executable = str(self.engine) if trusted else sys._base_executable
        env = dict(os.environ, PYTHONHOME=sys.base_prefix, PYTHONPATH="", PYTHONNOUSERSITE="1",
                   PATH=os.pathsep.join([sys.base_prefix, str(Path(sys.base_prefix)/"DLLs"),
                                         str(Path(os.environ["SystemRoot"])/"System32")]))
        proc = subprocess.Popen([executable, "-B", "-s", "-S", "-u", "-c", ENGINE, mode, str(self.root)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=self.root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
        def close():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        self.addCleanup(close)
        line = proc.stdout.readline()
        if not line:
            self.fail("Synthetic engine startup failed: " + proc.stderr.read(2000).decode(errors="replace"))
        self.cfg = {"llm_url":f"http://127.0.0.1:{int(line)}/v1","llm_model":MODEL}
        self.owner = proc

    def chat(self, current=lambda:True, tokens=600):
        return trustedlocal.chat(self.cfg, self.root, self.ensure, lambda:self.owner, current, self.messages, tokens)

    def finished(self):
        self.assertEqual(self.owner.stdout.readline().strip(), b"finished fixture connection")
        return (self.root/"observed").read_text()

    def test_normal_chat_exact_text_image_options_and_thread(self):
        buf = io.BytesIO()
        Image.new("RGB",(3,4),"navy").save(buf,format="JPEG")
        image = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        self.messages = [{"role":"system","content":"Synthetic system."},
                         {"role":"assistant","content":[{"type":"text","text":"Retain array form."}]},
                         {"role":"user","content":[{"type":"text","text":"Fixture \u2603?"},
                                                   {"type":"image_url","image_url":{"url":image}}]}]
        self.start("ok")
        calls = []
        caller = threading.get_ident()
        def grant():
            calls.append(threading.get_ident())
            return True
        self.assertEqual(self.chat(grant), "  Fixture answer \u2603.\n")
        self.assertGreater(len(calls), 5)
        self.assertEqual(set(calls), {caller})
        self.assertEqual(self.finished(), "replied")
        self.assertEqual(json.loads((self.root/"request.json").read_bytes()), {
            "model":MODEL, "messages":self.messages, "stream":False, "max_tokens":600, "temperature":0.2})
        self.legacy.assert_not_called()
        self.ensure.assert_called_once()

    def test_wrong_owned_executable_receives_zero_bytes(self):
        self.start("ok", trusted=False)
        with self.assertRaises(PermissionError):
            self.chat()
        self.assertEqual(self.finished(), "no bytes")
        self.legacy.assert_not_called()

    def test_original_policy_exception_closes_idle_connection_without_retry(self):
        self.start("idle")
        class Revoked(Exception):
            pass
        def grant():
            if (self.root/"request.json").exists():
                raise Revoked("synthetic grant changed")
            return True
        with self.assertRaises(Revoked):
            self.chat(grant)
        self.assertEqual(self.finished(), "closed")
        self.legacy.assert_not_called()

    def test_bad_completion_is_terminal(self):
        self.start("wrong-model")
        with self.assertRaises(ValueError):
            self.chat()
        self.assertEqual(self.finished(), "replied")
        self.legacy.assert_not_called()

    def test_legacy_response_size_limit_is_terminal(self):
        self.start("oversize")
        with self.assertRaises(ValueError):
            self.chat()
        self.assertEqual(self.finished(), "replied")
        self.legacy.assert_not_called()

    def test_native_preflight_unsupported_can_use_existing_transport_once(self):
        self.start("ok")
        self.messages = [{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,QQ=="}}]}]
        self.legacy.side_effect = None
        self.legacy.return_value = {"choices":[{"message":{"content":"legacy format"}}]}
        self.assertEqual(self.chat(), "legacy format")
        self.legacy.assert_called_once()
        self.assertFalse((self.root/"request.json").exists())
