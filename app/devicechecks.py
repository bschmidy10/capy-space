"""Short, user-initiated Settings checks. Only coarse results leave the worker."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import uuid


SECONDS = 5
RATE = 16000
LIMITS = {"microphone": 95, "hello": 130}
RESULT_TTL = 60
ID_TTL = 180
LEVELS = ("quiet", "low", "moderate", "strong")
PHRASE = ["the", "sky", "is", "blue"]
MIC_RESULTS = {"complete", "quiet", "no_words", "asr_error", "input_error", "busy"}
HELLO_RESULTS = {"passed", "cancelled", "busy", "unavailable", "failed"}


def _app_recording():
    # Consult already-loaded owners. Never initialize, borrow or stop their streams.
    voice = getattr(sys.modules.get("voice"), "VOICE", None)
    meeting = getattr(sys.modules.get("meetings"), "REC", None)
    convo = getattr(sys.modules.get("convo"), "CONVO", None)
    return bool((voice and voice.stream is not None) or (meeting and meeting.recording.is_set())
                or (convo and convo.active.is_set()))


@contextmanager
def _native_session(stream):
    try:
        stream.start()
        yield
        stream.stop()
    finally:
        stream.close()


def _mic_stream(callback):
    import sounddevice as sd
    from voiceinput import default_input_options, native_microphone
    options = default_input_options(sd)
    received = False

    def receive(data, discontinuity):
        nonlocal received
        # WASAPI may mark the very first packet as the beginning of a new segment.
        # Only a later discontinuity indicates a break inside this sample.
        callback(data, len(data) // 2, None, received and discontinuity)
        received = True

    native = native_microphone(sd, options, receive)
    if native is not None:
        return _native_session(native)
    return sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=1600,
                             callback=callback, **options)


def _meter(rms):
    # Coarse RMS bands on signed 16-bit samples, approximately -50/-36/-20 dBFS.
    return LEVELS[sum(rms >= threshold for threshold in (104, 520, 3277))]


def _capture_mic(emit, stream, transcribe, *, clock=time.monotonic, wait=time.sleep):
    samples = bytearray()
    level = "quiet"
    audible = False
    overflow = False

    def receive(data, frames, timing, status):
        nonlocal level, audible, overflow
        overflow |= bool(status)
        remaining = SECONDS * RATE * 2 - len(samples)
        block = memoryview(data).cast("B")[:remaining]
        if not block:
            return
        samples.extend(block)
        values = block.cast("h")
        level = _meter(math.isqrt(sum(n * n for n in values) // len(values)))
        audible |= level != "quiet"

    try:
        with stream(receive):
            until = clock() + SECONDS
            while clock() < until:
                emit("recording " + level)
                wait(min(.25, max(0, until - clock())))
        if overflow or len(samples) < RATE * 2 * (SECONDS - 1):
            return "input_error"
        if not audible:
            return "quiet"
        emit("recognizing")
        try:
            words = re.findall(r"[a-z]+(?:'[a-z]+)?", transcribe(bytes(samples)).casefold())
        except Exception:
            return "asr_error"
        if not words:
            return "no_words"
        return f"complete {min(999, len(words))} {int(words == PHRASE)}"
    finally:
        samples.clear()


def _hello(emit):
    if sys.platform == "darwin":
        import capyplatform
        emit("verifying")
        result = capyplatform.current().unlock.verify("Verify your identity for the Capy Space device check")
        return {"Verified": "passed", "Canceled": "cancelled", "DeviceBusy": "busy",
                "NotConfiguredForUser": "unavailable", "DeviceNotPresent": "unavailable",
                "DisabledByPolicy": "unavailable"}.get(result, "failed")
    from shieldspeech import _system_directory
    import shieldpolicy
    ps = _system_directory() / "WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().with_name("hello.ps1")
    for path in (ps, script):
        shieldpolicy.require_local_path(path)
    emit("verifying")
    result = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", str(script), "verify", "Verify your identity for the Capy Space device check"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=125)
    states = {b"Verified": "passed", b"Canceled": "cancelled", b"DeviceBusy": "busy",
              b"NotConfiguredForUser": "unavailable", b"DeviceNotPresent": "unavailable",
              b"DisabledByPolicy": "unavailable"}
    return states.get(result.stdout.strip(), "failed") if result.returncode == 0 else "failed"


def _worker(kind):
    import shieldpolicy
    if os.name == "nt":
        from hello_session import _contain_verifier
        _contain_verifier()  # Dedicated process only. Its native children die when it exits.
    shieldpolicy.install()
    if os.read(0, 1) != b"G":
        return

    def parent_watch():
        os.read(0, 1)  # The supervisor holds the write end until cleanup.
        os._exit(1)

    threading.Thread(target=parent_watch, daemon=True).start()

    def emit(message):
        print(message, flush=True)

    if kind == "hello":
        emit(_hello(emit))
    else:
        from shieldspeech import transcribe
        # Shared WASAPI can coexist with Capy's wake-word listener. The supervisor
        # separately refuses app recordings, including ones started during this check.
        emit(_capture_mic(emit, _mic_stream, transcribe))


def _native(kind, phase, alive):
    """Reap our process and its private job before releasing the check slot."""
    failed = "input_error" if kind == "microphone" else "failed"
    if not alive():
        return failed
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")  # A hidden console process with usable pipes.
    command = [str(python), "-I", "-B", str(Path(__file__).resolve()), "--worker", kind]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        events = queue.SimpleQueue()

        def read():
            try:
                # At most 20 updates plus phase and terminal lines for a five-second capture.
                for _ in range(32):
                    line = proc.stdout.readline(80)
                    if not line or not line.endswith(b"\n"):
                        break
                    events.put(line.decode("ascii").strip())
            finally:
                events.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            if alive():
                proc.stdin.write(b"G")
                proc.stdin.flush()
            while alive():
                try:
                    line = events.get(timeout=.2)
                except queue.Empty:
                    continue
                if line is None:
                    break
                if line.startswith("recording ") or line in ("recognizing", "verifying"):
                    phase(line)
                else:
                    return line
            return failed
        finally:
            # Signal the actual interpreter even if the Windows venv executable
            # is a launcher. Its parent watcher then closes the private native job.
            try:
                proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            reader.join()


@dataclass
class _Check:
    id: str
    kind: str
    grant: bytes
    start: float
    state: str = "starting"
    recording_at: float | None = None
    level: str = "quiet"
    ended: float | None = None
    word_count: int | None = None
    matched: bool = False


class DeviceChecks:
    def __init__(self, *, grant_id, stop, runner=_native, mic_busy=_app_recording, clock=time.monotonic):
        self._grant_id, self._stop = grant_id, stop
        self._run, self._busy, self._clock = runner, mic_busy, clock
        self._lock = threading.RLock()
        self._current = self._working = None
        self._seen = {}  # One-shot starts, including cancel-before-start.
        self._expiry = None

    def _grant(self):
        try:
            if not self._stop.is_set():
                return self._grant_id()
        except Exception:
            pass
        return None

    def _refresh(self, grant):
        check = self._current
        now = self._clock()
        if check and (not grant or check.grant != grant or
                      (check.ended is not None and now - check.ended >= RESULT_TTL)):
            self._forget()
        elif check and check.ended is None and now - check.start >= LIMITS[check.kind]:
            self._finish(check, "timed_out")

    def _forget(self):
        self._current = None
        if self._expiry:
            self._expiry.cancel()
            self._expiry = None

    def _finish(self, check, state):
        check.state, check.ended = state, self._clock()
        check.level = "quiet"
        def expire():
            with self._lock:
                if self._current is check:
                    self._forget()
        self._expiry = threading.Timer(RESULT_TTL, expire)
        self._expiry.daemon = True
        self._expiry.start()

    def _view(self, owner=False):
        c = self._current
        if c is None:
            return {"state": "idle"}
        now = self._clock() if c.ended is None else c.ended
        result = {"kind": c.kind, "state": c.state, "elapsed_ms": max(0, int((now - c.start) * 1000))}
        if owner and c.state == "recording":
            result.update(level=c.level, remaining_ms=max(0, SECONDS * 1000 - int((now - c.recording_at) * 1000)))
        if c.state == "complete":
            result.update(word_count=c.word_count, matched=c.matched)
        return result

    def status(self):
        grant = self._grant()
        with self._lock:
            self._refresh(grant)
            return self._view()

    def action(self, action, body):
        keys = {"id", "kind"} if action == "start" else {"id"}
        if action not in ("start", "poll", "cancel") or type(body) is not dict or set(body) != keys:
            return {"state": "invalid"}, 400
        ident = body["id"]
        try:
            parsed = uuid.UUID(ident) if isinstance(ident, str) else None
            if not parsed or parsed.version != 4 or str(parsed) != ident:
                raise ValueError
        except ValueError:
            return {"state": "invalid"}, 400
        if action == "start" and (type(body["kind"]) is not str or body["kind"] not in LIMITS):
            return {"state": "invalid"}, 400
        grant = self._grant()
        with self._lock:
            self._refresh(grant)
            if not grant:
                return {"state": "locked"}, 423
            now = self._clock()
            self._seen = {key: until for key, until in self._seen.items() if until > now}
            check = self._current
            owns = check is not None and check.id == ident
            if action == "poll":
                return (self._view(True), 200) if owns else ({"state": "expired"}, 404)
            if action == "cancel":
                if owns:
                    self._forget()
                if ident not in self._seen and len(self._seen) >= 256:
                    return {"state": "busy"}, 429
                self._seen[ident] = now + ID_TTL
                return {"state": "cancelled"}, 200
            if self._working or ident in self._seen:
                return {"state": "busy"}, 409
            if len(self._seen) >= 256:
                return {"state": "busy"}, 429
            self._seen[ident] = now + ID_TTL
            if body["kind"] == "microphone" and self._busy():
                return {"state": "busy"}, 409
            self._forget()
            check = _Check(ident, body["kind"], grant, now)
            self._current = self._working = check
            try:
                threading.Thread(target=self._perform, args=(check,), daemon=True).start()
            except RuntimeError:
                self._working = None
                self._finish(check, "failed")
            return self._view(True), 200

    def _perform(self, check):
        def alive():
            grant = self._grant()
            with self._lock:
                self._refresh(grant)
                if self._current is not check or check.ended is not None:
                    return False
                if check.kind == "microphone" and self._busy():
                    self._finish(check, "busy")
                    return False
                return True

        def phase(message):
            with self._lock:
                if self._current is not check or check.ended is not None:
                    return
                if check.kind == "microphone" and message.startswith("recording ") and message[10:] in LEVELS:
                    if check.recording_at is None:
                        check.recording_at = self._clock()
                    check.state, check.level = "recording", message[10:]
                elif (check.kind, message) in (("hello", "verifying"), ("microphone", "recognizing")):
                    check.state = message

        result = ""
        try:
            result = self._run(check.kind, phase, alive) if alive() else ""
        except Exception:
            result = ""
        finally:
            # A cancelled or superseded worker may never publish its late native outcome.
            with self._lock:
                self._working = None
                if self._current is check and check.ended is None and alive():
                    state = "failed" if check.kind == "hello" else "input_error"
                    if check.kind == "hello" and result in HELLO_RESULTS:
                        state = result
                    elif check.kind == "microphone":
                        match = re.fullmatch(r"complete ([1-9][0-9]{0,2}) ([01])", result)
                        if match:
                            check.word_count, check.matched = int(match[1]), match[2] == "1"
                            state = "complete"
                        elif result in MIC_RESULTS - {"complete"}:
                            state = result
                    self._finish(check, state)


def handle_post(handler, action, checks):
    """Call after the shell's local authentication, Origin and CSRF checks."""
    def deny(code):
        return handler._deny_post(code, b'{"state":"invalid"}', "application/json")
    if handler.headers.get("Transfer-Encoding") or handler.headers.get_content_type() != "application/json":
        return deny(415)
    sizes = handler.headers.get_all("Content-Length", [])
    if len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,9}", sizes[0]):
        return deny(400)
    size = int(sizes[0])
    if not 0 < size <= 256:
        return deny(413)
    def distinct(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate fields")
        return obj
    try:
        raw = handler.rfile.read(size)
        if len(raw) != size:
            return deny(400)
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=distinct)
    except (UnicodeError, ValueError, RecursionError):
        return deny(400)
    result, code = checks.action(action, body)
    return handler._json(result, code)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--worker" and sys.argv[2] in LIMITS:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    _worker(sys.argv[2])
