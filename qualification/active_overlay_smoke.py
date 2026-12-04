"""Offline Active Overlay qualification. Run venv/Scripts/python.exe -I -B qualification/active_overlay_smoke.py --record.

Uses a disposable profile and non-input desktop. The controller and the Win32 fixture
are separate processes. No cursor movement, SendInput, screen capture or desktop switch.
"""
import argparse
from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from native_smoke import (APP, check, component_process, current_desktop, fixture_env,
                          private_desktop, required, winfn)

LABEL = "The test indicator is apricot."
CONTROL = "Enable fixture lamp"
APP_FILES = ("activecontext.py", "agent.py", "myrecall.py")
RESULT = HERE / "results" / "active-overlay-smoke.json"

# Stock STATIC and BUTTON controls. Precreate the overlapping replacement to ensure
# its HWND is different. The fixture alone can show/hide them on its desktop.
NATIVE = r"""
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
sealed class Fixture : Form {
    [DllImport("user32", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern IntPtr CreateWindowEx(int ex, string cls, string text, int style,
        int x, int y, int w, int h, IntPtr parent, IntPtr menu, IntPtr instance, IntPtr param);
    [DllImport("user32")] static extern bool ShowWindow(IntPtr hwnd, int how);
    [DllImport("user32")] static extern bool SetProcessDPIAware();
    readonly string dir;
    readonly Timer timer = new Timer();
    IntPtr oldBox, newBox;
    protected override bool ShowWithoutActivation { get { return true; } }
    Fixture(string path) {
        dir = path; Text = "Native qualification fixture"; StartPosition = FormStartPosition.Manual;
        Bounds = new Rectangle(30, 35, 440, 210);
    }
    IntPtr Child(string cls, string label, int id, int style, int top) {
        IntPtr h = CreateWindowEx(0, cls, label, 0x40000000 | style, 20, top, 335, 32,
            Handle, new IntPtr(id), IntPtr.Zero, IntPtr.Zero);
        if(h == IntPtr.Zero) throw new Exception("Cannot create fixture control");
        return h;
    }
    protected override void OnShown(EventArgs e) {
        base.OnShown(e);
        IntPtr label = Child("STATIC", "The test indicator is apricot.", 101, 0x10000100, 14);
        oldBox = Child("BUTTON", "Enable fixture lamp", 102, 0x10000003, 69);
        newBox = Child("BUTTON", "Enable fixture lamp", 103, 3, 69);
        string ready = Path.Combine(dir, "controls");
        File.WriteAllText(ready+".tmp", String.Join(" ", new object[]{Process.GetCurrentProcess().Id,
            Handle.ToInt64(), label.ToInt64(), oldBox.ToInt64(), newBox.ToInt64()}));
        File.Move(ready+".tmp", ready);
        timer.Interval = 30;
        timer.Tick += delegate {
            if(File.Exists(Path.Combine(dir, "replace"))) {
                timer.Stop(); ShowWindow(oldBox, 0); ShowWindow(newBox, 8);
                File.WriteAllText(Path.Combine(dir, "replaced"), "ok");
            }
        };
        timer.Start();
    }
    [STAThread] static void Main(string[] args) {
        SetProcessDPIAware(); Application.Run(new Fixture(args[0]));
    }
}
"""


def wait_for(fn, description, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(.04)
    raise RuntimeError("Timeout waiting for " + description)


def build_fixture(tmp, env):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    src, exe = tmp / "Fixture.cs", tmp / "Fixture.exe"
    src.write_text(NATIVE, encoding="utf-8")
    subprocess.run([str(compiler), "/nologo", "/noconfig", "/target:winexe", "/r:System.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/out:"+str(exe), str(src)],
                   cwd=tmp, env=env, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    return exe


def hashes():
    return {name: hashlib.sha256((APP / name).read_bytes()).hexdigest() for name in APP_FILES}


def exercise(tmp, desktop, report):
    check(re.fullmatch(r"CapyOverlayQA_[0-9a-f]{32}", desktop) and current_desktop() == desktop,
          "Worker must be on the private fixture desktop")
    check(Path(os.environ["MYRECALL_ROOT"]).resolve().is_relative_to(tmp), "Disposable profile required")
    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.bind"}:
            raise AssertionError("Offline qualification attempted to open a network path")
    sys.addaudithook(offline)
    sys.path.insert(0, str(APP))
    import activecontext as ac
    import agent
    import hello_session
    import myrecall as mr

    pid, root, label, checkbox, replacement = map(int, (tmp / "controls").read_text().split())
    # Enforce the desktop and process provenance before accessing control properties.
    windows = ac._Windows()
    thread, actual_pid = windows.process_id(root)
    desk = required(winfn("user32", "GetThreadDesktop", wt.HANDLE, wt.DWORD)(thread))
    name, size = ct.create_unicode_buffer(128), wt.DWORD()
    required(windows.object_info(desk, 2, name, ct.sizeof(name), ct.byref(size)))
    check(name.value == desktop and actual_pid == pid, "Fixture desktop/PID mismatch")
    check(Path(windows._ordinary_process(pid)[0]).resolve() == tmp / "Fixture.exe", "Unexpected fixture executable")
    for child in (label, checkbox, replacement):
        check(windows.root(child, 2) == root and windows.process_id(child)[1] == pid, "Unexpected child")
    input_desk = required(windows.input_desktop(0, False, 1))
    try:
        required(windows.object_info(input_desk, 2, name, ct.sizeof(name), ct.byref(size)))
        check(name.value != desktop, "Fixture must remain off the input desktop")
    finally:
        windows.close_desktop(input_desk)
    report["isolated_desktop_attested"] = True
    simulate_foreground = windows.foreground() != root
    report["foreground_attestation_simulated"] = simulate_foreground

    def target(hwnd):
        rect = wt.RECT()
        with windows.physical():
            required(windows.rect(hwnd, ct.byref(rect)))
            x, y = rect.left + 9, (rect.top + rect.bottom) // 2
            check(windows.point(wt.POINT(x, y)) == hwnd, "WindowFromPoint missed the fixture child")
        return {"pid": pid, "hwnd": root, "x": x, "y": y}

    def checked(hwnd):
        value = ct.c_size_t()
        required(windows.message(hwnd, 0x00f0, 0, 0, 2, 1200, ct.byref(value)))  # BM_GETCHECK
        return value.value

    def private_session():
        check(current_desktop() == desktop, "Thread left the private desktop")

    init_windows = ac._Windows.__init__
    def init_attested(instance):
        init_windows(instance)
        instance.foreground = lambda: root

    def model(cfg, root_dir, ensure, proc, verify, messages, limit):
        check(verify(), "Route rejected before synthetic inference")
        if limit == 400:
            payload = json.loads(messages[-1]["content"][0]["text"])
            check(payload["quoted_ui_text"] == LABEL, "ASK did not capture the native static text")
            return payload["quoted_ui_text"]
        observation = json.loads(messages[-1]["content"].split("\n", 1)[1])
        check(observation["observation"] == CONTROL, "Planner did not receive the pointed checkbox label")
        return json.dumps({"tool": "click", "args": {"id": "pointed"}})

    cfg = {"hub_style":"active", "screen_aware":True, "exclude_processes":[],
           "exclude_title_keywords":[], "web_auto":False}
    stop = threading.Event()
    grant = b"synthetic-session"
    def request(action, question, point):
        reply, code = mr.active_overlay_request(action, {**point, "question":question},
                                                cfg, None, stop, lambda: grant)
        check(code == 200, "Unexpected route status " + str(code))
        return reply

    # Only the desktop foreground/session, helper registration and local inference are
    # simulated. The real privacy checks, point resolution, COM patterns and approval run.
    with ExitStack() as seams:
        seams.enter_context(patch.object(ac._Windows, "_interactive", lambda self: private_session()))
        if simulate_foreground:
            seams.enter_context(patch.object(ac._Windows, "__init__", init_attested))
            seams.enter_context(patch.object(agent, "_foreground_window", return_value=root))
        seams.enter_context(patch.object(hello_session, "grant_id", return_value=grant))
        seams.enter_context(patch.object(mr.COMPANION, "state", return_value={"helper_pid":os.getpid()}))
        seams.enter_context(patch.object(mr.shieldpolicy, "_state", return_value=(False, "a"*32)))
        seams.enter_context(patch.object(mr.trustedlocal, "chat", side_effect=model))

        ask = request("ask", "Read this label.", target(label))
        check(ask.get("answer") == LABEL, "Route returned the wrong synthetic label")
        report["ask"] = {"answer":ask["answer"], "win32_class":"STATIC"}
        for changed in (False, True):
            point = target(checkbox)
            before = checked(checkbox)
            check(before == int(changed) and checked(replacement) == 0, "Unexpected initial checkbox states")
            response = request("act", "Toggle this checkbox.", point)
            run = agent.CURRENT
            check(run and run.run_id == response["run_id"], "Route did not start this agent run")
            def proposed():
                check(run.outcome is None, "Agent ended before approval: " + run.summary)
                return run.public().get("pending")
            pending = wait_for(proposed, "the pointed approval")
            check(pending["kind"] == "approve" and pending["args"] == {"id":"pointed"} and
                  pending["tool"] == "click" and checked(checkbox) == before, "Incorrect pending operation")
            if changed:
                (tmp / "replace").touch()
                wait_for((tmp / "replaced").exists, "replacement control")
                check(target(replacement) == point, "Replacement was not at the approved point")
            accepted = run.decide(True, decision_id=pending["id"])
            if not changed:
                check(accepted, "Approval of the original target was not accepted")
            run._thread.join(20)
            check(not run._thread.is_alive(), "Agent did not finish")
            states = [checked(checkbox), checked(replacement)]
            details = {"agent_state":run.state, "outcome":run.outcome, "step":run.steps[-1]["status"],
                       "summary":run.summary, "receipt_count":len(run.receipts), "before":[before, 0],
                       "after":states, "same_point_new_hwnd":changed, "approval_accepted":accepted}
            report["changed_target" if changed else "approved_toggle"] = details
            if changed:
                check(run.state == "refused" and not run.receipts and states == [before, 0],
                      "Changed target was not refused")
            else:
                check(run.outcome == "verified" and states == [1, 0] and len(run.receipts) == 1,
                      "Approved control change was not verified")


def worker(tmp, desktop):
    report = {"passed":False}
    try:
        exercise(tmp, desktop, report)
        report["passed"] = True
    except Exception as exc:
        import traceback
        report["error"] = type(exc).__name__ + ": " + str(exc)
        cause = exc
        while cause.__context__ is not None:
            cause = cause.__context__
        report["origin"] = [(Path(frame.filename).name, frame.name, frame.lineno)
                            for frame in traceback.extract_tb(cause.__traceback__)[-5:]]
        report["origin_type"] = type(cause).__name__
    out = tmp / "out.json"
    out.with_suffix(".tmp").write_text(json.dumps(report), encoding="utf-8")
    out.with_suffix(".tmp").replace(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--worker", nargs=2, metavar=("TMP", "DESKTOP"))
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]).resolve(), args.worker[1])
        return
    fingerprints = hashes()
    with tempfile.TemporaryDirectory(prefix="capy-overlay-qa-") as folder:
        tmp = Path(folder).resolve()
        env = fixture_env(tmp)
        exe = build_fixture(tmp, env)
        desktop = "CapyOverlayQA_" + uuid.uuid4().hex
        with private_desktop(desktop), component_process([exe, tmp], env, tmp, desktop):
            wait_for((tmp / "controls").exists, "the private native fixture")
            argv = [sys.executable, "-I", "-B", __file__, "--worker", tmp, desktop]
            with component_process(argv, env, tmp, desktop):
                wait_for((tmp / "out.json").exists, "the private qualification worker", 100)
                report = json.loads((tmp / "out.json").read_text(encoding="utf-8"))
    report.update(utc=datetime.now(timezone.utc).isoformat(), source_sha256=fingerprints,
                  simulation=["interactive-session attestation on inactive desktop (see foreground_attestation_simulated)",
                              "unlocked Hello grant, registered companion and in-memory Shield-off state",
                              "in-process synthetic inference and programmatic approval with the actual decision ID"],
                  scope="In-process Active Overlay route, two private processes, stock Win32 STATIC and BUTTON controls.")
    if fingerprints != hashes():
        report.update(passed=False, source_changed_during_run=True)
    print(json.dumps(report, indent=2), flush=True)
    if args.record:
        RESULT.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
