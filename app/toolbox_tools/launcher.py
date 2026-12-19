"""The launcher (the mini bar): one bar for apps, files, math, units, currencies, the clipboard and every tool's
commands, with Ask Capy for anything else. See app/launcher.py; the bars are app/minibar.py and MiniBarPanel.swift."""
import toolbox

toolbox.register(toolbox.Tool(
    id="launcher", name="Launcher",
    summary="Open apps and files, do math, convert units and currencies, and run any tool from one bar.",
    # No Mac shortcut unless chosen: ⌃⌥Space is macOS's own "Select next source in Input menu".
    mac_hotkey="off", win_hotkey="ctrl+alt+a", order=5,
    # The mini bar had its shortcuts before the Toolbox: keep the same keys. The Mac app (HotkeySpec.minibarFromConfig)
    # and the Click to Do helper (clicktodo.py) register them themselves.
    config_keys={"mac": "mac_minibar_hotkey", "win": "minibar_hotkey"}, managed=False,
))
