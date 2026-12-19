"""Keep awake: stop the computer sleeping for a while, or while a download runs, an app is open or you present
(Amphetamine-style). The shortcut turns a session on or off; rules live in Tools › Keep awake."""
import toolbox


def _open(cfg, action):
    import keepawake
    if action == "open":
        return {"ok": True, "page": "keepawake"}
    r = keepawake.toggle() if action == "toggle" else keepawake.stop() if action == "stop" else keepawake.start(None)
    return {"ok": True, "active": r["active"], "message": "Keeping your computer awake." if r["manual"] else
            "Keep awake is off." if not r["active"] else "Your own session is off; a rule still keeps the computer awake."}


toolbox.register(toolbox.Tool(
    id="keep-awake", name="Keep awake", summary="Stop your computer sleeping for a while, or while you download, call or present.",
    # Off by default: the menu bar (Mac) and tray (Windows) menus are the main way in; pick a shortcut in Settings.
    mac_hotkey="off", win_hotkey="off", platforms=("mac", "win"), opener=_open, order=90,
    commands=(toolbox.Command("keep-awake.toggle", "Keep computer awake", ("caffeine", "amphetamine", "sleep", "awake"),
                              action="toggle"),
              toolbox.Command("keep-awake.open", "Keep awake rules", ("sleep", "download", "presenting", "zoom"))),
))
