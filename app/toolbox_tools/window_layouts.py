"""Saved window layouts on Windows.

Windows already snaps windows (Win+arrows, dragging to an edge, Snap Layouts), so Capy adds only what Snap lacks:
saved layouts that come back when the same monitors are plugged in (app/windowlayouts.py).
"""
import toolbox

S = toolbox.Shortcut

LAYOUT_SHORTCUTS = (
    S("save_layout", "Save the window layout for these displays"),
    S("restore_layout", "Restore the window layout for these displays"),
)
LAYOUT_COMMANDS = (
    toolbox.Command("window-layouts.save_layout", "Save window layout", ("windows", "arrange", "monitor", "display"), "save_layout"),
    toolbox.Command("window-layouts.restore_layout", "Restore window layout", ("windows", "arrange", "monitor", "display"),
                    "restore_layout"),
)


def _open_windows(cfg: dict, action: str) -> dict:
    import windowlayouts
    layouts = windowlayouts.instance()
    if layouts is None:
        return {"ok": False, "error": "Window layouts aren't running yet."}
    if action == "save_layout":
        return {"ok": True, "message": layouts.save()}
    if action == "restore_layout":
        return {"ok": True, "message": layouts.restore()}
    return {"ok": True, "page": "prefs"}


toolbox.register(toolbox.Tool(
    id="window-layouts", name="Window layouts",
    summary="Windows Snap arranges windows. Capy remembers where they were for each set of monitors and puts "
            "them back when you plug those monitors in again.",
    platforms=(toolbox.WIN,), order=60,
    opener=_open_windows,
    shortcuts=LAYOUT_SHORTCUTS,
    commands=LAYOUT_COMMANDS,
))
