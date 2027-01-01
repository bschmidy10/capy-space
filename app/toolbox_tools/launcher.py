"""The launcher (the mini bar): one bar for apps, files, math, units, currencies, the clipboard, snippets, screenshots and every tool's
commands, with Ask Capy for anything else. See app/launcher.py; the bars are app/minibar.py and MiniBarPanel.swift."""
import toolbox

toolbox.register(toolbox.Tool(
    id="launcher", name="Quick Ask",
    summary="Find apps, files, clips, snippets and screenshots, do math, and run any tool from one bar.",
    # ⌃⌥A, as on Windows. (⌃⌥Space, its first Mac shortcut, is macOS's own "Select next source in Input menu".)
    mac_hotkey="ctrl+option+a", win_hotkey="ctrl+alt+a", order=5,
    # The mini bar had its shortcuts before the Toolbox: keep the same keys. The Mac app (HotkeySpec.minibarFromConfig)
    # and the Click to Do helper (clicktodo.py) register them themselves.
    config_keys={"mac": "mac_minibar_hotkey", "win": "minibar_hotkey"}, managed=False,
))
