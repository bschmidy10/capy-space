"""Capy Space tray + supervisor.

This is what starts at sign-in. It shows the tray icon and keeps myrecall.py running: if it crashes it is restarted
(2 s, 5 s, 15 s, 30 s back-off; after 6 crashes in 10 minutes it stops retrying and says so in the tray).
myrecall.py in turn supervises its helpers (Click to Do, captions, file index, embedding server).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import hubipc
import pystray  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
APP = Path(__file__).with_name("myrecall.py")
PORT = 18200


class Supervisor:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.quitting = False
        self.crashes: list[float] = []
        self.gave_up = False
        self.status = {}
        self.icon: pystray.Icon | None = None

    # ---- child process
    def start_child(self):
        self.proc = subprocess.Popen([sys.executable, str(APP)], cwd=str(ROOT))

    def watch(self):
        delays = [2, 5, 15, 30]
        while not self.quitting:
            if self.proc is None:
                self.start_child()
            code = self.proc.wait()
            if self.quitting:
                return
            if code == 0:  # a clean, requested stop (e.g. myrecall.ps1 stop): close the tray as well
                self.quitting = True
                if self.icon:
                    self.icon.stop()
                return
            now = time.time()
            self.crashes = [t for t in self.crashes if now - t < 600] + [now]
            self._log(f"myrecall.py exited with code {code} (crash {len(self.crashes)} in 10 min)")
            if len(self.crashes) >= 6:
                self.gave_up = True
                self.notify("Capy Space keeps crashing", "Stopped restarting it. Use 'Restart Capy Space' in the tray menu, "
                                                       "or check MyRecall\\data\\myrecall.log.")
                self.refresh()
                return
            time.sleep(delays[min(len(self.crashes) - 1, len(delays) - 1)])
            self.start_child()

    def restart(self):
        self.gave_up = False
        self.crashes.clear()
        self.shutdown_child()
        self.proc = None
        threading.Thread(target=self.watch, daemon=True).start()

    def shutdown_child(self):
        """Ask myrecall.py to shut down cleanly (it stops its helpers), then make sure everything is gone."""
        if self.proc and self.proc.poll() is None:
            self.api("/api/shutdown", {})
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True,
                               creationflags=0x08000000)

    # ---- talking to Capy Space
    def api(self, path, body=None):
        try:
            tok = (ROOT / "data" / "token.txt").read_text().strip()
            req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}",
                                         json.dumps(body).encode() if body is not None else None,
                                         {"Content-Type": "application/json", "X-MyRecall-Token": tok, "X-MyRecall": "1"})
            with hubipc.open_request(req, timeout=5) as r:
                return json.loads(r.read() or b"{}")
        except Exception:
            return None

    def helper(self, port, cmd):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
                s.sendall((cmd + "\n").encode())
        except OSError:
            pass

    # ---- tray UI
    _icons: dict = {}

    def state(self) -> str:
        s = self.status or {}
        if self.gave_up:
            return "error"
        if not s:
            return "starting"
        if (s.get("meeting") or {}).get("recording"):
            return "meeting"  # red dot badge while meeting notes are listening
        return "paused" if s.get("paused") else "normal"

    def image(self) -> Image.Image:
        """Icons drawn by make_icons.py: the Capy Space mark, plus a badge for paused / meeting / starting / error."""
        st = self.state()
        if st not in self._icons:
            p = ROOT / "app" / "assets" / f"tray-{st}.png"
            try:
                self._icons[st] = Image.open(p).convert("RGBA")
            except OSError:  # assets missing: plain fallback
                img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
                ImageDraw.Draw(img).rounded_rectangle([4, 4, 60, 60], radius=14, fill=(99, 80, 230))
                self._icons[st] = img
        return self._icons[st]

    def title(self) -> str:
        s = self.status
        if self.gave_up:
            return "Capy Space - stopped after repeated crashes"
        if not s:
            return "Capy Space - starting…"
        mt = s.get("meeting") or {}
        if mt.get("recording"):
            return f"Capy Space - taking meeting notes · {mt.get('elapsed', 0) // 60} min"
        pw = s.get("power") or {}
        saving = {"battery": " · saving battery", "saver": " · energy saver"}.get(pw.get("mode"), "")
        state = "paused" if s.get("paused") else "paused (energy saver)" if s.get("skip_reason") == "energy saver" else "recording"
        dnd = " · do not disturb" if s.get("dnd") else ""
        return f"Capy Space - {state} · {s.get('frames', 0)} snapshots{saving}{dnd}"

    def refresh(self):
        if self.icon:
            st = self.state()
            if st != getattr(self, "_shown", None):  # only swap the bitmap when the state changes
                self._shown = st
                self.icon.icon = self.image()
            self.icon.title = self.title()
            self.icon.update_menu()

    def poll_status(self):
        busy: set = set()
        seen_prompt = seen_end = seen_rec = None
        polls = 0
        while not self.quitting:
            self.status = self.api("/api/status") or {}
            self.awake = self.api("/api/keepawake") or {}
            if polls % 12 == 0 or not self.tools:  # the Toolbox list changes only in Settings: once a minute is plenty
                self.tools = self.tool_rows(self.api("/api/toolbox"))
            polls += 1
            mt = self.status.get("meeting") or {}
            call = mt.get("call") or {}
            now = set((mt.get("processing") or {}).keys())
            if busy - now and self.status:
                self.notify("Meeting notes ready", "Open Capy Space → Meeting notes to read them.")
            busy = now
            p, e = call.get("prompt"), call.get("ended")
            if p and not p.get("shown") and p.get("t") != seen_prompt:  # no on-screen prompt (Click to Do is off)
                self.notify("Call detected", f"{p['app']} is using your microphone. To take notes, choose "
                                             "Start meeting notes from this icon's menu.")
            seen_prompt = p.get("t") if p else seen_prompt
            if e and e.get("t") != seen_end and seen_end is not None:
                self.notify("Call ended", f"Your {e['app']} call ended - writing the notes on the NPU…")
            seen_end = e.get("t") if e else (seen_end if seen_end is not None else 0)
            sc = self.status.get("selfcheck") or {}
            if sc.get("time") and sc["time"] != getattr(self, "_sc_seen", sc["time"]) and (sc.get("summary") or {}).get("fail"):
                self.notify("Capy Space self-check", f"{sc['summary']['fail']} check(s) failed - see Preferences & privacy → Self-check.")
            if sc.get("time"):
                self._sc_seen = sc["time"]
            rec_id = mt.get("id") if mt.get("recording") else None
            if rec_id and rec_id != seen_rec and mt.get("auto_app") and call.get("mode") == "auto":
                self.notify("Meeting notes", f"Taking notes for your {mt['auto_app']} call. They stop when it ends.")
            seen_rec = rec_id
            nud = self.status.get("nudges") or []  # Capy's nudges: game starting / final, rain coming, briefing ready
            if self.status:
                if getattr(self, "_nudge_seen", None) is None:  # first look after starting: don't replay old ones
                    self._nudge_seen = max((x["id"] for x in nud), default=0)
                for n in nud:
                    if n["id"] > self._nudge_seen:
                        self.notify(n["title"], n["text"])
                        self._nudge_seen = n["id"]
            self.refresh()
            time.sleep(5)

    def toggle_dnd(self):
        self.api("/api/prefs/all", {"dnd": not self.status.get("dnd")})
        self.status = self.api("/api/status") or self.status
        self.refresh()

    def meeting_recording(self, item=None) -> bool:
        return bool((self.status.get("meeting") or {}).get("recording"))

    def toggle_meeting(self):
        if self.meeting_recording():
            r = self.api("/api/meetings/stop", {})
            if r is not None:
                self.notify("Meeting notes", "Stopped. Writing your notes on the NPU…")
        else:
            r = self.api("/api/meetings/start", {"sources": "both"})
            if r and r.get("recording"):
                self.notify("Meeting notes", "Listening to your mic and this PC's sound. Nothing is sent anywhere. "
                                             "Let people know their words are being transcribed.")
            else:
                self.notify("Meeting notes", "Couldn't start - check the microphone.")
        self.status = self.api("/api/status") or self.status
        self.refresh()

    # ---- Toolbox (app/toolbox.py): every switched-on tool in a Tools submenu, so new tools show up here by themselves
    tools: list = []
    TOOLS_SHOWN_ELSEWHERE = ("clipboard",)  # the Clipboard item at the top already opens it

    @classmethod
    def tool_rows(cls, reply) -> list:
        """The switched-on tools from GET /api/toolbox, in Settings order, minus the ones the menu already shows."""
        rows = (reply or {}).get("tools") if isinstance(reply, dict) else None
        return [r for r in rows or [] if isinstance(r, dict) and r.get("on") and isinstance(r.get("id"), str)
                and r["id"] not in cls.TOOLS_SHOWN_ELSEWHERE]

    @staticmethod
    def tool_title(row) -> str:
        """"Screenshot\tCtrl+Alt+S": Windows shows the text after the tab right-aligned, like a menu shortcut."""
        name = str(row.get("name") or row["id"]).replace("&", "&&")
        label = row.get("label")
        return f"{name}\t{label}" if label and label != "Off" else name

    def run_tool(self, tool_id):
        def go():
            r = self.api(f"/api/toolbox/{tool_id}/open", {})
            if r is None:
                self.notify("Capy Space", "Couldn't open that tool. Is Capy Space running?")
            elif r.get("page"):
                self.open_hub(r["page"])
            elif r.get("message"):
                self.notify("Capy Space", r["message"])
            elif r.get("error"):
                self.notify("Capy Space", r["error"])
            self.awake = self.api("/api/keepawake") or getattr(self, "awake", {})
            self.refresh()
        threading.Thread(target=go, daemon=True).start()

    def tool_items(self):
        rows = self.tools
        if not rows:
            return [pystray.MenuItem("Waiting for Capy Space…", None, enabled=False)]
        items = [pystray.MenuItem(self.tool_title(r), (lambda t: lambda: self.run_tool(t))(r["id"])) for r in rows]
        return items + [pystray.Menu.SEPARATOR, pystray.MenuItem("Customize tools…", lambda: self.open_hub("tools"))]

    # ---- Keep awake (app/keepawake.py): a session from this menu, rules in Tools › Keep awake
    AWAKE_TIMES = ((30, "For 30 minutes"), (60, "For 1 hour"), (120, "For 2 hours"), (300, "For 5 hours"))

    def awake_manual(self) -> bool:
        return bool((getattr(self, "awake", None) or {}).get("manual"))

    def awake_for(self, until) -> bool:
        m = (getattr(self, "awake", None) or {}).get("manual")
        return bool(m) and (m.get("until") or 0) == until

    def awake_title(self) -> str:
        a = getattr(self, "awake", None) or {}
        m = a.get("manual")
        if m and m.get("until"):
            return "Keep awake: on until " + time.strftime("%H:%M", time.localtime(m["until"]))
        return "Keep awake: on" if a.get("active") else "Keep awake"

    def keep_awake(self, minutes):
        def go():
            r = self.api("/api/keepawake/stop", {}) if minutes is False else \
                self.api("/api/keepawake/start", {"minutes": minutes, "display": True})
            if r is not None:
                self.awake = r
            elif minutes is not False:
                self.notify("Keep awake", "Couldn't keep the PC awake. Is Capy Space running?")
            self.refresh()
        threading.Thread(target=go, daemon=True).start()

    def notify(self, title, msg):
        if (self.status or {}).get("quiet"):  # Do not disturb, presenting or full screen: stay silent
            return
        try:
            if self.icon:
                self.icon.notify(msg, title)
        except Exception:
            pass

    def open_hub(self, view="home"):
        import hubwin
        import myrecall as mr
        if view == "clipboard":
            threading.Thread(target=hubwin.show_hub, args=(mr.load_config(), view), daemon=True).start()
            return
        if view == "meetings" and hubwin.find_hub():  # already open: switch its page, then bring it forward
            self.api("/api/hub/inject", {"nav": view})
            threading.Thread(target=hubwin.show_hub, args=(mr.load_config(), view), daemon=True).start()
            return
        threading.Thread(target=hubwin.toggle_hub, args=(mr.load_config(), view), daemon=True).start()

    def menu(self):
        paused = lambda item: bool(self.status.get("paused"))  # noqa: E731
        return pystray.Menu(
            pystray.MenuItem("Open Capy Space", lambda: self.open_hub(), default=True),
            pystray.MenuItem("Clipboard", lambda: self.open_hub("clipboard")),
            pystray.MenuItem("Click to Do", lambda: self.helper(18201, "clicktodo")),
            pystray.MenuItem("Take screenshot", lambda: self.helper(18201, "screenshot")),
            pystray.MenuItem("Live captions", lambda: self.helper(18202, "toggle")),
            pystray.MenuItem(lambda item: "Stop meeting notes" if self.meeting_recording() else "Start meeting notes",
                             lambda: threading.Thread(target=self.toggle_meeting, daemon=True).start(),
                             checked=self.meeting_recording),
            pystray.MenuItem("Meeting notes…", lambda: self.open_hub("meetings")),
            pystray.MenuItem(lambda item: self.awake_title(), pystray.Menu(
                pystray.MenuItem("Until I turn it off", lambda: self.keep_awake(None), checked=lambda item: self.awake_for(0)),
                *[pystray.MenuItem(label, (lambda m: lambda: self.keep_awake(m))(m)) for m, label in self.AWAKE_TIMES],
                pystray.MenuItem("Turn off", lambda: self.keep_awake(False), enabled=lambda item: self.awake_manual()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Rules…", lambda: self.open_hub("keepawake")))),
            pystray.MenuItem("Tools", pystray.Menu(self.tool_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Pause recording", lambda: self.api("/api/resume" if self.status.get("paused") else "/api/pause", {}),
                             checked=paused),
            pystray.MenuItem("Do not disturb", lambda: threading.Thread(target=self.toggle_dnd, daemon=True).start(),
                             checked=lambda item: bool(self.status.get("dnd"))),
            pystray.MenuItem("Preferences && privacy", lambda: self.open_hub("prefs")),
            pystray.MenuItem("Report a problem…", lambda: self.open_hub("home") or self.api("/api/report", {"text": "(reported from the tray - see the logs)", "page": "tray"})),
            pystray.MenuItem("Restart Capy Space", lambda: threading.Thread(target=self.restart, daemon=True).start()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Capy Space", self.quit),
        )

    def quit(self, icon=None, item=None):
        self.quitting = True
        try:
            import hubwin
            hubwin.overlay_cmd("quit")
        except Exception:
            pass
        self.shutdown_child()
        if self.icon:
            self.icon.stop()

    def _log(self, msg):
        with open(ROOT / "data" / "tray.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

    def run(self):
        threading.Thread(target=self.watch, daemon=True).start()
        threading.Thread(target=self.poll_status, daemon=True).start()
        self.icon = pystray.Icon("MyRecall", self.image(), self.title(), self.menu())
        self.icon.run()


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 18204))  # single instance
    except OSError:
        return
    (ROOT / "data").mkdir(parents=True, exist_ok=True)
    Supervisor().run()


if __name__ == "__main__":
    main()
