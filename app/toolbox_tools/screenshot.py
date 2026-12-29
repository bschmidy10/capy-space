"""Capy Screenshot: capture an area, a window or a scrolling page, mark it up, copy its text or pin it (Shottr-style).

The Mac app (macos/Sources/CapySpace/Screenshot.swift) and the Windows Click to Do helper (app/shotwin.py) register
these shortcuts themselves from the config keys below, so the press opens the capture overlay with no round trip.
Scrolling capture is listed as its own entry because it has its own config keys on both platforms.

The Mac defaults are Shottr's: ⇧⌘S for an area or window, ⇧⌘1 for the whole screen, ⌃⌥⌘O to copy the text (or QR code)
in an area, and ⌃` to reopen the last shot. The Mac app handles the extra ones natively ("screenshot.full" and so on).
"""
import sys

import toolbox


def _open(cfg, action):
    """The launcher or Settings asked for a capture: hand it to the native tool."""
    what = "scrollshot" if action == "scroll" else "screenshot"
    if sys.platform == "darwin":
        import hubmac
        return {"ok": hubmac.overlay_cmd(what)}
    import myrecall
    return {"ok": myrecall.trigger_helper("clicktodo", what)}


toolbox.register(toolbox.Tool(
    id="screenshot", name="Screenshot", summary="Capture an area or window, mark it up, copy its text or pin it on top.",
    mac_hotkey="shift+cmd+s", win_hotkey="ctrl+alt+s", opener=_open, order=40,
    config_keys={"on": "screenshots", "mac": "mac_screenshot_hotkey", "win": "screenshot_hotkey"}, managed=False,
    commands=(toolbox.Command("screenshot.capture", "Take a screenshot", ("capture", "shottr", "snip", "markup", "ocr")),
              toolbox.Command("screenshot.scroll", "Scrolling screenshot", ("long", "page", "capture", "scroll"),
                              action="scroll")),
    shortcuts=(toolbox.Shortcut("full", "Capture the whole screen", mac="shift+cmd+1"),
               toolbox.Shortcut("text", "Copy text from an area", mac="ctrl+option+cmd+o"),
               toolbox.Shortcut("last", "Show the last screenshot", mac="ctrl+`")),
))

toolbox.register(toolbox.Tool(
    id="scrollshot", name="Scrolling screenshot", summary="Capture a long page while it scrolls, as one tall image.",
    mac_hotkey="off", win_hotkey="ctrl+alt+r", opener=lambda cfg, action: _open(cfg, "scroll"), order=41,
    config_keys={"on": "screenshots", "mac": "mac_scrollshot_hotkey", "win": "scrollshot_hotkey"}, managed=False,
))
