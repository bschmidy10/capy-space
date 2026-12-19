"""Clipboard history: search everything you copied and paste it back (Maccy-style)."""
import toolbox

toolbox.register(toolbox.Tool(
    id="clipboard", name="Clipboard", summary="Search everything you copied and paste it with one key.",
    mac_hotkey="ctrl+option+v", win_hotkey="ctrl+shift+c", page="clipboard", order=10,
    # The clipboard had its shortcuts before the Toolbox: keep reading and writing the same keys. The Mac app
    # (HotkeySpec.clipboardFromConfig) and the Windows picker (clippicker.py) register the shortcut themselves.
    config_keys={"mac": "mac_clipboard_hotkey", "win": "clipboard_hotkey"}, managed=False,
    # Queue clips in the picker (⌥S on a Mac, Alt+S on Windows), then this pastes them one by one.
    shortcuts=(toolbox.Shortcut("next", "Paste next from the paste stack", mac="ctrl+option+shift+v", win="ctrl+alt+shift+v"),),
    commands=(toolbox.Command("clipboard.open", "Search clipboard history", ("paste", "copy", "history", "maccy")),),
))
