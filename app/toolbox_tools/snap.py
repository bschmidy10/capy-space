"""Window snapping (Rectangle-style) on the Mac, and saved window layouts on both platforms.

On the Mac the app does the work (macos/Sources/CapySpace/WindowSnapper.swift): each shortcut below is registered by
the Toolbox and handled natively as "snap.<shortcut id>", with no round trip to the server. The ids match
SnapAction.shortcutID in macos/Sources/CapyCore/WindowSnap.swift.

Windows already snaps windows (Win+arrows, dragging to an edge, Snap Layouts), so there Capy adds only what Snap
lacks: saved layouts that come back when the same monitors are plugged in (app/windowlayouts.py).
"""
import toolbox

S = toolbox.Shortcut

# All on ⌃⌥, clear of Capy's own ⌃⌥V (clipboard), ⌃⌥L (captions) and ⌃⌥Q (Click to Do), as in Rectangle.
SNAP_SHORTCUTS = (
    S("left_half", "Left half", mac="ctrl+option+left"),
    S("right_half", "Right half", mac="ctrl+option+right"),
    S("top_half", "Top half", mac="ctrl+option+up"),
    S("bottom_half", "Bottom half", mac="ctrl+option+down"),
    S("top_left", "Top left quarter", mac="ctrl+option+u"),
    S("top_right", "Top right quarter", mac="ctrl+option+i"),
    S("bottom_left", "Bottom left quarter", mac="ctrl+option+j"),
    S("bottom_right", "Bottom right quarter", mac="ctrl+option+k"),
    S("first_third", "First third", mac="ctrl+option+d"),
    S("center_third", "Center third", mac="ctrl+option+f"),
    S("last_third", "Last third", mac="ctrl+option+g"),
    S("first_two_thirds", "First two thirds", mac="ctrl+option+e"),
    S("last_two_thirds", "Last two thirds", mac="ctrl+option+t"),
    S("maximize", "Fill the screen", mac="ctrl+option+return"),
    S("almost_maximize", "Almost fill the screen"),
    S("center", "Center", mac="ctrl+option+c"),
    S("restore", "Restore the size before snapping", mac="ctrl+option+delete"),
    S("next_display", "Move to the next display", mac="ctrl+option+cmd+right"),
    S("previous_display", "Move to the previous display", mac="ctrl+option+cmd+left"),
)
LAYOUT_SHORTCUTS = (
    S("save_layout", "Save the window layout for these displays"),
    S("restore_layout", "Restore the window layout for these displays"),
)
LAYOUT_COMMANDS = (
    toolbox.Command("snap.save_layout", "Save window layout", ("windows", "arrange", "monitor", "display"), "save_layout"),
    toolbox.Command("snap.restore_layout", "Restore window layout", ("windows", "arrange", "monitor", "display"),
                    "restore_layout"),
)


def _open_mac(cfg: dict, action: str) -> dict:
    """The launcher's commands run in the Mac app, which has the handlers ("snap.<action>")."""
    return {"ok": True, "native": "snap", "shortcut": "" if action == "open" else action}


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
    id="snap", name="Window snapping",
    summary="Snap windows to halves, thirds and corners with ⌃⌥ keys or by dragging to an edge, and keep a layout "
            "for each set of displays.",
    platforms=(toolbox.MAC,), order=60,
    # The switch keeps the key the Mac app reads (WindowSnapSettings.fromConfig).
    config_keys={"on": "mac_window_snapping"},
    opener=_open_mac,
    shortcuts=SNAP_SHORTCUTS + LAYOUT_SHORTCUTS,
    commands=(
        toolbox.Command("snap.left_half", "Snap window to the left half", ("tile", "split", "rectangle"), "left_half"),
        toolbox.Command("snap.right_half", "Snap window to the right half", ("tile", "split", "rectangle"), "right_half"),
        toolbox.Command("snap.maximize", "Fill the screen with this window", ("maximize", "zoom", "full"), "maximize"),
        toolbox.Command("snap.center", "Center this window", ("middle",), "center"),
        toolbox.Command("snap.next_display", "Move window to the next display", ("monitor", "screen"), "next_display"),
    ) + LAYOUT_COMMANDS,
))

toolbox.register(toolbox.Tool(
    id="window-layouts", name="Window layouts",
    summary="Windows Snap arranges windows. Capy remembers where they were for each set of monitors and puts "
            "them back when you plug those monitors in again.",
    platforms=(toolbox.WIN,), order=60,
    opener=_open_windows,
    shortcuts=LAYOUT_SHORTCUTS,
    commands=LAYOUT_COMMANDS,
))
