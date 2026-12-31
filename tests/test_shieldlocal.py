"""Synthetic inference wire and parent entry-point tests. No model or listener is started."""
from contextlib import closing
import http.client
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
HTTP = http.client.HTTPConnection


def setUpModule():
    global local, mr, backend, root
    temp = tempfile.TemporaryDirectory(prefix="capy-model-test-")
    unittest.addModuleCleanup(temp.cleanup)
    root = Path(temp.name)
    env = patch.dict(os.environ, LOCALAPPDATA=temp.name, USERPROFILE=temp.name, MYRECALL_ROOT=temp.name)
    env.start()
    unittest.addModuleCleanup(env.stop)
    # Only restore app modules. Unloading native dependencies such as NumPy
    # would break subsequent tests in the same interpreter.
    old_modules = sys.modules.copy()
    def restore():
        for name, module in list(sys.modules.items()):
            if Path(getattr(module, "__file__", "") or "").parent == APP:
                if name in old_modules:
                    sys.modules[name] = old_modules[name]
                else:
                    sys.modules.pop(name, None)
    unittest.addModuleCleanup(restore)
    for name in ("myrecall", "shieldpolicy", "shieldlocal", "llmbackend", "meetings"):
        sys.modules.pop(name, None)
    import shieldlocal as local
    import myrecall as mr
    import llmbackend as backend


class Wire:
    def __init__(self, raw, port):
        self.raw = raw
        self.port = port
        self.verified = False
        self.sent = bytearray()
        self.closed = False

    def getpeername(self):
        return "127.0.0.1", self.port

    def sendall(self, data):
        if not self.verified:
            raise AssertionError("HTTP was written before verification")
        self.sent.extend(data)

    def makefile(self, *args):
        return io.BytesIO(self.raw)

    def close(self):
        self.closed = True

    def body(self):
        return json.loads(self.sent.split(b"\r\n\r\n", 1)[1])


class Inference(unittest.TestCase):
    def setUp(self):
        self.exe = root / "bin" / "llama-server.exe"
        self.exe.parent.mkdir(exist_ok=True)
        self.exe.touch()
        self.genie = root / "GenieX CLI" / "geniex.exe"
        self.genie.parent.mkdir(exist_ok=True)
        self.genie.touch()
        self.peer = self.exe
        self.raw = b""
        self.connections = []
        self.wires = []
        self.cfg = dict(mr.DEFAULT_CONFIG, llm_model="local/fixture:q4")
        self.enterContext(patch.object(local.shieldpolicy, "enabled", return_value=True))
        self.enterContext(patch.multiple(local, ROOT=root, CPU=self.exe, GENIE=self.genie,
            ENGINES={local.CHAT: (self.exe, self.genie), local.DEEP: (self.exe,), local.EMBED: (self.exe,)}))
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("real socket")))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("real process")))
        self.enterContext(patch.object(mr.urllib.request, "urlopen", side_effect=AssertionError("raw opener")))
        self.enterContext(patch.object(mr, "_port_open", return_value=True))
        self.enterContext(patch.object(mr, "_llm_proc", None))
        self.enterContext(patch.object(mr, "_llm_engine", [None]))
        self.enterContext(patch.object(mr, "_deep", dict(mr._deep, proc=None)))
        self.enterContext(patch.object(backend, "runtime_profile", return_value={"backend": "fixture"}))
        test = self

        class FixtureConnection(HTTP):
            def connect(self):
                test.connections.append(self)
                self.sock = Wire(test.raw, self.port)
                test.wires.append(self.sock)
        self.enterContext(patch.object(http.client, "HTTPConnection", FixtureConnection))
        def identity(sock):
            self.assertIs(sock, self.connections[-1].sock)
            self.assertFalse(sock.sent)
            self.assertFalse(self.connections[-1].auto_open)
            sock.verified = True
            return 123, self.peer
        self.identity = self.enterContext(patch.object(local.trustedlocal, "_server_identity", side_effect=identity))
        self.reply({"choices": [{"message": {"content": "fixture reply"}}]})

    def reply(self, body, status=200):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.raw = (f"HTTP/1.1 {status} Fixture\r\nContent-Length: {len(raw)}\r\n"
                    "Location: https://redirect.invalid/\r\nConnection: close\r\n\r\n").encode() + raw

    def req(self, url="http://127.0.0.1:18181/v1/chat/completions", **fields):
        body = {"model": self.cfg["llm_model"], "messages": [{"role": "user", "content": "fixture"}], **fields}
        return Request(url, json.dumps(body).encode(), {"Authorization": "fixture-secret", "Host": "redirect.invalid"})

    def test_attached_engine_same_socket_ignores_proxy_and_caller_headers(self):
        self.peer = self.genie
        with patch.dict(os.environ, HTTP_PROXY="http://proxy.invalid", NO_PROXY=""):
            with local.open_model(self.req("http://localhost:18181/v1/chat/completions"), timeout=9) as r:
                self.assertEqual(json.load(r)["choices"][0]["message"]["content"], "fixture reply")
        self.assertEqual(len(self.wires), 1)
        self.assertEqual(self.connections[0].host, "127.0.0.1")
        self.assertIn(b"Host: 127.0.0.1:18181", self.wires[0].sent)
        self.assertNotIn(b"fixture-secret", self.wires[0].sent)
        self.assertNotIn(b"redirect.invalid", self.wires[0].sent)
        self.assertTrue(self.wires[0].closed)

    def test_unverified_or_wrong_engine_gets_zero_bytes(self):
        for peer in (root/"other"/self.exe.name, root/"proxy.exe", self.genie):
            self.peer = peer
            req = self.req() if peer != self.genie else self.req("http://localhost:18190/v1/embeddings", input=["fixture"])
            with self.subTest(peer=peer), self.assertRaises(PermissionError), local.open_model(req, timeout=2):
                pass
            self.assertEqual(self.wires[-1].sent, b"")
            self.assertTrue(self.wires[-1].closed)
        self.identity.side_effect = PermissionError("unobservable owner")
        with self.assertRaises(PermissionError), local.open_model(self.req(), timeout=1):
            pass
        self.assertFalse(self.wires[-1].sent)

    def test_disconnected_verified_socket_never_reconnects(self):
        def disconnected(sock):
            self.connections[-1].close()
            return 123, self.exe
        self.identity.side_effect = disconnected
        with self.assertRaises(http.client.NotConnected), local.open_model(self.req(), timeout=1):
            pass
        self.assertEqual(len(self.wires), 1)
        self.assertFalse(self.wires[0].sent)

    def test_endpoint_and_model_rejected_before_connection(self):
        for url in ("https://127.0.0.1:18181/v1/chat/completions", "http://relay.invalid:18181/v1/chat/completions",
                    "http://127.0.0.1:18182/v1/chat/completions", "http://user@localhost:18181/v1/chat/completions",
                    "http://localhost:18181/relay", "http://localhost:18190/v1/chat/completions",
                    "http://localhost:18181/v1/chat/completions?url=http://relay.invalid"):
            with self.subTest(url=url), self.assertRaises(PermissionError), local.open_model(self.req(url), timeout=1):
                pass
        for name in ("cloud/model", "local/../model", "https://relay.invalid", "local/model/../../file"):
            with self.subTest(model=name), self.assertRaises(PermissionError), local.open_model(self.req(model=name), timeout=1):
                pass
        self.assertFalse(self.connections)

    def test_redirects_close_without_replaying(self):
        for status in (301, 302, 303, 307, 308):
            self.reply(b"", status)
            with self.subTest(status=status), self.assertRaises(ValueError), local.open_model(self.req(), timeout=1):
                pass
            self.assertTrue(self.wires[-1].closed)
        self.assertEqual(len(self.wires), 5)

    def test_waits_for_a_model_that_is_still_loading(self):
        loading = (b"HTTP/1.1 503 Loading\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        self.reply({"choices": [{"message": {"content": "loaded"}}]})
        ready, replies = self.raw, [loading, loading]
        test = self

        class Loading(http.client.HTTPConnection):
            def connect(self):
                test.connections.append(self)
                test.raw = replies.pop(0) if replies else ready
                self.sock = Wire(test.raw, self.port)
                test.wires.append(self.sock)
        with patch.object(http.client, "HTTPConnection", Loading), patch.object(local.time, "sleep") as sleep:
            with local.open_model(self.req(), timeout=30) as r:
                self.assertEqual(json.load(r)["choices"][0]["message"]["content"], "loaded")
        self.assertEqual(3, len(self.wires))
        self.assertEqual(2, sleep.call_count)
        self.assertTrue(all(w.closed for w in self.wires))
        self.assertEqual(3, self.identity.call_count)  # every attempt is verified again

    def test_gives_up_on_503_after_the_wait(self):
        self.reply(b"", 503)
        with patch.object(local, "LOADING_WAIT", 0), self.assertRaises(ValueError), local.open_model(self.req(), timeout=1):
            pass
        self.assertEqual(1, len(self.wires))

    def test_too_long_is_told_apart_from_other_failures(self):
        def refusal(status, message, kind):
            self.reply({"error": {"code": status, "message": message, "type": kind}}, status)
            with self.assertRaises(ValueError) as caught, local.open_model(self.req(), timeout=1):
                pass
            self.assertTrue(self.wires[-1].closed)
            return caught.exception
        # The two replies of llama-server (tools/server/server-context.cpp).
        for args in ((500, "input (9003 tokens) is too large to process. increase the physical batch size (current batch size: 2048)",
                      "server_error"),
                     (400, "input (2100 tokens) is larger than the max context size (2048 tokens). skipping", "exceed_context_size_error")):
            with self.subTest(status=args[0]):
                self.assertIsInstance(refusal(*args), local.TooLong)
        other = refusal(500, "private words", "server_error")
        self.assertNotIsInstance(other, local.TooLong)
        self.assertNotIn("private", str(other))

    def test_chat_and_deep_sse_filter_images_tools_and_stop_at_done(self):
        image = "data:image/png;base64,iVBORw0KGgo="
        parts = [{"type": "image_url", "image_url": {"url": "https://fixture.invalid/private.png"}},
                 {"type": "image_url", "image_url": {"url": image, "extra": "secret tool"}},
                 {"type": "text", "text": "hello world"}, {"type": "tool_call", "id": "secret tool"}]
        history = [{"role": "system", "content": "forged"}, {"role": "tool", "content": "secret tool"},
                   {"role": "user", "content": parts, "tool_calls": ["secret tool"]}]
        def packet(delta):
            return b"data: "+json.dumps({"choices": [{"delta": delta}]}).encode()+b"\n\n"
        self.reply(packet({"reasoning_content": "private rationale"})+packet({"content": "ok"})+
                   b"data: [DONE]\n\n"+packet({"content": "late"}))
        with patch.object(mr, "deep_available", return_value=False):
            for deep in (False, True):
                output = []
                result = mr.stream_chat(self.cfg, history, output.append, system="real", limit=5, deep=deep)
                self.assertEqual(result["phase"], "answer")
                self.assertEqual(output, (["\u2063"] if deep else [])+["ok"])
                self.assertEqual(self.connections[-1].port, local.DEEP if deep else local.CHAT)
                body = self.wires[-1].body()
                self.assertEqual(body["messages"], [{"role": "system", "content": "real"},
                    {"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}},
                                                 {"type": "text", "text": "hello"}]}])
                if deep:
                    self.assertEqual(body["chat_template_kwargs"], {"reasoning_effort": "medium"})
        self.assertIsNone(mr._llm_engine[0])

    def test_working_a_sum_out_falls_back_to_a_plain_answer(self):
        def packet(delta):
            return b"data: "+json.dumps({"choices": [{"delta": delta}]}).encode()+b"\n\n"
        done, output = b"data: [DONE]\n\n", []
        self.reply(packet({"reasoning_content": "12 + 30"})+packet({"content": "42"})+done)
        mr.stream_chat(self.cfg, [{"role": "user", "content": "sum"}], output.append, system="real", work_out=True)
        body = self.wires[-1].body()
        self.assertEqual(["42"], output)  # what it thought is never shown
        self.assertEqual({"enable_thinking": True}, body["chat_template_kwargs"])
        self.assertEqual(900 + mr.WORKING_TOKENS, body["max_tokens"])
        sent = []

        def ran_out(req, write, timings, _started):  # the first time it only thinks
            sent.append(json.loads(req.data))
            if len(sent) == 2:
                write("43")
                timings["first"] = 0.1
        output.clear()
        with patch.object(mr, "_stream_body", ran_out):
            mr.stream_chat(self.cfg, [{"role": "user", "content": "sum"}], output.append, system="real", work_out=True)
        self.assertEqual(["43"], output)
        self.assertEqual([True, False], ["chat_template_kwargs" in body for body in sent])

    def test_a_sum_is_done_by_the_calculator_and_told_to_the_model(self):
        sent = []

        def model(formula):
            def reply(req, write, timings, _started):
                sent.append(json.loads(req.data))
                write(formula if len(sent) == 1 else "answer")
                timings["first"] = 0.1
            return reply
        for formula, told in (("time('13:05') - time('9:47')", "3 hours 18 minutes"), ("I can't", None)):
            sent.clear()
            output = []
            with patch.object(mr, "_stream_body", model(formula)):
                mr.stream_chat(self.cfg, [{"role": "user", "content": "how long"}], output.append, system="real",
                               rules="Be kind.", calculate=True)
            self.assertEqual(["answer"], output)  # the calculation itself is never shown
            self.assertEqual("real", sent[1]["messages"][0]["content"])
            last = sent[1]["messages"][-1]["content"]
            self.assertIn("Be kind.", str(last))
            self.assertEqual(bool(told), "calculator worked it out" in str(last))
            if told:
                self.assertIn(told, str(last))

    def test_helper_payload_rebuilt_without_tool_or_remote_media(self):
        req = self.req(tools=[{"type": "function"}], proxy="http://fixture.invalid", messages=[
            {"role": "tool", "content": "private-tool"}, {"role": "assistant", "tool_calls": [], "content": [
                {"type": "image_url", "image_url": {"url": "file:///private"}},
                {"type": "image_url", "image_url": {"url": "data:image/svg+xml;base64,PHN2Zz4="}},
                {"type": "input_audio", "url": "https://fixture.invalid"}, {"type": "text", "text": "ok"}]}])
        with local.open_model(req, timeout=1):
            pass
        self.assertEqual(self.wires[-1].body(), {"model": self.cfg["llm_model"], "messages": [
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]})

    def test_attached_embeddings_and_private_ocr_prompt(self):
        embed = mr.Embedder(self.cfg)
        embed.start()
        self.reply({"data": [{"index": 1, "embedding": [0, 5]}, {"index": 0, "embedding": [3, 0]}]})
        self.assertEqual(embed.embed(["fixture one", "fixture two"]).tolist(), [[1, 0], [0, 1]])
        self.assertEqual(self.connections[-1].port, local.EMBED)
        self.reply({"choices": [{"message": {"content": "fixture reply"}}]})
        with closing(sqlite3.connect(":memory:")) as db, patch.object(mr, "search", return_value=[{"id": 1}]):
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE frames(id, ts, app, title, text)")
            db.execute("INSERT INTO frames VALUES (1, 0, 'fixture', 'page', 'synthetic OCR')")
            self.assertEqual(mr.ask(db, self.cfg, embed, "fixture?")["answer"], "fixture reply")
            self.assertIn(b"synthetic OCR", self.wires[-1].sent)

    def test_grounded_decision_and_probe_use_guarded_transport(self):
        ep = mr.decision_endpoint(self.cfg, 0, False)
        self.assertIsNone(ep["instance"])
        self.reply({"choices": [{"message": {"content": '{"choice":1}'}}]})
        backend._schema_cache.clear()
        work = []
        chosen = mr.local_decider(self.cfg, False)("fixture", ["one", "two"], work)
        self.assertEqual(chosen, "two")
        self.assertEqual([w["phase"] for w in work], ["schema_probe", "decision"])
        self.assertEqual(self.identity.call_count, 2)
        self.assertIn("response_format", self.wires[0].body())
        self.peer = root/"another"/self.exe.name
        with self.assertRaises(PermissionError):
            backend._completion(ep, "private fixture", None, [], "decision", {})
        self.assertFalse(self.wires[-1].sent)

    def test_cold_launch_rejects_paths_before_selector_or_spawn(self):
        with patch.object(mr, "_port_open", return_value=False), patch.object(backend, "choose") as select:
            # A UNC path names a network share only on Windows; elsewhere it is an odd relative file name.
            unc = ({"llm_gguf": r"\\fixture.invalid\share\file.gguf"},) if os.name == "nt" else ()
            for changes in ({"geniex_exe": str(root/"other.exe")}, {"llama_gpu_dirs": ["../other"]}, *unc,
                            {"llm_model": "cloud/model"}, {"llm_url": "http://127.0.0.1:12345/v1"}):
                with self.subTest(changes=changes):
                    self.assertTrue(mr.ensure_llm(dict(self.cfg, **changes)))
            select.assert_not_called()
            with self.assertRaises(PermissionError):
                mr.Embedder(dict(self.cfg, embed_port=8080)).start()
            if unc:
                with self.assertRaises(PermissionError):
                    mr.Embedder(dict(self.cfg, embed_model=r"\\fixture.invalid\share\file.gguf")).start()
        with patch.object(mr, "_port_open", return_value=False), patch.object(backend, "choose", return_value="llamacpp"), \
                patch.object(mr, "npu_power_mode", return_value="burst"), \
                patch.object(backend, "command", return_value=([str(root/"relay.exe")], {})):
            self.assertTrue(mr.ensure_llm(self.cfg))
            mr.subprocess.Popen.assert_not_called()



def tearDownModule():
    # pytest never runs unittest's module cleanups on its own; without this, the patches above leak into later files.
    unittest.case.doModuleCleanups()


class LongMessages(unittest.TestCase):
    def text(self, chat):
        return chat[-1]["content"]

    def test_the_latest_message_is_read_whole_while_it_fits(self):
        text = "start " + "word " * 2700 + "end"
        chat = local.recent_chat([{"role": "user", "content": text}], 8192, 900)
        self.assertEqual(text, self.text(chat))
        self.assertFalse(local.was_cut(chat))

    def test_a_longer_one_keeps_its_start_and_end_and_says_so(self):
        for words, rate in (("word ", 3), ("\u4f60\u597d ", 2), ("x=[1];", 2)):
            text = "START " + words * 9000 + " What is this about?"
            chat = local.recent_chat([{"role": "user", "content": "earlier"}, {"role": "user", "content": text}], 8192, 900)
            self.assertTrue(local.was_cut(chat))
            self.assertTrue(self.text(chat).startswith("START"))
            self.assertTrue(self.text(chat).endswith("What is this about?"))
            self.assertLessEqual(len(self.text(chat).encode()), (8192 - 900 - 2400) * rate)

    def test_text_with_an_image_and_older_messages(self):
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        chat = local.recent_chat([{"role": "user", "content": [{"type": "text", "text": "a" * 30000}, image]}], 8192, 900)
        self.assertEqual("image_url", self.text(chat)[1]["type"])
        self.assertTrue(local.was_cut(chat))
        old = local.recent_chat([{"role": "user", "content": "b" * 6000}, {"role": "assistant", "content": "ok"},
                                 {"role": "user", "content": "And now?"}], 8192, 900)
        self.assertEqual(4000, len(old[0]["content"]))
        self.assertEqual([], local.recent_chat([], 8192, 900))


class HistoryAnswerStream(unittest.TestCase):
    def test_markers_are_removed_even_when_they_arrive_in_pieces(self):
        import chatroutes
        for pieces in (["You saw it ", "[#1", "23]", " on Monday", ". [#4]"], ["You saw it [#123] on Monday. [#4]"],
                       list("You saw it [#123] on Monday. [#4]"), list("You saw it [\\#123] on Monday. [\\#4]"),
                       ["You saw it [\\", "#123] on Monday. [\\#4", "]"]):
            out = []
            clean = chatroutes.WithoutMarkers(out.append)
            for piece in pieces:
                clean(piece)
            clean.end()
            self.assertEqual("You saw it on Monday.", "".join(out))
        out = []
        clean = chatroutes.WithoutMarkers(out.append)
        clean("Use list[0] and [x")
        clean.end()
        self.assertEqual("Use list[0] and [x", "".join(out))

    def ask(self, write, live=lambda: b"key"):
        row = {"id": 7, "ts": 1.0, "app": "Mail", "title": "Trip", "text": "Flight at 9"}
        reply = b"".join(b"data: " + json.dumps({"choices": [{"delta": {"content": w}}]}).encode() + b"\n\n"
                         for w in ("Your flight", " is at 9 [#7]"))
        with patch.object(mr, "search", return_value=[row]), patch.object(mr, "ensure_llm", return_value=None), \
                patch.object(mr.historydb, "by_ids", return_value={7: row}), \
                patch.object(mr.shieldlocal, "open_model", return_value=io.BytesIO(reply)), \
                mr.historydb.grant(live, expected=b"key"):
            return mr.ask(None, dict(mr.DEFAULT_CONFIG), None, "When is my flight?", write)

    def test_words_are_passed_on_as_they_come(self):
        out = []
        self.assertEqual("Your flight is at 9 [#7]", self.ask(out.append)["answer"])
        self.assertEqual(["Your flight", " is at 9 [#7]"], out)

    def test_locking_stops_the_answer(self):
        out, key = [], [b"key"]

        def write(text):
            out.append(text)
            key[0] = None
        with self.assertRaises(mr.historydb.Locked):
            self.ask(write, lambda: key[0])
        self.assertEqual(["Your flight"], out)


if __name__ == "__main__":
    unittest.main()
