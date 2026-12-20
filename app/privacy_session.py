"""Additional automatic collection restrictions, independent of the history switch."""
import time
import threading
from urllib.parse import urlsplit

# Use app identity and parsed host boundaries, never arbitrary window titles.
_REMOTE = frozenset({
    "screen sharing", "com.apple.screensharing", "remote desktop", "com.apple.remotedesktop",
    "microsoft remote desktop", "com.microsoft.rdc.macos", "windows app", "mstsc", "msrdc",
    "anydesk", "com.philandro.anydesk", "teamviewer", "teamviewerqs", "com.teamviewer.teamviewer",
    "ncplayer", "ninja remote", "ninjaremote", "rustdesk", "splashtop business", "strwinclt",
    "screens 5", "vnc viewer", "vncviewer", "realvnc viewer", "parsec", "connectwise control",
    "screenconnect.client", "screenconnect", "chrome remote desktop", "quickassist", "quick assist",
    "vmware horizon client", "citrix viewer", "remotedesktop", "jump desktop",
})
_HOSTS = ("remotedesktop.google.com", "screenconnect.com", "getscreen.me", "remotedesktop.google")
gate = threading.RLock()


def remote(fg: dict) -> bool:
    for field in ("app", "exe", "bundle"):
        name = str(fg.get(field) or "").replace(chr(92), "/").split("/")[-1].casefold()
        if name.removesuffix(".exe").removesuffix(".app") in _REMOTE:
            return True
    try:
        host = (urlsplit(fg.get("url") or "").hostname or "").rstrip(".")
    except ValueError:
        return True
    return any(host == suffix or host.endswith("." + suffix) for suffix in _HOSTS)


def until(state):
    value = state.get("private_until") if hasattr(state, "get") else None
    if type(value) not in (int, float):
        return 0
    return value if value == -1 or value > time.time() else 0


def stamp(state):
    return state.get("private_epoch") if hasattr(state, "get") else None


def permitted(state, epoch):
    return not until(state) and epoch == stamp(state)


def change(state, minutes):
    if type(minutes) is not int or minutes not in (-1, 0, 15, 60):
        raise ValueError("Invalid duration")
    deadline = time.time() + 60 * minutes if minutes > 0 else minutes
    with gate:
        state.set("private_epoch", time.time_ns())
        state.set("private_until", deadline)
    return deadline
