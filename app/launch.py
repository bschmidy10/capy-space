"""Start menu / taskbar entry: make sure Capy Space is running, then open (or focus) the Capy Space window."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
sys.path.insert(0, str(ROOT / "app"))
import hubipc


def _up(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _start_tray():
    if os.environ.get("CAPY_TRAY_HOST") == "rust":
        cmd = [str(ROOT / "bin/capy-tray.exe")]
    else:
        cmd = [str(ROOT / "venv/Scripts/pythonw.exe"), str(ROOT / "app/tray.py")]
    subprocess.Popen(cmd, cwd=str(ROOT), creationflags=0x08000000)


def _tray_action(cfg, action):
    import hubwin
    if action == "quit":
        hubwin.overlay_cmd("quit", cfg)
    elif action == "clipboard":
        hubwin.show_hub(cfg, action)
    elif action == "meetings" and hubwin.find_hub():
        try:
            hubwin._post_to_hub(cfg, "/api/hub/inject", {"nav": action})
        except OSError:
            pass
        hubwin.show_hub(cfg, action)
    elif action in ("home", "meetings", "prefs"):
        hubwin.toggle_hub(cfg, action)
    else:
        raise ValueError("Unknown tray action")


def main():
    import json
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8")) if (ROOT / "config.json").exists() else {}
    if sys.argv[1:2] == ["--tray-action"]:
        if len(sys.argv) != 3:
            raise ValueError("Expected one tray action")
        _tray_action(cfg, sys.argv[2])
        return
    port = cfg.get("web_port", 18200)
    if not _up(port):
        if not _up(18204):  # tray (supervisor) not running either: start the whole app
            _start_tray()
        for _ in range(60):
            time.sleep(0.5)
            if _up(port):
                break
    import hubwin
    arg = sys.argv[1] if len(sys.argv) > 1 else "home"
    if arg.lower().startswith(("capy:", "myrecall:")):  # capy:<question> from Win+R, Command Palette, a link…
        import json as _json
        import urllib.parse
        import urllib.request
        q = urllib.parse.unquote(arg.split(":", 1)[1]).strip().strip("/").strip()
        if q:
            tok = (ROOT / "data" / "token.txt").read_text().strip()
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/hub/inject", _json.dumps({"text": q[:1000], "link": True}).encode(),
                                         {"Content-Type": "application/json", "X-MyRecall-Token": tok, "X-MyRecall": "1"})
            hubipc.open_request(req, timeout=10).close()
        hubwin.show_hub(cfg, "home")
        return
    if arg == "home" and cfg.get("hub_style") == "active":
        hubwin.companion_command(cfg, "prompt")
        return
    hubwin.show_hub(cfg, arg if arg in ("home", "prefs", "meetings", "files", "clipboard", "capyplugins", "capyshield", "capysend", "capyfind", "snippets") else "home")


if __name__ == "__main__":
    main()
