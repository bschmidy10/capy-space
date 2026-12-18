"""Drop shelf: shake the pointer while dragging files to park them on a shelf, then drag them out anywhere.

The shelf itself is native (macos/Sources/CapySpace/DropShelf.swift on a Mac, app/dropshelf.py on Windows). Its
shortcut is off by default; the shake gesture is what opens it, and the Settings switch turns both off.
"""
import sys

import toolbox


def _open(cfg: dict, action: str) -> dict:
    """The launcher's "Show drop shelf": the Mac app or the Windows helper shows it (the shortcut path is native)."""
    if sys.platform == "darwin":
        import hubmac
        ok = hubmac.overlay_cmd("dropshelf")
    else:
        import socket
        try:  # the Click to Do helper's command socket (myrecall.HELPER_PORTS["clicktodo"])
            with socket.create_connection(("127.0.0.1", 18201), timeout=2) as conn:
                conn.sendall(b"dropshelf\n")
            ok = True
        except OSError:
            ok = False
    return {"ok": bool(ok)} if ok else {"ok": False, "error": "Capy Space's desktop helper isn't running."}


toolbox.register(toolbox.Tool(
    id="dropshelf", name="Drop shelf",
    summary="Shake the pointer while dragging files to park them, then drag them out anywhere.",
    mac_hotkey="off", win_hotkey="off", page="", opener=_open, order=80,
    commands=(toolbox.Command("dropshelf.open", "Show drop shelf", ("dropover", "yoink", "drag", "shelf", "park"),
                              action="open"),),
))
