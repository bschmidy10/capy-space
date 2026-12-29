"""Check a finished Windows install on real Intel/AMD hardware: python windows_x64_install.py --out <folder>

Run it with the installed copy's own Python while Capy is running. It loads every native component, asks the chat model a
question, runs Capy's self-check, opens the overlay and takes a picture of the desktop. It writes report.json and
desktop.png to --out and exits 1 if something Capy can't work without failed. It asks only made-up questions, but the
picture shows whatever is on screen: use it on a test machine.
"""
import argparse
import ctypes
import json
import os
import platform
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
# The installer doesn't fetch the speech model, and a test machine has no Windows Hello or backups: reported, not required.
REQUIRED = ("Local chat", "Image understanding", "Search embeddings", "Screen history data", "Background helpers")


def call(path, body=None, timeout=30):
    config = ROOT / "config.json"
    port = (json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}).get("web_port", 18200)
    headers = {"X-MyRecall-Token": (ROOT / "data" / "token.txt").read_text().strip(), "X-MyRecall": "1",
               "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data, headers)
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.read().decode("utf-8")


def native():
    files = json.loads((ROOT / "native" / "release-manifest.json").read_text(encoding="utf-8-sig"))["x64"]["files"]
    names = [name for name in files if name.startswith("bin/") and name.endswith(".dll")]
    for name in names:
        ctypes.CDLL(str(ROOT / name), winmode=0x100 | 0x800)
    return f"{len(names)} libraries load"


def chat():
    started = time.time()
    answer = call("/api/chat", {"messages": [{"role": "user", "content": "What is 17% of 240? Just the number."}]}, 600)
    if "40.8" not in answer:
        raise AssertionError(f"answered {answer[:200]!r}")
    return f"answered {answer.strip()[:40]!r} in {time.time() - started:.0f} s, including loading the model"


def selfcheck():
    previous = (json.loads(call("/api/selfcheck"))["last"] or {}).get("time")
    call("/api/selfcheck/run", {})
    for _ in range(120):
        time.sleep(5)
        state = json.loads(call("/api/selfcheck"))
        if state["last"] and state["last"]["time"] != previous and not state["running"]:
            break
    else:
        raise AssertionError("the self-check didn't finish in 10 minutes")
    results = state["last"]["results"]
    for r in results:
        print(f"     {r['status']:5} {r['name']}: {r['detail']}")
    bad = [r["name"] for r in results if r["name"] in REQUIRED and r["status"] == "fail"]
    if bad:
        raise AssertionError("failed: " + ", ".join(bad))
    return f"{sum(r['status'] == 'ok' for r in results)} of {len(results)} ok"


def recording():
    # Capy doesn't record while nobody is using the PC: open a window and keep nudging the mouse.
    notepad = subprocess.Popen(["notepad.exe"])
    try:
        return wait_for_snapshot()
    finally:
        notepad.terminate()


def wait_for_snapshot():
    for turn in range(24):
        ctypes.windll.user32.mouse_event(1, 40 if turn % 2 else -40, 0, 0, 0)
        status = json.loads(call("/api/status"))
        if status["frames"]:
            return f"{status['frames']} snapshots"
        time.sleep(5)
    raise AssertionError(f"no snapshot after 2 minutes ({status['skip_reason']})")


def overlay(out):
    subprocess.run([sys.executable, str(ROOT / "app" / "launch.py")], timeout=60, check=True)  # the Start menu entry
    time.sleep(15)
    running = subprocess.run(["tasklist", "/fi", "imagename eq MyRecallOverlay.exe", "/fo", "csv", "/nh"],
                             capture_output=True, text=True).stdout
    from PIL import ImageGrab
    ImageGrab.grab().save(out / "desktop.png")
    if "MyRecallOverlay.exe" not in running:
        raise AssertionError("the overlay isn't running")
    return "running (see desktop.png)"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # self-check details use characters the console may lack
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    if platform.machine() != "AMD64":
        sys.exit(f"This checks Intel and AMD PCs; this Python is {platform.machine()}.")
    report, failed = {"cpu": platform.processor()}, False
    # Snapshots and the overlay need a signed-in desktop, which a hosted runner may not give: reported, not required.
    for name, check, required in (("native", native, True), ("chat", chat, True), ("self-check", selfcheck, True),
                                  ("recording", recording, False), ("overlay", lambda: overlay(out), False)):
        try:
            ok, detail = True, check()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        failed |= required and not ok
        report[name] = {"ok": ok, "detail": detail}
        print(f"{'ok  ' if ok else 'FAIL' if required else 'warn'} {name}: {detail}", flush=True)
    (out / "report.json").write_text(json.dumps(report, indent=1))
    sys.exit(failed)


if __name__ == "__main__":
    main()
