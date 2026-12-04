"""Start the release Rust hub and WebView2 overlay together on an isolated desktop."""
import http.client
import json
from pathlib import Path
import secrets
import subprocess
import time
from uuid import uuid4

import smoke


def wait_visible(desktop, running, hidden):
    deadline = time.monotonic() + 35
    while running() and time.monotonic() < deadline:
        try:
            cloak, affinity = smoke.native_state(desktop)
        except OSError as error:
            # FindWindowW may leave the last error unset while startup is in flight.
            if error.winerror not in (0, 1400):
                raise
        else:
            if affinity != 0x11:
                raise AssertionError("Capture exclusion is missing")
            if bool(cloak & 1) == hidden:
                return
        time.sleep(.05)
    raise AssertionError("Native overlay did not reach the expected visibility")


def call(port, token, method, path):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        connection.request(method, path, headers={"X-MyRecall-Token": token, "X-MyRecall": "1"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def main():
    release = smoke.ROOT / "native/target/release"
    ns = smoke.ns
    with ns.fixture_directory() as tmp:
        overlay = smoke.stage(release / "capy-overlay.exe", tmp)
        env = ns.fixture_env(tmp)
        desktop = "CapyRustOverlay-" + uuid4().hex
        token = secrets.token_urlsafe(32)
        hub = subprocess.Popen([release / "capy-hub.exe", "--port", "0"], cwd=tmp, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            hub.stdin.write(token + "\n")
            hub.stdin.close()
            port = json.loads(hub.stdout.readline())["port"]
            status, state = call(port, token, "GET", "/api/native/status")
            assert status == 200 and state["runtime"] == "rust"
            assert call(port, token, "GET", "/api/lock/status")[1]["locked"]
            ns.configure_fixture_hub(tmp, env, port, token)
            args = [overlay, "--fixture", f"--url=http://127.0.0.1:{port}/?t={token}", "show", "home"]
            with ns.private_desktop(desktop), ns.component_process(args, env, overlay.parent, desktop) as running:
                wait_visible(desktop, running, False)
                smoke.forward(overlay, env, desktop, "hide")
                wait_visible(desktop, running, True)
                smoke.forward(overlay, env, desktop, "prep")
                smoke.forward(overlay, env, desktop, "show", "home")
                wait_visible(desktop, running, False)
                smoke.forward(overlay, env, desktop, "quit")
                deadline = time.monotonic() + 5
                while running() and time.monotonic() < deadline:
                    time.sleep(.05)
                assert not running(), "Native overlay did not quit"
            assert call(port, token, "POST", "/api/shutdown") == (200, {"ok": True})
            assert hub.wait(timeout=5) == 0
        finally:
            if hub.poll() is None:
                hub.kill()
                hub.wait()
            hub.stdout.close()
    print("PASS: two ARM64 Rust processes, authenticated home handoff, hide, show, capture exclusion and shutdown.")


if __name__ == "__main__":
    main()
