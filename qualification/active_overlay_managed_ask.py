"""One pointing-to-visible Ask on a non-input Windows desktop.

Run with the project venv and -I -B. Without --model this exercises only the
fixture. --model uses a pre-existing managed Gemma on 127.0.0.1:18181.
"""
import argparse
from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
import traceback
from unittest.mock import patch
import uuid
import weakref

HERE = Path(__file__).resolve()
INSTALL = HERE.parents[1]
APP = INSTALL / "app"
sys.path[:0] = [str(HERE.parent), str(APP)]
import native_smoke as ns
import active_overlay_smoke as native
from hardware_matrix import supply, utc
from history_moment_smoke import FixtureServer, PORT, pinned_engine

QUESTION = "What color does the pointed label say the test indicator is? Give just the color."
MODEL = "local/capy-chat-vl:Q4_0"
clock = time.perf_counter
check = ns.check


def capture_case(tmp, desktop, live):
    check(desktop.startswith("CapyOverlayQA_") and ns.current_desktop() == desktop, "Wrong desktop")
    profile = Path(os.environ["MYRECALL_ROOT"]).resolve()
    check(profile.is_relative_to(tmp), "Temporary profile required")
    guard = Guard(tmp)
    sys.addaudithook(guard.audit)
    import myrecall as mr
    import activecontext as ac
    import activeoverlay as ao
    import shieldpolicy
    check(mr.DB_PATH.is_relative_to(tmp) and shieldpolicy._state_path().is_relative_to(tmp), "Unisolated storage")
    pid, root, label, _, _ = map(int, (tmp / "controls").read_text().split())
    win = ac._Windows()
    thread, actual = win.process_id(root)
    desk = ns.required(ns.winfn("user32", "GetThreadDesktop", wt.HANDLE, wt.DWORD)(thread))
    def desk_name(handle):
        buf, size = ct.create_unicode_buffer(128), wt.DWORD()
        ns.required(win.object_info(handle, 2, buf, ct.sizeof(buf), ct.byref(size)))
        return buf.value
    check(desk_name(desk) == desktop and actual == pid and win.root(label, 2) == root and
          win.process_id(label)[1] == pid and Path(win._ordinary_process(pid)[0]).resolve() == tmp / "Fixture.exe",
          "Label does not belong to the private native fixture")
    input_desk = ns.required(win.input_desktop(0, False, 1))
    try:
        check(desk_name(input_desk) != desktop, "Input desktop must be distinct")
    finally:
        win.close_desktop(input_desk)
    with win.physical():
        rect = wt.RECT()
        ns.required(win.rect(label, ct.byref(rect)))
        point = (rect.left + 9, (rect.top + rect.bottom) // 2)
        check(win.point(wt.POINT(*point)) == label, "Point missed native label")
    expected = ao.Target(*point, root, pid)
    trace, times = {}, {}
    def private_session(_):
        check(ns.current_desktop() == desktop, "Thread left the private desktop")

    original_init = ac._Windows.__init__
    def private_foreground(instance):
        original_init(instance)
        instance.foreground = lambda: root

    original_capture = ac.capture
    def observe_capture(cfg, target, **policy):
        check(target == vars(expected), "Unapproved window or coordinates")
        times["capture_start"] = clock()
        value = original_capture(cfg, target, **policy)
        check(value["text"] == native.LABEL and not value.get("image"), "Unexpected native evidence")
        times["capture_end"] = clock()
        trace["capture_source"] = value["source"]
        return value

    real_post = mr.trustedlocal.post
    def model_post(port, path, payload, *args, **kwargs):
        check(port == PORT and path == "/v1/chat/completions" and payload["model"] == MODEL, "Unexpected endpoint")
        guard.check_messages(payload["messages"])
        check("model_start" not in times, "Only one inference allowed")
        times["model_start"] = clock()
        answer = real_post(port, path, payload, *args, **kwargs)
        times["model_end"] = clock()
        trace["inference_answer"] = answer["choices"][0]["message"]["content"]
        return answer

    def dry_chat(cfg, root, ensure, owner, verify, messages, limit):
        check(verify(), "Binding changed")
        guard.check_messages(messages)
        trace["inference_answer"] = "Apricot (fixture rehearsal)."
        return trace["inference_answer"]

    class ObservedDesktop(ao.Desktop):
        def __init__(self, w, tk):
            super().__init__(w, tk)
            self.read_appearance = lambda: (False, False, False)
            self.front = root
            self.win.foreground = lambda: self.front
            self.win.activate = self.activate_fixture
            self.root.report_callback_exception = self.failed
            self.root.after(10, self.begin)

        def activate_fixture(self, handle):
            check(handle in (root, self.hwnd()), "Unexpected focus target")
            self.front = handle
            return True

        def failed(self, exc, value, tb):
            trace["error"] = "".join(traceback.format_exception(exc, value, tb))
            self.quit()

        def begin(self):
            if self.controller.mode != "follow":
                self.root.after(10, self.begin)
                return
            times["point"] = clock()
            self.controller.open()
            check(self.controller.target == expected and self.panel.winfo_viewable(), "Point/panel mismatch")
            self.entry.insert(0, QUESTION)
            times["submit"] = clock()
            self.buttons["ask"].invoke()
            check(self.controller.busy == "ask", "Ask did not start")
            self.root.after(5, self.observe)

        def observe(self):
            check(clock() - times["point"] < 165, "Timed out waiting for visible answer")
            if self.controller.busy:
                self.root.after(5, self.observe)
                return
            answer = self.output.get("1.0", "end-1c")
            check(answer == trace.get("inference_answer"), "Ask returned " + answer[:240])
            if not self.output.winfo_viewable() or not win.visible(self.hwnd()):
                self.root.after(5, self.observe)
                return
            times["visible"] = clock()
            trace["visible_answer"] = answer.strip()
            self.quit()

    token = secrets.token_urlsafe(32)
    cfg = dict(mr.DEFAULT_CONFIG, hub_style="active", screen_aware=True, lock_with_hello=False,
               llm_autostart=False, llm_model=MODEL, llm_url=f"http://127.0.0.1:{PORT}/v1", web_auto=False)
    with ExitStack() as stack:
        stack.enter_context(patch.object(ac._Windows, "_interactive", private_session))
        stack.enter_context(patch.object(ac._Windows, "__init__", private_foreground))
        stack.enter_context(patch.object(ac, "capture", observe_capture))
        stack.enter_context(patch.object(ac, "_image_at", side_effect=AssertionError("Text-only native target")))
        stack.enter_context(patch.object(mr.COMPANION, "state", return_value=dict(helper_pid=os.getpid(),
                                 command="idle", command_id=0)))
        stack.enter_context(patch.object(ao.Windows, "point", lambda self: point))
        stack.enter_context(patch.object(ao, "Desktop", ObservedDesktop))
        if live:
            owner = stack.enter_context(pinned_engine(mr.trustedlocal, guard, MODEL))
            stack.enter_context(patch.object(mr, "ROOT", INSTALL))
            stack.enter_context(patch.object(mr, "_llm_proc", owner))
            stack.enter_context(patch.object(mr, "ensure_llm", lambda _: "Engine exited" if owner.poll() is not None else None))
            stack.enter_context(patch.object(mr.trustedlocal, "post", model_post))
            trace.update(engine=owner.path.name, pid=owner.pid, model=guard.reported_model)
        else:
            stack.enter_context(patch.object(mr.trustedlocal, "chat", dry_chat))
        server = stack.enter_context(FixtureServer(("127.0.0.1", 0),
                                    mr.make_handler(cfg, None, None, token, threading.Event())))
        guard.hub_port = server.server_port
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        stack.callback(server.shutdown)
        (profile / "config.json").write_text(json.dumps(dict(web_port=server.server_port, theme="dark")))
        (profile / "data").mkdir(exist_ok=True)
        (profile / "data/token.txt").write_text(token)
        ao.run(ao.Hub(profile), os.getpid())
        check("error" not in trace and "visible" in times, trace.get("error", "No answer rendered"))
        if live:
            check(owner.poll() is None and guard.sent == 1, "Managed engine or inference count changed")
    duration = lambda a, b: round((times[b] - times[a]) * 1000, 2)
    trace.update(point_to_visible_ms=duration("point", "visible"), native_capture_ms=duration("capture_start", "capture_end"),
                 submit_to_visible_ms=duration("submit", "visible"), question=QUESTION, quoted_label=native.LABEL,
                 answer_matches_label="apricot" in trace["visible_answer"].casefold(), real_inference=live,
                 shield=shieldpolicy.status(), model_posts=guard.sent,
                 simulated=["synthetic pointer and typing", "inactive desktop foreground and interactive-session attestation",
                            "helper registration and disposable unlocked profile"])
    if live:
        trace.update(model_request_ms=duration("model_start", "model_end"),
                     model_return_to_visible_ms=duration("model_end", "visible"))
    return trace


class Guard:
    def __init__(self, tmp):
        self.profile = Path(os.environ["CAPY_MODEL_PROFILE"]).resolve()
        self.tmp = tmp
        self.sockets = weakref.WeakSet()
        self.hub_port = None
        self.attested = self.sent = 0

    def check_messages(self, messages):
        check([m["role"] for m in messages] == ["system", "user"], "Unexpected context")
        parts = messages[1]["content"]
        check(len(parts) == 1 and parts[0]["type"] == "text" and json.loads(parts[0]["text"]) == {
              "question": QUESTION, "quoted_ui_text": native.LABEL}, "Only the fixture question and label are allowed")

    def audit(self, event, args):
        if event == "open" and isinstance(args[0], (str, bytes)):
            path = Path(os.fsdecode(args[0])).absolute()
            if path.is_relative_to(self.profile):
                fixture_code = path.parent == HERE.parent and path.suffix == ".py"
                check(fixture_code or any(path.is_relative_to(p) for p in (self.tmp, APP, INSTALL/"venv", Path(sys.base_prefix))),
                      "File outside fixture/application code: " + path.name)
                if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                    check(path.is_relative_to(self.tmp), "Non-fixture write")
        if event in ("sqlite3.connect", "subprocess.Popen", "os.startfile", "os.system", "socket.sendto"):
            raise RuntimeError("Unexpected operation: " + event)
        if event == "socket.bind":
            check(args[1] == ("127.0.0.1", 0), "Unexpected listener")
        if event == "socket.connect":
            check(args[1] in (("127.0.0.1", self.hub_port), ("127.0.0.1", PORT)), "Unexpected destination")
        if event == "socket.getaddrinfo":
            check(args[0] == "127.0.0.1", "Unexpected name lookup")
        if event == "http.client.send":
            conn, data = args
            if conn.port == PORT:
                check(conn.sock in self.sockets and not conn.auto_open, "Unattested model connection")
                if not data.startswith((b"GET /v1/models HTTP/", b"POST /v1/chat/completions HTTP/")):
                    self.check_messages(json.loads(data)["messages"])
                    check(self.sent == 0, "Duplicate inference")
                    self.sent += 1
            elif conn.port == self.hub_port and data.startswith((b"POST ", b"GET ")):
                check(data.startswith((b"GET /api/active-overlay/status HTTP/", b"POST /api/active-overlay/ask HTTP/")),
                      "Only status and Ask are allowed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    opts = parser.parse_args()
    if opts.worker:
        tmp = Path(os.environ["CAPY_TEST_TEMP"]).resolve()
        try:
            result = capture_case(tmp, os.environ["CAPY_DESKTOP"], opts.model)
        except Exception:
            result = {"error": traceback.format_exc()}
        (tmp/"result.tmp").write_text(json.dumps(result))
        (tmp/"result.tmp").rename(tmp/"result.json")
        return
    with ns.fixture_directory() as tmp:
        desktop = "CapyOverlayQA_" + uuid.uuid4().hex
        env = dict(ns.fixture_env(tmp), CAPY_DESKTOP=desktop, CAPY_TEST_TEMP=str(tmp),
                   CAPY_MODEL_PROFILE=str(Path.home()))
        exe = native.build_fixture(tmp, env)
        started, power = utc(), supply()
        with ns.private_desktop(desktop), ns.component_process([exe, tmp], env, tmp, desktop):
            native.wait_for((tmp/"controls").exists, "fixture controls")
            argv = [sys.executable, "-I", "-B", HERE, "--worker"] + (["--model"] if opts.model else [])
            with ns.component_process(argv, env, tmp, desktop) as alive:
                def done():
                    if (tmp/"result.json").exists():
                        return True
                    check(alive() or (tmp/"result.json").exists(), "Fixture process exited")
                native.wait_for(done, "native answer", 180)
                result = json.loads((tmp/"result.json").read_text())
    result.update(start=started, end=utc(), power_start=power, power_end=supply(),
                  overlay_sha256=hashlib.sha256((APP/"activeoverlay.py").read_bytes()).hexdigest())
    if opts.output:
        with opts.output.open("x", encoding="utf-8") as f:
            print(json.dumps(result, indent=2), file=f)
    print(json.dumps(result, indent=2))
    if "error" in result or not result["answer_matches_label"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
