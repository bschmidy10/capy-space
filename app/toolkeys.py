"""Windows: the Toolbox's global shortcuts.

Registers every shortcut in data/toolbox-win.json (written by the hub from Settings › Toolbox, see toolbox.publish)
with RegisterHotKey. A press opens the tool's hub page directly, or asks the hub to open the tool
(POST /api/toolbox/<id>/open) when the tool has its own opener. Shortcuts another app holds are written to
data/toolbox-hotkeys.json so Settings can name them. The hub restarts this helper after Settings saves.

Tools with their own helper (the clipboard picker) keep registering their own shortcut; they aren't in the file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import urllib.request

import toolbox

WM_HOTKEY = 0x0312


def read_bindings(root: Path) -> list[dict]:
    try:
        value = json.loads((root / "data/toolbox-win.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = value.get("bindings") if isinstance(value, dict) else None
    return [b for b in rows or [] if isinstance(b, dict) and toolbox.win_hotkey(str(b.get("keys", "")))]


def report(root: Path, failed: list[str]) -> None:
    path = root / "data/toolbox-hotkeys.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"failed": failed}), encoding="utf-8")
    os.replace(tmp, path)


def hub(root: Path, port: int, path: str, body: dict | None = None) -> dict:
    import hubipc
    token = (root / "data/token.txt").read_text(encoding="utf-8").strip()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "X-MyRecall": "1", "X-MyRecall-Token": token})
    with hubipc.open_request(req, timeout=30) as response:
        return json.loads(response.read(65536) or b"{}")


def paste_next(root: Path, port: int) -> None:
    """Paste the next clip from the paste stack into the app in front, as if you had pressed Ctrl+V."""
    nxt = hub(root, port, "/api/clips/stack/next", {})
    if type(nxt.get("id")) is not int:
        return
    if hub(root, port, f"/api/clips/{nxt['id']}/copy", {"plain": False}).get("ok") is not True:
        return
    press_ctrl_v()


def press_ctrl_v() -> None:
    import ctypes as ct
    import time
    user = ct.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    # The shortcut's own keys are usually still held: wait for Alt, Shift and Win to come up, so the app sees Ctrl+V.
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and any(user.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
        time.sleep(0.02)
    for vk, up in ((0x11, 0), (0x56, 0), (0x56, 2), (0x11, 2)):  # KEYEVENTF_KEYUP = 2
        user.keybd_event(vk, 0, up, 0)


# Shortcuts this helper handles itself, without a round trip through the tool's opener.
NATIVE = {"clipboard.next": paste_next}


def open_tool(root: Path, port: int, binding: dict) -> None:
    native = NATIVE.get(f"{binding['tool']}.{binding.get('shortcut')}")
    if native:
        native(root, port)
        return
    if binding.get("page") and not binding.get("shortcut"):
        import hubwin  # Windows only
        hubwin.toggle_hub(json.loads((root / "config.json").read_text(encoding="utf-8-sig")), binding["page"])
        return
    hub(root, port, f"/api/toolbox/{binding['tool']}/open", {"shortcut": binding.get("shortcut") or ""})


def main() -> None:
    import ctypes as ct
    from ctypes import wintypes as wt
    root = Path(os.environ.get("MYRECALL_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "MyRecall")
    try:
        port = int(json.loads((root / "config.json").read_text(encoding="utf-8-sig")).get("web_port", 18200))
    except (OSError, ValueError, TypeError):
        port = 18200
    user = ct.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    user.RegisterHotKey.argtypes = [wt.HWND, ct.c_int, wt.UINT, wt.UINT]
    user.RegisterHotKey.restype = wt.BOOL
    bindings, failed, by_id = read_bindings(root), [], {}
    for n, binding in enumerate(bindings, 1):
        mods, vk = toolbox.win_hotkey(binding["keys"])
        if user.RegisterHotKey(None, n, mods, vk):
            by_id[n] = binding
        else:
            failed.append(binding["keys"])
    report(root, failed)
    if not by_id:
        return
    msg = wt.MSG()
    while user.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY and msg.wParam in by_id:
            threading.Thread(target=open_tool, args=(root, port, by_id[msg.wParam]), daemon=True).start()


if __name__ == "__main__":
    main()
