"""Synthetic device streams and grants only. No real audio or Hello invocation."""
from array import array
from contextlib import contextmanager
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import devicechecks as dc


def eventually(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("Synthetic worker did not reach the expected state")


class MicrophoneTests(unittest.TestCase):
    def sample(self, amplitude, result, *, frames=16000 * 5, bad=False):
        now = [0.]
        messages = []
        closed = []
        @contextmanager
        def stream(callback):
            # More than five seconds in one burst also exercises the sample limit.
            callback(array("h", [amplitude] * frames), frames, None, bad)
            try:
                yield
            finally:
                closed.append(True)

        def transcribe(pcm):
            self.assertTrue(closed, "input device still held during transcription")
            self.assertLessEqual(len(pcm), 160000)
            if isinstance(result, Exception):
                raise result
            return result
        asr = Mock(side_effect=transcribe)
        response = dc._capture_mic(messages.append, stream, asr, clock=lambda: now[0],
                                   wait=lambda step: now.__setitem__(0, now[0] + step))
        self.assertEqual(now[0], 5)
        self.assertTrue(closed)
        return response, messages, asr

    def test_bounded_local_phrase_and_meter_discard_words(self):
        response, events, asr = self.sample(1200, "The SKY is blue.", frames=100000)
        self.assertEqual(response, "complete 4 1")
        self.assertEqual(events, ["recording moderate"] * 20 + ["recognizing"])
        self.assertEqual(len(asr.call_args.args[0]), 160000)
        self.assertEqual(self.sample(4500, "private synthetic words")[0], "complete 3 0")

    def test_quiet_missing_input_no_words_and_asr_failure_are_distinct(self):
        for value, result, options, expected, calls in [
            (16, "", {}, "quiet", 0), (1200, "", {"frames": 0}, "input_error", 0),
            (1200, "", {"frames": 1600}, "input_error", 0), (1200, "", {"bad": True}, "input_error", 0),
            (1200, "", {}, "no_words", 1), (1200, RuntimeError("fixture detail"), {}, "asr_error", 1)
        ]:
            with self.subTest(expected=expected):
                state, _, asr = self.sample(value, result, **options)
                self.assertEqual(state, expected)
                self.assertEqual(asr.call_count, calls)

    def test_default_wasapi_shared_input_arguments(self):
        sd = Mock()
        sd.query_hostapis.return_value = [{"name": "Windows WASAPI", "default_input_device": 7}]
        with patch.dict(sys.modules, sounddevice=sd), patch("voiceinput.native_microphone", return_value=None):
            self.assertIs(dc._mic_stream("callback"), sd.RawInputStream.return_value)
        sd.WasapiSettings.assert_called_once_with(exclusive=False, auto_convert=True)
        sd.RawInputStream.assert_called_once_with(device=7, samplerate=16000, channels=1, dtype="int16",
                                                  blocksize=1600, callback="callback",
                                                  extra_settings=sd.WasapiSettings.return_value)

    def test_native_settings_check_uses_selected_input_once_and_reports_later_gaps(self):
        sd, stream, callback = Mock(), Mock(), Mock()
        options = {"device": 7}
        with patch.dict(sys.modules, sounddevice=sd), patch("voiceinput.default_input_options", return_value=options), \
             patch("voiceinput.native_microphone", return_value=stream) as native:
            with dc._mic_stream(callback):
                owner, selection, receive = native.call_args.args
                self.assertIs(owner, sd)
                self.assertIs(selection, options)
                receive(b"\x01\x00", True)
                receive(b"\x02\x00", True)
            self.assertEqual([c.args[3] for c in callback.call_args_list], [False, True])
            self.assertEqual([c[0] for c in stream.method_calls], ["start", "stop", "close"])
            sd.RawInputStream.assert_not_called()

    def test_native_settings_check_releases_failed_start(self):
        stream = Mock()
        stream.start.side_effect = OSError("synthetic input failure")
        with self.assertRaises(OSError), dc._native_session(stream):
            self.fail("recording started")
        stream.close.assert_called_once()
        stream.stop.assert_not_called()

    def test_hello_uses_new_verification_and_only_static_results(self):
        import shieldspeech
        import shieldpolicy
        with patch.object(dc.sys, "platform", "win32"), \
             patch.object(dc.subprocess, "CREATE_NO_WINDOW", getattr(dc.subprocess, "CREATE_NO_WINDOW", 0), create=True), \
             patch.object(shieldspeech, "_system_directory", return_value=Path("fixture")), \
             patch.object(shieldpolicy, "require_local_path"), patch.object(dc.subprocess, "run") as run:
            for native, expected in [(b"Verified", "passed"), (b"Canceled", "cancelled"),
                                     (b"DeviceBusy", "busy"), (b"NotConfiguredForUser", "unavailable"),
                                     (b"arbitrary private detail", "failed")]:
                run.return_value = subprocess.CompletedProcess([], 0, stdout=native)
                phases = []
                self.assertEqual(dc._hello(phases.append), expected)
                self.assertEqual(phases, ["verifying"])
                command = run.call_args.args[0]
                self.assertEqual(command[-3:], [str(Path(dc.__file__).with_name("hello.ps1")), "verify",
                                                 "Verify your identity for the Capy Space device check"])
            self.assertEqual(run.call_count, 5)

    def test_mac_hello_uses_device_verification_for_the_check(self):
        import capyplatform
        platform = Mock()
        platform.unlock.verify.return_value = "Verified"
        phases = []
        with patch.object(dc.sys, "platform", "darwin"), patch.object(capyplatform, "current", return_value=platform):
            self.assertEqual(dc._hello(phases.append), "passed")
        self.assertEqual(phases, ["verifying"])
        platform.unlock.verify.assert_called_once()
        platform.unlock.session_unlock.assert_not_called()


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.token = b"fixture-one"
        self.stop = threading.Event()
        self.entered = threading.Event()
        self.finish = threading.Event()
        self.reaping = threading.Event()
        self.reaped = threading.Event()
        self.reaped.set()
        self.in_use = False
        self.now = 10.
        self.reply = "complete 4 1"
        self.calls = []

        def worker(kind, phase, alive):
            self.calls.append(kind)
            phase("recording moderate" if kind == "microphone" else "verifying")
            self.entered.set()
            while alive() and not self.finish.wait(.005):
                pass
            self.reaping.set()
            self.reaped.wait(3)
            return self.reply

        self.checks = dc.DeviceChecks(grant_id=lambda: self.token, stop=self.stop, runner=worker,
                                      mic_busy=lambda: self.in_use, clock=lambda: self.now)
        self.id = str(uuid.uuid4())
        self.addCleanup(self.cleanup_check)

    def cleanup_check(self):
        self.stop.set()
        self.finish.set()
        self.reaped.set()
        eventually(lambda: self.checks._working is None)
        self.checks.status()

    def act(self, action, kind=None, ident=None):
        payload = {"id": ident or self.id}
        if kind is not None:
            payload["kind"] = kind
        return self.checks.action(action, payload)

    def start(self):
        self.assertEqual(self.act("start", "microphone")[1], 200)
        self.assertTrue(self.entered.wait(2))

    def test_owner_meter_only_bounded_status_and_expiry(self):
        self.assertEqual(self.checks.status(), {"state": "idle"})
        self.assertFalse(self.calls)
        self.start()
        self.now += 1.5
        status = {"kind": "microphone", "state": "recording", "elapsed_ms": 1500}
        self.assertEqual(self.checks.status(), status)
        self.assertEqual(self.act("poll"), ({**status, "level": "moderate", "remaining_ms": 3500}, 200))
        self.assertEqual(self.act("poll", ident=str(uuid.uuid4()))[1], 404)
        self.finish.set()
        eventually(lambda: self.checks.status()["state"] == "complete")
        self.assertEqual(self.checks.status(), {**status, "state": "complete", "word_count": 4, "matched": True})
        self.now += dc.RESULT_TTL
        self.assertEqual(self.checks.status(), {"state": "idle"})
        self.assertEqual(self.act("poll")[1], 404)

    def test_overlap_existing_recording_and_late_results(self):
        self.in_use = True
        self.assertEqual(self.act("start", "microphone", str(uuid.uuid4()))[1], 409)
        self.assertFalse(self.calls)
        self.in_use = False
        self.start()
        self.assertEqual(self.act("start", "hello", str(uuid.uuid4()))[1], 409)
        self.act("cancel", ident=str(uuid.uuid4()))
        self.assertEqual(self.act("poll")[0]["state"], "recording")
        self.reaped.clear()
        self.act("cancel")
        self.assertTrue(self.reaping.wait(2))
        self.assertEqual(self.act("start", "hello", str(uuid.uuid4()))[1], 409)
        self.reaped.set()
        eventually(lambda: self.checks._working is None)
        self.assertEqual(self.checks.status(), {"state": "idle"})
        self.assertEqual(self.act("start", "microphone")[1], 409)
        self.reply = "passed"
        self.finish.set()
        self.assertEqual(self.act("start", "hello", str(uuid.uuid4()))[1], 200)
        eventually(lambda: self.checks.status()["state"] == "passed")

    def test_new_recording_or_timeout_stops_only_fixture_worker(self):
        self.start()
        self.in_use = True
        eventually(lambda: self.checks._working is None)
        self.assertTrue(self.in_use)
        self.assertEqual(self.checks.status()["state"], "busy")
        self.in_use = False
        self.entered.clear()
        self.act("start", "hello", str(uuid.uuid4()))
        self.assertTrue(self.entered.wait(2))
        self.now += dc.LIMITS["hello"]
        eventually(lambda: self.checks._working is None)
        self.assertEqual(self.checks.status()["state"], "timed_out")

    def test_grant_change_lock_shutdown_and_cancel_before_start(self):
        self.act("cancel")
        self.assertEqual(self.act("start", "microphone")[1], 409)
        self.id = str(uuid.uuid4())
        self.start()
        self.token = b"fixture-two"
        eventually(lambda: self.checks._working is None)
        self.assertEqual(self.act("poll")[1], 404)
        self.token = None
        self.assertEqual(self.act("start", "hello", str(uuid.uuid4()))[1], 423)
        self.token = b"fixture-three"
        self.entered.clear()
        self.act("start", "hello", str(uuid.uuid4()))
        self.assertTrue(self.entered.wait(2))
        self.stop.set()
        eventually(lambda: self.checks._working is None)
        self.assertEqual(self.checks.status(), {"state": "idle"})

    def test_no_raw_worker_diagnostics_or_input_fields(self):
        self.reply = "synthetic private transcript"
        self.start()
        self.finish.set()
        eventually(lambda: self.checks._working is None)
        self.assertEqual(self.checks.status(), {"kind": "microphone", "state": "input_error", "elapsed_ms": 0})
        for body in ([], {"id": self.id, "kind": []}, {"id": "wrong", "kind": "hello"},
                     {"id": self.id, "kind": "hello", "transcript": "private"}):
            self.assertEqual(self.checks.action("start", body)[1], 400)

    def test_route_rejects_oversize_duplicate_and_raw_payloads(self):
        def post(raw, declared=None, content_type="application/json"):
            h = Mock()
            h.headers = Message()
            h.headers["Content-Type"] = content_type
            h.headers["Content-Length"] = str(len(raw) if declared is None else declared)
            h.rfile = BytesIO(raw)
            dc.handle_post(h, "poll", self.checks)
            if h._deny_post.called:
                return h._deny_post.call_args.args[0]
            return h._json.call_args.args[1]
        for raw, size, code in [(b"{}", 4000, 413), (b"{}", 8, 400), (b'{"id":0,"id":1}', None, 400),
                                (b'{"audio":"fixture"}', None, 400)]:
            self.assertEqual(post(raw, size), code)
        self.assertEqual(post(b"{}", content_type="audio/wav"), 415)
        self.assertEqual(post(json.dumps({"id": self.id}).encode()), 404)

    def test_supervisor_reaps_only_its_own_synthetic_child(self):
        real_popen = subprocess.Popen
        child = []
        script = ("import sys,time; assert sys.stdin.buffer.read(1)==b'G'; "
                  "print('recording low',flush=True); time.sleep(60)")
        def spawn(command, **kwargs):
            self.assertEqual(command[-2:], ["--worker", "microphone"])
            proc = real_popen([sys.executable, "-I", "-c", script], **kwargs)
            kill = proc.kill
            def kill_launcher():
                self.assertTrue(proc.stdin.closed, "worker must receive EOF even through a venv launcher")
                kill()
            proc.kill = kill_launcher
            child.append(proc)
            return proc
        phases = []
        with patch.object(dc.subprocess, "Popen", spawn):
            dc._native("microphone", phases.append, lambda: not phases)
        self.assertEqual(phases, ["recording low"])
        self.assertIsNotNone(child[0].poll())
        self.assertTrue(child[0].stdout.closed)
        self.assertTrue(child[0].stdin.closed)

    def test_integrated_handler_in_memory_with_dummy_devices(self):
        import myrecall
        device_checks = self.enterContext(patch.object(dc, "DeviceChecks", return_value=self.checks))
        utility = {"unlocked": lambda: bool(self.token), "grant_id": lambda: self.token}
        self.enterContext(patch.object(myrecall, "utility_context", return_value=utility))
        database = self.enterContext(patch.object(myrecall, "db", side_effect=AssertionError("Unexpected History")))
        self.enterContext(patch.object(myrecall.LOCK, "locked", side_effect=lambda cfg: not self.token))
        handler = myrecall.make_handler({}, None, None, "fixture", self.stop)
        device_checks.assert_called_once_with(grant_id=utility["grant_id"], stop=self.stop)

        def request(action, body=None, auth=True, csrf=True, origin="http://localhost:18001"):
            raw = b"" if body is None else json.dumps(body).encode()
            method = "GET" if body is None else "POST"
            headers = [f"{method} /api/device-checks/{action} HTTP/1.0", "Host: localhost:18001",
                       "Content-Type: application/json", f"Content-Length: {len(raw)}", "Origin: " + origin]
            if auth:
                headers.append("Cookie: myrecall=fixture")
            if csrf:
                headers.append("X-MyRecall: 1")
            req = object.__new__(handler)
            req.rfile = BytesIO(("\r\n".join(headers) + "\r\n\r\n").encode() + raw)
            req.wfile = BytesIO()
            req.handle_one_request()
            head, value = req.wfile.getvalue().split(b"\r\n\r\n", 1)
            return int(head.split()[1]), json.loads(value) if value.startswith(b"{") else None

        mic = {"id": self.id, "kind": "microphone"}
        self.assertEqual(request("status", auth=False)[0], 403)
        self.assertEqual(request("start", mic, auth=False)[0], 403)
        self.assertEqual(request("start", mic, csrf=False)[0], 403)
        self.assertEqual(request("start", mic, origin="http://elsewhere.invalid")[0], 403)
        self.token = None
        self.assertEqual(request("start", mic)[0], 423)
        self.assertEqual(request("status")[0], 423)
        self.assertFalse(self.calls)
        self.token = b"synthetic"
        self.assertEqual(request("status"), (200, {"state": "idle"}))
        self.assertEqual(request("start", mic)[0], 200)
        self.assertTrue(self.entered.wait(2))
        self.assertEqual(request("poll", {"id": self.id})[1]["level"], "moderate")
        self.assertEqual(set(request("status")[1]), {"kind", "state", "elapsed_ms"})
        self.assertEqual(request("cancel", {"id": self.id}), (200, {"state": "cancelled"}))
        eventually(lambda: self.checks._working is None)
        self.assertEqual(request("poll", {"id": self.id})[0], 404)
        self.reply = "passed"
        self.finish.set()
        self.assertEqual(request("start", {"id": str(uuid.uuid4()), "kind": "hello"})[0], 200)
        eventually(lambda: request("status")[1]["state"] == "passed")
        database.assert_not_called()
