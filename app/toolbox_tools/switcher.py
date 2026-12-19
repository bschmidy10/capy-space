"""Window switcher (AltTab-style) on the Mac: hold ⌥ and press Tab to see every window with a preview, keep pressing
Tab to move, and let go of ⌥ to bring that window forward.

The Mac app does all of it (macos/Sources/CapySpace/WindowSwitcher.swift). The shortcuts below are registered by the
Toolbox and handled natively as "switcher", "switcher.previous" and "switcher.app_windows", with no round trip to the
server. While the switcher is up it pairs with window snapping: ⌥⇧← and ⌥⇧→ snap the chosen window to a half, ⌥⇧↑
fills the screen with it, and ⌥S puts the window you started from and the chosen one side by side.

Windows has Alt+Tab built in, so this tool is Mac only.
"""
import toolbox

S = toolbox.Shortcut


def _open_mac(cfg: dict, action: str) -> dict:
    """The launcher's command runs in the Mac app, which opens the switcher and keeps it up until you choose."""
    return {"ok": True, "native": "switcher", "shortcut": "" if action == "open" else action}


toolbox.register(toolbox.Tool(
    id="switcher", name="Window switcher",
    summary="Hold ⌥ and press Tab to see every window with a preview, then let go to switch. Snap the chosen window "
            "from there too.",
    # ⌥Tab, as in AltTab: ⌘Tab stays the system's app switcher.
    mac_hotkey="option+tab",
    platforms=(toolbox.MAC,), order=61,
    opener=_open_mac,
    shortcuts=(
        S("previous", "Show the switcher, starting from the last window", mac="option+shift+tab"),
        S("app_windows", "Show only the front app's windows", mac="option+`"),
    ),
    commands=(
        toolbox.Command("switcher.open", "Switch windows", ("alt tab", "alttab", "window", "switch", "expose",
                                                            "mission control")),
    ),
))
