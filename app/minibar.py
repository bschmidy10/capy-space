"""Capy Space mini bar: a launcher and ask box that floats over any app (Ctrl+Alt+A by default), plus the Explorer
right-click actions (Summarize / Ask about this file / Find similar files).

* As you type it lists apps, files, math and unit or currency answers, clipboard history and every toolbox command
  (GET /api/launcher, see app/launcher.py). Up and Down pick, Enter runs, Ctrl+1 to Ctrl+9 run a row straight away.
  Anything else falls through to the last row, Ask Capy, which answers right here.

* Lives inside the Click to Do helper (which owns Capy Space's hotkeys and Tk UI) - or runs standalone for right-click.
* Answers stream from Capy Space's /api/quick (Gemma on the NPU; files, screen history and meetings when unlocked).
* "Screen" attaches a picture of the app you were in (taken just before the bar opened) for "what's this error?".
* Esc or clicking elsewhere closes it; "Open in Capy Space" continues in the full window.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import re
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
sys.path.insert(0, str(ROOT / "app"))
import hubipc
import nativeglass

FONT = "Segoe UI"
_SCALE = [1.0]
ASK_HINT = "Find apps, files, clips, snippets and screenshots, or ask Capy · Esc to close"
LAUNCH_HINT = "↑↓ to choose · Enter to open · Ctrl+1–9 · Esc to close"
ICONS = {"app": "▣", "file": "📄", "calc": "=", "clip": "📋", "snippet": "✂", "shot": "🖼", "command": "⌘", "settings": "⚙", "ask": "💬"}


def P(n: float) -> int:
    """Pixels for this display: Tk counts physical pixels in a DPI-aware process (200% screen = 2x)."""
    return max(1, int(round(n * _SCALE[0])))


def _cfg() -> dict:
    p = ROOT / "config.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _req(path, body=None, stream=False):
    port = _cfg().get("web_port", 18200)
    tok = (ROOT / "data" / "token.txt").read_text().strip()
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode() if body is not None else None,
                               {"Content-Type": "application/json", "X-MyRecall-Token": tok, "X-MyRecall": "1"})
    return hubipc.open_request(r, timeout=300)


def _screenshot_data_url() -> str | None:
    """Picture of the monitor with the foreground app, taken before the bar appears."""
    try:
        import base64
        import io
        import mss
        from PIL import Image
        user32 = ctypes.windll.user32
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        with mss.MSS() as s:
            mon = next((m for m in s.monitors[1:] if m["left"] <= pt.x < m["left"] + m["width"]
                        and m["top"] <= pt.y < m["top"] + m["height"]), s.monitors[1])
            shot = s.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        img.thumbnail((1600, 1600))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


class MiniBar:
    def __init__(self, root: tk.Tk, standalone: bool = False):
        self.root, self.standalone = root, standalone
        self.w: tk.Toplevel | None = None
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.file: str | None = None
        self.shot: str | None = None
        self.use_shot = False
        self.kind = "chat"
        self.last_q = ""
        self.previous_turn = None
        self.generation = 0
        self.items: list[dict] = []
        self.sel = 0
        self.lq: queue.Queue = queue.Queue()
        self.typed = 0          # counts keystrokes, so a slow reply for old text is dropped
        self.pending_search = None
        self.items_for = None   # the text the list was made for
        self.enter_pending = False
        self.target = None      # the window and text box you were in, for pasting a clipboard item back

    # ------------------------------------------------------------------ window
    def show(self, file: str | None = None, ask: str | None = None):
        self.generation += 1
        self.q = queue.Queue()
        self.previous_turn = None
        self.busy = False
        self.last_q = ""
        self.file = file
        self.target = None if file else _capture_target()
        self.shot = None if file else _screenshot_data_url()
        self.use_shot = False
        if self.w is None:
            self._build()
        self._reset()
        self._place()
        self.w.deiconify()
        self.w.lift()
        self.w.attributes("-topmost", True)
        self.w.focus_force()
        self.entry.focus_set()
        if ask:
            self.send(ask)  # right-click "Summarize": ask straight away, keep the box free for follow-ups
        elif not file:
            self._search_now()  # the things you open most, before you type

    def _bob(self, step: int, generation: int):
        """Capy bobs gently while it's thinking, then settles."""
        if not self.icon_lbl or generation != self.generation:
            return
        if not self.busy:
            self.icon_lbl.pack_configure(pady=(0, 0))
            return
        off = (0, 2, 3, 2, 0, -1)[step % 6]
        self.icon_lbl.pack_configure(pady=(max(0, P(off)), max(0, -P(off))))
        self.root.after(120, self._bob, step + 1, generation)

    def _build(self):
        w = self.w = tk.Toplevel(self.root)
        _SCALE[0] = max(1.0, w.winfo_fpixels("1i") / 96.0)
        w.title("Capy Space Ask")
        w.overrideredirect(True)
        skin = self.skin = nativeglass.Surface(w, lambda: nativeglass.saved_theme(ROOT / "config.json"))
        w.attributes("-topmost", True)
        inner = skin.paint(tk.Frame(w), bg="surface")
        inner.pack(fill="both", expand=True)
        top = skin.paint(tk.Frame(inner), bg="surface")
        top.pack(fill="x", padx=P(14), pady=(P(10), P(8)))
        self.icon_lbl = None
        try:
            from PIL import Image, ImageTk
            ico = Image.open(ROOT / "app" / "assets" / "icon-512.png").resize((P(30), P(30)), Image.LANCZOS)
            self._ico = ImageTk.PhotoImage(ico)
            self.icon_lbl = skin.paint(tk.Label(top, image=self._ico), bg="surface")
            self.icon_lbl.pack(side="left", padx=(0, P(10)))
        except Exception:
            pass
        self.entry = skin.entry(top, font=(FONT, 15))
        self.entry.pack(side="left", fill="x", expand=True, ipady=P(4))
        self.chip = skin.button(top, "", self._toggle_shot, font=(FONT, 10), padx=P(10), pady=P(3))
        self.file_label = skin.paint(tk.Label(top, font=(FONT, 10), padx=P(10), pady=P(3)), bg="raised", fg="text")
        self.sep = skin.paint(tk.Frame(inner, height=1), bg="rim")
        self.out = skin.field(tk.Text(inner, font=(FONT, 11), wrap="word", height=1, takefocus=1,
                                      padx=P(16), pady=P(10), cursor="arrow"))
        self.out.bind("<Tab>", lambda e: (e.widget.tk_focusNext().focus_set(), "break")[1])
        self.out.bind("<Shift-Tab>", lambda e: (e.widget.tk_focusPrev().focus_set(), "break")[1])
        skin.paint(self.out, "muted", foreground="muted")
        self.btns = skin.paint(tk.Frame(inner), bg="surface")
        self.list = skin.paint(tk.Frame(inner), bg="surface")
        self.rows: list[tuple] = []
        self.hint = skin.paint(tk.Label(inner, text=ASK_HINT,
                                        font=(FONT, 9), anchor="w"), bg="surface", fg="muted")
        self.hint.pack(fill="x", padx=P(16), pady=(0, P(10)))
        self.entry.bind("<Return>", lambda e: self._enter())
        self.entry.bind("<KeyRelease>", self._typed)
        self.entry.bind("<Down>", lambda e: self._move(1))
        self.entry.bind("<Up>", lambda e: self._move(-1))
        for n in range(1, 10):
            w.bind(f"<Control-Key-{n}>", lambda e, i=n - 1: (self._run(i), "break")[1])
        w.bind("<Escape>", lambda e: self.hide())
        w.bind("<FocusOut>", self._focus_out)
        self.root.after(60, self._pump)
        w.update_idletasks()

    def _place(self):
        self.w.update_idletasks()
        sw, sh = self.w.winfo_screenwidth(), self.w.winfo_screenheight()
        width = min(P(760), int(sw * 0.62))
        self.w.geometry(f"{width}x{self.w.winfo_reqheight()}+{(sw - width) // 2}+{int(sh * 0.16)}")

    def _resize(self):
        self.w.update_idletasks()
        lines = int(self.out.index("end-1c").split(".")[0])
        disp = self.out.count("1.0", "end", "displaylines")
        n = (disp[0] if disp else lines) or 1
        self.out.configure(height=min(18, max(1, n)))
        self.w.update_idletasks()
        g = self.w.geometry().split("+")
        self.w.geometry(f"{g[0].split('x')[0]}x{self.w.winfo_reqheight()}+{g[1]}+{g[2]}")

    def _write_response(self, text, *, replace=False, tag=None):
        self.out.configure(state="normal")
        if replace:
            self.out.delete("1.0", "end")
        self.out.insert("end", text, (tag,) if tag else ())
        self.out.configure(state="disabled")

    def _reset(self):
        self.hint.configure(text=ASK_HINT)
        self.items, self.sel, self.items_for, self.enter_pending = [], 0, None, False
        self._render_items()
        if self.icon_lbl:
            self.icon_lbl.pack_configure(pady=0)
        self.entry.delete(0, "end")
        self._write_response("", replace=True)
        self.out.pack_forget()
        self.sep.pack_forget()
        for b in self.btns.winfo_children():
            b.destroy()
        self.btns.pack_forget()
        self._chip_text()
        if self.file:
            self.entry_placeholder = "Ask about this file…"
        self.hint.pack(fill="x", padx=P(16), pady=(0, P(10)))

    def _chip_text(self):
        self.chip.pack_forget()
        self.file_label.pack_forget()
        if self.file:
            self.file_label.configure(text="📄  " + Path(self.file).name[:40])
            self.file_label.pack(side="right", padx=(P(8), 0))
        elif self.shot:
            self.chip.configure(text=("✓ " if self.use_shot else "") + "Ask about my screen")
            self.skin.button_colors(self.chip, self.use_shot)
            self.chip.pack(side="right", padx=(P(8), 0))

    def _toggle_shot(self):
        if self.file or not self.shot:
            return
        self.use_shot = not self.use_shot
        self._chip_text()
        self.entry.focus_set()

    def hide(self):
        if self.w is not None:
            self.w.withdraw()
        if self.standalone and not self.busy:
            generation = self.generation
            def close_if_hidden():
                if generation == self.generation and not self.w.winfo_viewable():
                    self.root.destroy()
            self.root.after(100, close_if_hidden)

    def _focus_out(self, e):
        def check():
            f = self.w.focus_get() if self.w else None
            if f is None and not self.busy and self.w.winfo_viewable():
                self.hide()
        self.root.after(250, check)

    # ------------------------------------------------------------------ asking
    def send(self, preset: str | None = None):
        q = preset or self.entry.get().strip() or ("Summarize this file." if self.file else "")
        if not q or self.busy:
            return
        self.generation += 1
        # A worker keeps its own reply queue through EOF, even after a reopen.
        self.q = queue.Queue()
        self.last_q, self.busy = q, True
        self.kind, self.extra = "chat", {}
        if preset is None:
            self.entry.delete(0, "end")
        self._bob(0, self.generation)
        self.items = []
        self._render_items()
        self.hint.pack_forget()  # it comes back under the answer
        self.sep.pack(fill="x", padx=P(14))
        self.out.pack(fill="both", expand=True)
        self._write_response("Thinking…", replace=True, tag="muted")
        for b in self.btns.winfo_children():
            b.destroy()
        self._resize()
        body = {"q": q, "events": True, "previous_turn": self.previous_turn}
        self.previous_turn = None
        if self.file:
            body["file"] = self.file
        elif self.use_shot and self.shot:
            body["image"] = self.shot
        threading.Thread(target=self._stream, args=(body, self.q), daemon=True).start()

    def _stream(self, body, replies):
        first = True
        def emit(kind, value=None, detail=None):
            replies.put((kind, value, detail))

        try:
            with _req("/api/quick", body) as r:
                emit("kind", r.headers.get("X-Kind", "chat"), json.loads(r.headers.get("X-Extra") or "{}"))
                if "ndjson" in r.headers.get("Content-Type", ""):
                    for line in r:
                        if replies is not self.q:
                            return
                        event = json.loads(line)
                        if "t" in event:
                            emit("text", event["t"], first)
                            first = False
                        else:
                            emit("metadata", event)
                else:
                    for line in r:
                        if replies is not self.q:
                            return
                        emit("text", line.decode("utf-8"), first)
                        first = False
        except urllib.error.HTTPError as e:
            if e.code == 423:
                emit("locked")
            else:
                emit("text", f"Sorry, that failed ({e.code}).", True)
        except Exception as e:
            emit("text", f"Couldn't reach Capy Space: {e}", True)
        emit("done")

    def _pump(self):
        try:
            while True:
                typed, query, reply = self.lq.get_nowait()
                if typed == self.typed and self._launching():
                    self.items, self.items_for = reply.get("items") or [], query
                    self.sel = 0
                    self._render_items()
                    if self.enter_pending:  # Enter came before the list for the final text: run its top row now
                        self.enter_pending = False
                        self._run(0)
                        continue
                    if reply.get("pending"):  # exchange rates are on their way: ask again in a moment
                        self.root.after(700, self._search_now)
        except queue.Empty:
            pass
        try:
            while True:
                kind, a, b = self.q.get_nowait()
                if kind == "retry" and self.w.winfo_viewable():
                    self.send(a)
                elif kind == "kind":
                    self.kind, self.extra = a, b
                elif kind == "metadata":
                    if "grounding" in a:
                        self.previous_turn = a["grounding"].get("turn")
                        self.extra["grounding"] = a["grounding"]
                    if "model_work" in a:
                        self.extra["model_work"] = a["model_work"]
                elif kind == "text":
                    self._write_response(a.replace("**", ""), replace=b)
                    self.out.see("end")
                    self._resize()
                elif kind == "locked":
                    self._write_response("Your screen history, files and meeting notes are locked. "
                                         "Unlock with Windows Hello to ask about them.", replace=True)
                    self.kind = "locked"
                    self._resize()
                elif kind == "done":
                    self.busy = False
                    self._buttons()
                    if self.standalone and not self.w.winfo_viewable():
                        self.root.destroy()
                        return
        except queue.Empty:
            pass
        self.root.after(60, self._pump)

    # ------------------------------------------------------------------ launcher
    def _launching(self) -> bool:
        """The list shows while nothing is attached and no answer is on screen (then typing is a follow-up)."""
        return (self.w is not None and not self.file and not self.busy
                and not self.out.winfo_ismapped())

    def _typed(self, event):
        if event.keysym in ("Up", "Down", "Return", "Escape", "Tab") or event.state & 0x4 and event.keysym.isdigit():
            return
        if not self._launching():
            return
        if self.pending_search:
            self.root.after_cancel(self.pending_search)
        self.pending_search = self.root.after(30, self._search_now)

    def _search_now(self):
        self.pending_search = None
        if not self._launching():
            return
        self.typed += 1
        typed, query, replies = self.typed, self.entry.get().strip(), self.lq

        def go():
            try:
                with _req("/api/launcher?" + urllib.parse.urlencode({"q": query})) as r:
                    replies.put((typed, query, json.loads(r.read())))
            except Exception:
                replies.put((typed, query, {"items": [{"id": "ask", "kind": "ask", "title": "Ask Capy",
                                                  "subtitle": "", "action": {"type": "ask", "q": query}}]}
                                    if query else {"items": []}))
        threading.Thread(target=go, daemon=True).start()

    def _render_items(self):
        for row in self.rows:
            row[0].destroy()
        self.rows = []
        if not self.items:
            self.list.pack_forget()
            if self.w is not None and not self.out.winfo_ismapped():
                self.hint.configure(text=ASK_HINT)
            self._resize_list()
            return
        place = {"before": self.hint} if self.hint.winfo_manager() == "pack" else {}
        self.list.pack(fill="x", padx=P(8), pady=(0, P(6)), **place)
        for i, it in enumerate(self.items[:9]):
            frame = tk.Frame(self.list, cursor="hand2")
            frame.pack(fill="x")
            icon = tk.Label(frame, text=ICONS.get(it.get("kind"), "•"), font=(FONT, 12), width=2)
            icon.pack(side="left", padx=(P(6), P(4)), pady=P(4))
            key = tk.Label(frame, text=f"Ctrl+{i + 1}", font=(FONT, 9))
            key.pack(side="right", padx=P(8))
            title = tk.Label(frame, text=str(it.get("title", ""))[:90], font=(FONT, 12), anchor="w")
            title.pack(side="left")
            sub = tk.Label(frame, text=str(it.get("subtitle", ""))[:70], font=(FONT, 9), anchor="w")
            sub.pack(side="left", padx=(P(8), 0), fill="x", expand=True)
            for widget in (frame, icon, key, title, sub):
                widget.bind("<Button-1>", lambda e, n=i: self._run(n))
            self.rows.append((frame, icon, key, title, sub))
        self._paint_rows()
        self.hint.configure(text=LAUNCH_HINT)
        self._resize_list()

    def _paint_rows(self):
        for i, (frame, icon, key, title, sub) in enumerate(self.rows):
            bg = "accent" if i == self.sel else "surface"
            fg = "accent_text" if i == self.sel else "text"
            for widget in (frame, icon, title):
                self.skin.paint(widget, bg=bg, **({} if widget is frame else {"fg": fg}))
            for widget in (key, sub):
                self.skin.paint(widget, bg=bg, fg=fg if i == self.sel else "muted")

    def _resize_list(self):
        if self.w is None:
            return
        self.w.update_idletasks()
        g = self.w.geometry().split("+")
        self.w.geometry(f"{g[0].split('x')[0]}x{self.w.winfo_reqheight()}+{g[1]}+{g[2]}")

    def _move(self, step):
        if not self.items or not self._launching():
            return None
        self.sel = (self.sel + step) % min(9, len(self.items))
        self._paint_rows()
        return "break"

    def _enter(self):
        if not self.entry.get().strip() and not self.items:
            return
        if self._launching() and self.entry.get().strip() != self.items_for:
            self.enter_pending = True  # still typing faster than the list: wait for it
            if not self.pending_search:
                self._search_now()
        elif self._launching() and self.items:
            self._run(self.sel)
        else:
            self.send()

    def _run(self, index):
        if not self._launching() or not 0 <= index < min(9, len(self.items)):
            return
        it = self.items[index]
        action = it.get("action") or {}
        kind = action.get("type")
        if kind != "none":
            threading.Thread(target=_post_quietly, args=("/api/launcher/used", {"id": it.get("id", "")}), daemon=True).start()
        if kind == "ask":
            q = action.get("q") or ""
            self.send(None if q == self.entry.get().strip() else q)
        elif kind == "open":
            target = action.get("path") or action.get("url") or ""
            self.hide()
            if target and (action.get("path") or re.match(r"^(ms-settings|https?):", target)):
                try:
                    os.startfile(target)
                except OSError:
                    pass
        elif kind == "copy":
            self.root.clipboard_clear()
            self.root.clipboard_append(str(action.get("text", "")))
            self.hide()
        elif kind == "clip":
            self._paste_clip(action.get("id"))
        elif kind == "snippet":
            self._copy_snippet(str(action.get("trigger", ""))[:64])
        elif kind == "hub":
            view, q = action.get("view"), action.get("q")
            self.hide()
            threading.Thread(target=_open_hub_view, args=(view, q), daemon=True).start()
        elif kind == "tool":
            self.hide()
            tool = re.sub(r"[^a-z0-9-]", "", str(action.get("tool", "")).lower())[:40]
            threading.Thread(target=_run_tool, args=(tool, str(action.get("command", "open"))[:64]), daemon=True).start()

    def _paste_clip(self, cid):
        """Puts a clipboard history item back and pastes it where you were, the way the clipboard picker does."""
        if type(cid) is not int:
            return
        panel = int(self.w.wm_frame(), 16) if self.w is not None else 0
        target = self.target
        try:
            with _req(f"/api/clips/{cid}/copy", {}) as r:
                sequence = json.loads(r.read()).get("sequence")
        except Exception:
            self.hide()
            return
        try:
            import clippicker
            if target is not None:
                clippicker.restore_and_paste(clippicker.Windows(), panel, target, sequence)
        except Exception:
            pass
        self.hide()

    def _copy_snippet(self, trigger):
        """Copies a snippet's text, ready to paste. One that asks for fill-ins or presses keys opens in Snippets."""
        try:
            with _req("/api/snippets/expand", {"trigger": trigger, "picker": True}) as r:
                reply = json.loads(r.read())
        except Exception:
            reply = {}
        if reply.get("status") == "ok":
            self.root.clipboard_clear()
            self.root.clipboard_append(str(reply.get("text", "")))
        self.hide()
        if reply.get("status") != "ok":
            threading.Thread(target=_open_hub_view, args=("snippets", None), daemon=True).start()

    def _button(self, text, cmd, primary=False):
        b = self.skin.button(self.btns, text, cmd, primary=primary,
                             font=(FONT, 10, "bold" if primary else "normal"), padx=P(12), pady=P(5))
        b.pack(side="left", padx=(0, P(6)))

    def _buttons(self):
        self.hint.pack_forget()
        self.btns.pack(fill="x", padx=P(14), pady=(P(2), P(12)))
        if self.kind == "locked":
            self._button("Unlock with Windows Hello", self._unlock, True)
        if self.kind == "settings" and (self.extra or {}).get("uri"):
            self._button("Open Settings page", lambda: (os.startfile(self.extra["uri"]), self.hide()), True)
        if self.kind in ("settings", "files", "recall", "meeting", "chat", "vision", "web"):
            self._button("Open in Capy Space", self._open_hub, False)
        self._button("Copy answer", self._copy)
        data = (self.extra or {}).get("grounding") or {}
        work = (self.extra or {}).get("model_work") or next(iter(reversed(data.get("work") or [])), {})
        label = " · ".join(str(x) for x in (work.get("model"), work.get("device")) if x)
        self.hint.configure(text=(label + " · " if label else "") + "Ask a follow-up, or Esc to close")
        self.hint.pack(fill="x", padx=P(16), pady=(0, P(10)))
        self._resize()

    def _copy(self):
        t = self.out.get("1.0", "end").strip()
        self.root.clipboard_clear()
        self.root.clipboard_append(t)

    def _unlock(self):
        replies, question = self.q, self.last_q
        def go():
            try:
                with _req("/api/unlock", {}) as r:
                    ok = json.loads(r.read()).get("unlocked")
            except Exception:
                ok = False
            if ok:
                replies.put(("retry", question, None))
        threading.Thread(target=go, daemon=True).start()

    def _open_hub(self):
        q = self.last_q
        self.hide()

        def go():
            try:
                with _req("/api/hub/inject", {"text": q}):
                    pass
                import hubwin
                hubwin.show_hub(_cfg())
            except Exception:
                pass
        threading.Thread(target=go, daemon=True).start()


def _capture_target():
    """The window and text box in front before the bar opens, so a clipboard item can be pasted back into it."""
    try:
        import clippicker
        return clippicker.Windows().capture()
    except Exception:
        return None


def _post_quietly(path, body):
    try:
        with _req(path, body):
            pass
    except Exception:
        pass


def _run_tool(tool, command):
    """A Toolbox command, run the way its shortcut would (toolbox.open_tool); a tool with a hub page opens it."""
    try:
        with _req(f"/api/toolbox/{tool}/open", {"action": command}) as r:
            page = json.loads(r.read()).get("page")
    except Exception:
        return
    if page:
        _open_hub_view(page, None)


def _open_hub_view(view, q):
    try:
        if q:
            with _req("/api/hub/inject", {"text": q}):
                pass
        import hubwin
        hubwin.show_hub(_cfg(), view or "home")
    except Exception:
        pass


# ---------------------------------------------------------------------- right-click actions (standalone)
PROMPTS = {"summarize": "Summarize this file in a few bullet points: what it is, the key points, important dates, "
                        "amounts or numbers, and anything I need to do.",
           "ask": None}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["summarize", "ask", "similar", "bar"])
    ap.add_argument("path", nargs="?")
    a = ap.parse_args()
    if a.action == "similar":
        with _req("/api/hub/inject", {"nav": "similar", "path": a.path}):
            pass
        import hubwin
        hubwin.show_hub(_cfg(), "home")
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    root = tk.Tk()
    root.withdraw()
    bar = MiniBar(root, standalone=True)
    bar.show(file=a.path if a.action != "bar" else None, ask=PROMPTS.get(a.action))
    root.mainloop()


if __name__ == "__main__":
    main()
