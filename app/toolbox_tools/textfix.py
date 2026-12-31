"""Fix selected text: select text in any app, press the shortcut, and Capy fixes, shortens, translates or answers it.
The Mac app handles it natively (macos/Sources/CapySpace/TextFixer.swift); app/textfix.py asks the local model."""
import sys

import toolbox


def _open(cfg, action):
    if sys.platform != "darwin":
        return {"ok": False}
    import hubmac
    return {"ok": hubmac.overlay_cmd("textfix")}


toolbox.register(toolbox.Tool(
    id="textfix", name="Fix selected text",
    summary="Select text in any app, then fix, shorten, translate or answer it.",
    mac_hotkey="ctrl+option+f", win_hotkey="off", platforms=("mac",), opener=_open, order=25,
    commands=(toolbox.Command("textfix.open", "Fix selected text",
                              ("grammar", "spelling", "rewrite", "shorten", "translate", "reply", "proofread")),),
))
