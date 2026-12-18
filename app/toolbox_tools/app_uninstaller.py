"""App uninstaller (Mac): remove an app and the files it left behind, to the Trash so it can be undone
(AppCleaner-style)."""
import toolbox

toolbox.register(toolbox.Tool(
    id="app-uninstaller", name="App uninstaller", summary="Remove an app and the files it left behind, with undo.",
    mac_hotkey="off", platforms=("mac",), page="appcleaner", order=95,
    commands=(toolbox.Command("app-uninstaller.open", "Uninstall an app", ("appcleaner", "remove", "delete", "leftovers")),),
))
