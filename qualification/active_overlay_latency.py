"""Measure pointing-to-result latency on a never-activated Windows desktop.

Run with the repo venv: python -I -B qualification/active_overlay_latency.py
Add --baseline to restore the before version in a temporary directory.
--overlay accepts a saved version of app/activeoverlay.py for matched comparisons.
The synthetic hub has 23 ms request time and makes the proposal ready 50 ms
after Act returns. It accepts no decisions. The Tk controls, helper queues,
native window hit test and target handoff run normally.
"""
import argparse
import faulthandler
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import traceback
from unittest.mock import patch
import uuid

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
APP = ROOT / "app"
OVERLAY = APP / "activeoverlay.py"
sys.path[:0] = [str(HERE.parent), str(APP)]
import native_smoke as ns
from hardware_matrix import supply, utc

Q = "Describe the synthetic target"
ANSWER = "Synthetic fixture answer"
PROPOSAL = "Review the synthetic fixture step"
clock = time.perf_counter


def worker(source, count):
    desktop = os.environ["CAPY_DESKTOP"]
    tmp = Path(os.environ["CAPY_TEST_TEMP"])
    ns.check(desktop.startswith("CapySmoke-") and ns.current_desktop() == desktop, "Private desktop required")
    ns.check(Path(os.environ["MYRECALL_ROOT"]).resolve().is_relative_to(tmp.resolve()), "Fixture profile required")
    sys.modules.update({"mss": None, "PIL.ImageGrab": None})
    spec = importlib.util.spec_from_file_location("activeoverlay", OVERLAY)
    ao = sys.modules["activeoverlay"] = importlib.util.module_from_spec(spec)
    exec(compile(source.read_bytes(), str(OVERLAY), "exec"), ao.__dict__)
    hwnd, pid, coords = json.loads((tmp / "target.json").read_text())
    point = tuple(coords)
    target = ao.Target(*point, hwnd, pid)
    rows = []

    class Hub:
        def preferred_theme(self):
            return "dark"

        def request(self, path, body):
            if path == ao.BASE + "status":
                return dict(enabled=True, locked=False, screen_aware=True, helper_pid=os.getpid(),
                            command="idle", command_id=0)
            if path in (ao.BASE + "ask", ao.BASE + "act"):
                ns.check(body == target.body(Q), "Wrong frozen target or prompt")
                time.sleep(.023)
                self.ready = clock()
                if path.endswith("/ask"):
                    return {"answer": ANSWER}
                self.ready += .050
                self.run_id = "fixture-" + str(len(rows))
                self.polls = 0
                return dict(run_id=self.run_id, state="thinking")
            if path == ao.AGENT + "status":
                self.polls += 1
                if clock() < self.ready:
                    return dict(run_id=self.run_id, state="thinking")
                return dict(run_id=self.run_id, state="waiting",
                            pending=dict(id=self.run_id + "-1", kind="approval", describe=PROPOSAL))
            if path == ao.AGENT + "stop" and body == {"run_id": self.run_id}:
                return {"ok": True}
            raise AssertionError("Unexpected route or run ID: " + path)

    hub = Hub()
    class TimedDesktop(ao.Desktop):
        def __init__(self, win, root):
            super().__init__(win, root)
            ns.check(win.window_at(point) == hwnd and win.pid(hwnd) == pid, "Fixture target mismatch")
            self.read_appearance = lambda: (False, False, False)
            self.front = hwnd
            self.win.foreground = lambda: self.front
            self.win.activate = self.focus_fixture
            self.root.report_callback_exception = self.fail
            self.root.after(10, self.start_trial)

        def fail(self, exc, value, tb):
            (tmp / "failed.txt").write_text("".join(traceback.format_exception(exc, value, tb)))
            self.quit()

        def focus_fixture(self, window):
            ns.check(window in (hwnd, self.hwnd()), "Non-fixture window")
            self.front = window
            return True

        def start_trial(self):
            if self.controller.mode != "follow":
                self.root.after(10, self.start_trial)
                return
            self.kind = ("ask", "act")[len(rows) % 2]
            self.front = hwnd
            self.begin = clock()
            self.controller.open()  # same callback used by the sprite, including point acquisition
            ns.check(self.controller.target == target and self.panel.winfo_viewable(), "Panel or target missing")
            self.entry.insert(0, Q)
            self.submit = clock()
            self.buttons[self.kind].invoke()
            ns.check(self.controller.busy == self.kind, "Submission refused")
            self.root.after(1, self.observe)

        def observe(self):
            now = clock()
            ns.check(now - self.begin < 8, "Timed out waiting for visible " + self.kind)
            label = ANSWER if self.kind == "ask" else PROPOSAL
            if self.output.winfo_viewable() and self.output.get("1.0", "end-1c") == label:
                if self.kind == "act":
                    ns.check(self.controller.run == hub.run_id and self.controller.pending["id"] == hub.run_id + "-1",
                             "Wrong proposal")
                    button = self.buttons["approve"]
                    if not (button.winfo_viewable() and not button.instate(["disabled"])):
                        self.root.after(1, self.observe)
                        return
                seen = clock()
                rows.append(dict(kind=self.kind, warmup=len(rows) < 2,
                                 point_to_visible_ms=round(1000 * (seen - self.begin), 2),
                                 submit_to_visible_ms=round(1000 * (seen - self.submit), 2),
                                 ready_to_visible_ms=round(1000 * (seen - hub.ready), 2),
                                 status_reads=hub.polls if self.kind == "act" else 0))
                self.buttons["dismiss"].invoke()
                if len(rows) == 2 * (1 + count):
                    self.quit()
                else:
                    self.root.after(35 + (len(rows) * 17) % 62, self.start_trial)
            else:
                self.root.after(1, self.observe)

    # Stub before Tk starts following; the input desktop cursor is never read.
    with patch.object(ao.Windows, "point", lambda self: point), patch.object(ao, "Desktop", TimedDesktop):
        ao.run(hub, os.getpid())
    ns.check(len(rows) == 2 * (1 + count), "Incomplete native run")
    (tmp / "rows.tmp").write_text(json.dumps(rows))
    (tmp / "rows.tmp").rename(tmp / "rows.json")


def measure(source, count, baseline):
    with ns.fixture_directory() as tmp:
        snapshot = tmp / "activeoverlay.py"
        snapshot.write_bytes(source.read_bytes())
        if baseline:
            repair = HERE.with_name("active_overlay_latency_baseline.patch")
            # Archived sources may already contain some baseline hunks. Only
            # admit the exact historical bytes, regardless of Git's hunk count.
            subprocess.run([ns.GIT, "apply", "--no-index", "--reject", str(repair)], cwd=tmp,
                           capture_output=True, check=False)
            expected = "5b04835fe6e4481558d00bf1e4d42b0b4fcd3e6ab099ef7bc14637c1bac30b89"
            original = snapshot.read_bytes().replace(b"\r\n", b"\n")
            ns.check(hashlib.sha256(original).hexdigest() == expected,
                     "Baseline source differs from the measured revision")
            snapshot.write_bytes(original)
        desktop = "CapySmoke-" + uuid.uuid4().hex
        env = dict(ns.fixture_env(tmp), CAPY_DESKTOP=desktop, CAPY_TEST_TEMP=str(tmp))
        def wait(filename, alive):
            deadline = clock() + 20 + 4 * count
            while not (tmp / filename).exists():
                if (tmp / "failed.txt").exists():
                    raise RuntimeError((tmp / "failed.txt").read_text())
                if not alive() or clock() >= deadline:
                    if (tmp / filename).exists():
                        break
                    log = tmp / "worker.log"
                    detail = log.read_text(errors="replace") if log.exists() else ""
                    raise RuntimeError("Worker exited or timed out: " + filename + "\n" + detail)
                time.sleep(.03)

        args = [sys.executable, "-I", "-B"]
        start, power = utc(), supply()
        with ns.private_desktop(desktop), ns.component_process(
                args + [ROOT / "tests/test_activeoverlay.py", "--target"], env, tmp, desktop) as target:
            wait("target.json", target)
            with ns.component_process(args + [HERE, "--worker", "--overlay", snapshot, "--pairs", str(count)],
                                      env, tmp, desktop) as child:
                wait("rows.json", child)
        rows = json.loads((tmp / "rows.json").read_text())
        return dict(start=start, end=utc(), start_power=power, end_power=supply(),
                    overlay_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                    pairs=count, warmup_pairs=1, rows=rows, medians_ms={
                        kind: {key: round(statistics.median(r[key] for r in rows if r["kind"] == kind and
                                                           not r["warmup"]), 2)
                               for key in ("point_to_visible_ms", "submit_to_visible_ms", "ready_to_visible_ms")}
                        for kind in ("ask", "act")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, choices=range(1, 33), default=8, metavar="1..32")
    parser.add_argument("--overlay", type=Path, default=OVERLAY)
    parser.add_argument("--baseline", action="store_true", help="Restore the measured baseline in the fixture only")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    opt = parser.parse_args()
    if opt.worker:
        try:
            with (Path(os.environ["CAPY_TEST_TEMP"]) / "worker.log").open("w", buffering=1) as log:
                from contextlib import redirect_stderr
                faulthandler.enable(log)
                with redirect_stderr(log):
                    worker(opt.overlay.resolve(), opt.pairs)
        except BaseException:
            (Path(os.environ["CAPY_TEST_TEMP"]) / "failed.txt").write_text(traceback.format_exc())
            raise
    else:
        result = measure(opt.overlay.resolve(), opt.pairs, opt.baseline)
        if opt.output:
            with opt.output.open("x", encoding="utf-8") as out:
                print(json.dumps(result, indent=2), file=out)
        print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=2))
