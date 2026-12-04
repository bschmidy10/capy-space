"""Capy Space Click to Do - press a hotkey, pick text or a region on screen, act on it with the local NPU model.

Ctrl+Alt+Q (configurable as "clicktodo_hotkey" in config.json):
  * the screen under the mouse is frozen and dimmed; text blocks found by Windows OCR light up on hover
  * click a block, or drag a rectangle, to select
  * an action panel offers Copy, Summarize, Explain, Rewrite, Translate, Ask, Add to calendar,
    Open link / Email, Search Capy Space, Copy or Save image
LLM actions stream from the local GenieX NPU server; nothing leaves this PC (except "Search the web").
"""
from __future__ import annotations

import hubipc
import shieldlocal
import shieldpolicy

import asyncio
import ctypes
import ctypes.wintypes as wt
import io
import json
import logging
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from tkinter import filedialog

sys.path.insert(0, os.path.dirname(__file__))
import myrecall as mr  # noqa: E402  (shares config, DPI awareness, LLM autostart)
import nativeglass
import hubwin  # noqa: E402  (Copilot key + hub window)

import mss  # noqa: E402
from PIL import Image, ImageEnhance, ImageTk  # noqa: E402

log = logging.getLogger("clicktodo")
user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

SELECTION_OUTLINE, SELECTION_TEXT = "#7aa2ff", "#e7e9ee"
FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI Semibold", 10)
MONO = ("Cascadia Mono", 9)

MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}


# --------------------------------------------------------------------------- hotkey thread


HOTKEY_STATUS = mr.DATA / "hotkey_failures.json"
_hk_lock = threading.Lock()


def _record_hotkey_failure(spec: str):
    """Shared with the hub UI so it can say which shortcut is taken by another app."""
    with _hk_lock:
        try:
            cur = json.loads(HOTKEY_STATUS.read_text()) if HOTKEY_STATUS.exists() else []
        except Exception:
            cur = []
        if spec not in cur:
            HOTKEY_STATUS.write_text(json.dumps(cur + [spec]))


def hotkey_thread(spec: str, q: queue.Queue, event: str = "hotkey"):
    parts = [p.strip().lower() for p in spec.split("+")]
    mods = 0x4000  # MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in MODS:
            mods |= MODS[p]
        elif len(p) == 1:
            vk = ord(p.upper())
        elif p.startswith("f") and p[1:].isdigit():
            vk = 0x6F + int(p[1:])
        elif p == "space":
            vk = 0x20
    if not user32.RegisterHotKey(None, 1, mods, vk):
        q.put(("error", f"Could not register hotkey {spec} - another app may be using it."))
        _record_hotkey_failure(spec)
        return
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == 0x0312:  # WM_HOTKEY
            q.put((event, None))


# --------------------------------------------------------------------------- OCR with boxes


async def _ocr_lines(img: Image.Image):
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    eng = OcrEngine.try_create_from_user_profile_languages()
    r, g, b = img.convert("RGB").split()
    bgra = Image.merge("RGBA", (b, g, r, Image.new("L", img.size, 255))).tobytes()
    w = DataWriter()
    w.write_bytes(bgra)
    sb = SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.BGRA8, img.width, img.height,
                                                BitmapAlphaMode.PREMULTIPLIED)
    res = await eng.recognize_async(sb)
    lines = []
    for ln in res.lines:
        words = []
        for wd in ln.words:
            rc = wd.bounding_rect
            words.append({"t": wd.text, "x": rc.x, "y": rc.y, "w": rc.width, "h": rc.height})
        if words:
            x0 = min(w["x"] for w in words); y0 = min(w["y"] for w in words)
            x1 = max(w["x"] + w["w"] for w in words); y1 = max(w["y"] + w["h"] for w in words)
            lines.append({"text": ln.text, "words": words, "box": (x0, y0, x1, y1)})
    return lines


def ocr_lines(img):
    import nativevision
    rows = nativevision.lines(img)
    if rows is not None:
        return nativevision.selection_lines(rows)
    return asyncio.run(_ocr_lines(img))


def group_blocks(lines):
    """Merge OCR lines into paragraph-like blocks (close vertically, overlapping horizontally)."""
    blocks = []
    for ln in sorted(lines, key=lambda l: (l["box"][1], l["box"][0])):
        x0, y0, x1, y1 = ln["box"]
        h = y1 - y0
        for b in reversed(blocks[-6:]):
            bx0, by0, bx1, by1 = b["box"]
            gap = y0 - by1
            overlap = min(x1, bx1) - max(x0, bx0)
            if -h * 0.3 < gap < h * 0.9 and (overlap > 0 or abs(x0 - bx0) < h * 2):
                b["lines"].append(ln)
                b["box"] = (min(bx0, x0), min(by0, y0), max(bx1, x1), max(by1, y1))
                break
        else:
            blocks.append({"lines": [ln], "box": (x0, y0, x1, y1)})
    for b in blocks:
        b["text"] = "\n".join(l["text"] for l in b["lines"])
    return blocks


def text_in_rect(lines, rect):
    x0, y0, x1, y1 = rect
    out = []
    for ln in lines:
        ws = [w["t"] for w in ln["words"] if x0 <= w["x"] + w["w"] / 2 <= x1 and y0 <= w["y"] + w["h"] / 2 <= y1]
        if ws:
            out.append(" ".join(ws))
    return "\n".join(out)


# --------------------------------------------------------------------------- clipboard image


def copy_image(img: Image.Image):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "BMP")
    data = buf.getvalue()[14:]  # strip BITMAPFILEHEADER -> CF_DIB
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
    h = kernel32.GlobalAlloc(0x0002, len(data))
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)
    shieldpolicy.require_unprotected()
    if user32.OpenClipboard(None):
        user32.EmptyClipboard()
        user32.SetClipboardData(8, h)
        user32.CloseClipboard()


# --------------------------------------------------------------------------- LLM


PROMPTS = {
    "Summarize": "Summarize the following text in 3-5 short bullet points. Output only the bullets.",
    "Explain": "Explain the following text in plain, simple language for a non-expert. Be concise.",
    "Rewrite: more formal": "Rewrite the following text to be more formal and professional. Output only the rewritten text.",
    "Rewrite: more casual": "Rewrite the following text to be more casual and friendly. Output only the rewritten text.",
    "Rewrite: shorter": "Rewrite the following text to be about half as long, keeping the key points. Output only the rewritten text.",
    "Rewrite: fix grammar": "Fix spelling and grammar in the following text without changing its meaning. Output only the corrected text.",
}
LANGS = ["English", "Spanish", "French", "German", "Italian", "Portuguese", "Japanese", "Chinese", "Korean"]


def _data_url(img: Image.Image, max_side=1024) -> str:
    import base64
    im = img.convert("RGB")
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def stream_llm(cfg, system: str, user: str, out: queue.Queue, max_tokens=700, image: Image.Image | None = None):
    try:
        err = mr.ensure_llm(cfg)
        if err:
            out.put(("err", err))
            return
        system += " Write plain text only: no Markdown, no asterisks, no headings."
        content = user if image is None else [{"type": "text", "text": user},
                                             {"type": "image_url", "image_url": {"url": _data_url(image)}}]
        body = json.dumps({"model": cfg["llm_model"], "stream": True, "max_tokens": max_tokens, "temperature": 0.3,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}).encode()
        req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
        with shieldlocal.open_model(req, timeout=300) as r:
            for raw in r:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    delta = json.loads(payload)["choices"][0].get("delta", {}).get("content")
                except Exception:
                    continue
                if delta:
                    out.put(("tok", delta))
        out.put(("done", None))
    except Exception as e:
        out.put(("err", f"LLM error: {e}"))


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def resolve_dates(text: str, now: datetime | None = None) -> str:
    """Rewrite 'today', 'tomorrow', '(this|next) <weekday>' into explicit dates the model can copy."""
    now = now or datetime.now()

    def wd(m):
        target = [w[:3] for w in WEEKDAYS].index(m.group(2).lower()[:3])
        ahead = (target - now.weekday()) % 7 or 7  # always a future day
        d = now + timedelta(days=ahead)
        return f"{d:%A %Y-%m-%d}"

    text = re.sub(r"\btoday\b", f"{now:%A %Y-%m-%d}", text, flags=re.I)
    text = re.sub(r"\btomorrow\b", f"{now + timedelta(days=1):%A %Y-%m-%d}", text, flags=re.I)
    # leave weekdays alone when an explicit date follows (e.g. "Friday Dec 4")
    return re.sub(r"\b(next |this |on )?(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b"
                  r"(?!,?\s+(?:\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))", wd, text, flags=re.I)


def calendar_prompt() -> str:
    """Small models can't do date math, so hand them a lookup table of the coming days."""
    now = datetime.now()
    days = "\n".join(
        f"- {(now + timedelta(days=i)):%A %Y-%m-%d}" + (" (today)" if i == 0 else " (tomorrow)" if i == 1 else "")
        for i in range(15))
    return ("Extract one calendar event from the text. Current time: " + now.strftime("%A %Y-%m-%d %H:%M") + ".\n"
            "Use this table to turn weekday names into dates. 'This <weekday>' or just '<weekday>' means the first "
            "matching day after today; 'next <weekday>' means the same unless that day is tomorrow.\n" + days + "\n"
            'Reply with ONLY a JSON object: {"title": str, "start": "YYYY-MM-DDTHH:MM", '
            '"end": "YYYY-MM-DDTHH:MM" or null, "location": str or null, "notes": str or null}.')


def make_ics(ev: dict) -> str:
    def ts(s):
        return datetime.fromisoformat(s).strftime("%Y%m%dT%H%M%S")
    start = ev.get("start") or datetime.now().replace(minute=0, second=0, microsecond=0).isoformat()
    end = ev.get("end") or (datetime.fromisoformat(start) + timedelta(hours=1)).isoformat()
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MyRecall//Click to Do//EN", "BEGIN:VEVENT",
        f"UID:{int(time.time() * 1000)}@myrecall", f"DTSTAMP:{datetime.now().strftime('%Y%m%dT%H%M%S')}",
        f"DTSTART:{ts(start)}", f"DTEND:{ts(end)}", f"SUMMARY:{esc(ev.get('title') or 'Event')}",
        f"LOCATION:{esc(ev.get('location'))}", f"DESCRIPTION:{esc(ev.get('notes'))}", "END:VEVENT", "END:VCALENDAR", ""])


# --------------------------------------------------------------------------- UI


class Overlay:
    def __init__(self, app, img: Image.Image, mon: dict):
        self.app, self.img, self.mon = app, img, mon
        self.lines, self.blocks = [], []
        self.sel = None
        self.drag0 = None
        self.panel = None
        self.top = tk.Toplevel(app.root)
        self.top.title("Capy Space Click to Do")  # "Capy Space" keeps the capture loop from recording this overlay
        self.top.overrideredirect(True)
        self.top.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
        self.top.attributes("-topmost", True)
        self.cv = tk.Canvas(self.top, highlightthickness=0, bd=0, cursor="crosshair", bg="black")
        self.cv.pack(fill="both", expand=True)
        self.dim_tk = ImageTk.PhotoImage(ImageEnhance.Brightness(img).enhance(0.45))
        self.cv.create_image(0, 0, image=self.dim_tk, anchor="nw")
        self.crop_tk = None
        self.crop_id = self.cv.create_image(0, 0, anchor="nw")
        self.rect_id = self.cv.create_rectangle(0, 0, 0, 0, outline=SELECTION_OUTLINE, width=3, state="hidden")
        self.hint = self.cv.create_text(mon["width"] // 2, 40, fill=SELECTION_TEXT, font=("Segoe UI Semibold", 14),
                                        text="Reading the screen…")
        self.cv.bind("<Motion>", self.on_move)
        self.cv.bind("<ButtonPress-1>", self.on_down)
        self.cv.bind("<B1-Motion>", self.on_drag)
        self.cv.bind("<ButtonRelease-1>", self.on_up)
        self.top.bind("<Escape>", lambda e: self.close())
        self.top.focus_force()
        self.top.after(30, self.run_ocr)
        self._last_draw = 0

    def run_ocr(self):
        try:
            self.lines = ocr_lines(self.img)
            self.blocks = group_blocks(self.lines)
            msg = (f"Click a highlighted block, or drag to select an area  ·  Esc to cancel"
                   if self.blocks else "No text found - drag to select an area  ·  Esc to cancel")
        except Exception as e:
            log.exception("ocr")
            msg = f"OCR failed ({e}) - drag to select an area  ·  Esc to cancel"
        self.cv.itemconfigure(self.hint, text=msg)

    def show(self, box, final=False):
        now = time.time()
        if not final and now - self._last_draw < 0.03:
            return
        self._last_draw = now
        x0, y0, x1, y1 = [int(v) for v in box]
        x0, y0 = max(0, x0 - 4), max(0, y0 - 4)
        x1, y1 = min(self.img.width, x1 + 4), min(self.img.height, y1 + 4)
        if x1 - x0 < 2 or y1 - y0 < 2:
            return
        self.crop_tk = ImageTk.PhotoImage(self.img.crop((x0, y0, x1, y1)))
        self.cv.itemconfigure(self.crop_id, image=self.crop_tk)
        self.cv.coords(self.crop_id, x0, y0)
        self.cv.coords(self.rect_id, x0, y0, x1, y1)
        self.cv.itemconfigure(self.rect_id, state="normal")

    def block_at(self, x, y):
        for b in self.blocks:
            x0, y0, x1, y1 = b["box"]
            if x0 - 4 <= x <= x1 + 4 and y0 - 4 <= y <= y1 + 4:
                return b
        return None

    def on_move(self, e):
        if self.panel:
            return
        b = self.block_at(e.x, e.y)
        if b:
            self.show(b["box"])
        else:
            self.cv.itemconfigure(self.rect_id, state="hidden")
            self.cv.itemconfigure(self.crop_id, image="")

    def on_down(self, e):
        if self.panel:
            self.panel.destroy()
            self.panel = None
        self.drag0 = (e.x, e.y)

    def on_drag(self, e):
        x0, y0 = self.drag0
        self.show((min(x0, e.x), min(y0, e.y), max(x0, e.x), max(y0, e.y)))

    def on_up(self, e):
        x0, y0 = self.drag0
        if abs(e.x - x0) < 6 and abs(e.y - y0) < 6:  # a click
            b = self.block_at(e.x, e.y)
            if not b:
                return
            box, text = b["box"], b["text"]
        else:
            box = (min(x0, e.x), min(y0, e.y), max(x0, e.x), max(y0, e.y))
            text = text_in_rect(self.lines, box)
        self.show(box, final=True)
        self.sel = box
        self.open_panel(box, text)

    def open_panel(self, box, text):
        crop = self.img.crop(tuple(int(v) for v in box))
        self.panel = ActionPanel(self, box, text, crop)

    def close(self):
        if self.panel:
            self.panel.destroy()
        self.top.destroy()
        self.app.overlay = None


class ActionPanel:
    W = 560

    def __init__(self, ov: Overlay, box, text: str, crop: Image.Image):
        self.ov, self.cfg, self.crop = ov, ov.app.cfg, crop
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        f = self.frame = tk.Frame(ov.top)
        skin = self.skin = nativeglass.Surface(f, lambda: nativeglass.saved_theme(mr.CONFIG_PATH), floating=False)
        hdr = skin.paint(tk.Frame(f), bg="surface")
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        skin.paint(tk.Label(hdr, text="Click to Do", font=("Segoe UI Semibold", 11)),
                   bg="surface", fg="text").pack(side="left")
        skin.paint(tk.Label(hdr, text="  ·  on-device", font=FONT), bg="surface", fg="muted").pack(side="left")
        skin.button(hdr, "✕", ov.close, font=FONT).pack(side="right")

        def btn(parent, label, command, accent=False):
            return skin.button(parent, label, command, primary=accent, font=FONT, padx=10, pady=5)

        self.src = skin.field(tk.Text(f, height=5, width=56, wrap="word", font=FONT, padx=8, pady=6))
        self.src.insert("1.0", text or "")
        self.src.pack(fill="x", padx=12, pady=4)

        row1 = skin.paint(tk.Frame(f), bg="surface"); row1.pack(fill="x", padx=12, pady=(6, 2))
        row2 = skin.paint(tk.Frame(f), bg="surface"); row2.pack(fill="x", padx=12, pady=2)
        for t, c in (("Copy text", self.copy_text), ("Summarize", lambda: self.run("Summarize")),
                     ("Explain", lambda: self.run("Explain")), ("Rewrite ▾", self.rewrite_menu),
                     ("Translate ▾", self.translate_menu)):
            btn(row1, t, c).pack(side="left", padx=(0, 6))
        for t, c in (("Add to calendar", self.calendar), ("Search Capy Space", self.search_recall),
                     ("Search web", self.search_web)):
            btn(row2, t, c).pack(side="left", padx=(0, 6))
        row2b = skin.paint(tk.Frame(f), bg="surface"); row2b.pack(fill="x", padx=12, pady=2)
        for t, c in (("Describe image", self.describe), ("Copy image", self.copy_img), ("Save image", self.save_img)):
            btn(row2b, t, c).pack(side="left", padx=(0, 6))

        ents = self.entities(text or "")
        if ents:
            row3 = skin.paint(tk.Frame(f), bg="surface"); row3.pack(fill="x", padx=12, pady=2)
            for label, fn in ents[:4]:
                btn(row3, label, fn).pack(side="left", padx=(0, 6))

        askrow = skin.paint(tk.Frame(f), bg="surface"); askrow.pack(fill="x", padx=12, pady=(8, 4))
        self.ask_var = tk.StringVar()
        e = skin.entry(askrow, textvariable=self.ask_var, font=FONT)
        e.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 6))
        e.insert(0, "")
        e.bind("<Return>", lambda ev: self.ask())
        btn(askrow, "Ask", self.ask, accent=True).pack(side="left")

        self.out = skin.field(tk.Text(f, height=9, width=56, wrap="word", font=FONT, padx=8, pady=6))
        self.out.pack(fill="both", expand=True, padx=12, pady=4)
        foot = skin.paint(tk.Frame(f), bg="surface"); foot.pack(fill="x", padx=12, pady=(2, 10))
        self.status = skin.paint(tk.Label(foot, text="Pick an action. AI actions run on the NPU.", font=FONT),
                                 bg="surface", fg="muted")
        self.status.pack(side="left")
        btn(foot, "Copy result", self.copy_result).pack(side="right")

        # position next to the selection, inside the monitor
        mw, mh = ov.mon["width"], ov.mon["height"]
        f.update_idletasks()
        # Keep the title and actions reachable on short, high-DPI displays.
        for field in (self.out, self.src):
            while f.winfo_reqheight() > mh - 16 and int(field.cget("height")) > 2:
                field.configure(height=int(field.cget("height")) - 1)
                f.update_idletasks()
        pw, ph = f.winfo_reqwidth(), f.winfo_reqheight()
        x0, y0, x1, y1 = box
        x = x1 + 16 if x1 + 16 + pw < mw else max(8, x0 - 16 - pw)
        y = max(0, min(max(8, y0), mh - ph - 8))
        f.place(x=x, y=y)
        e.focus_set()
        self.poll()

    # ---- helpers
    def text(self) -> str:
        return self.src.get("1.0", "end").strip()

    def handoff_allowed(self):
        if shieldpolicy.enabled():
            self.status.configure(text="Capy Shield blocks sharing this selection with another app.")
            return False
        return True

    def open_entity(self, url):
        if self.handoff_allowed():
            __import__("capyplatform").open_path(url)

    def clip(self, s: str, msg: str):
        if not self.handoff_allowed():
            return
        r = self.ov.app.root
        r.clipboard_clear(); r.clipboard_append(s); r.update()
        self.status.configure(text=msg)

    def entities(self, t: str):
        out = []
        for u in dict.fromkeys(re.findall(r"(?:https?://|www\.)[^\s<>\"')]+", t)):
            url = u if u.startswith("http") else "https://" + u
            out.append((f"Open {urllib.parse.urlparse(url).netloc[:28]}", lambda url=url: self.open_entity(url)))
        for m in dict.fromkeys(re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", t)):
            out.append((f"Email {m[:28]}", lambda m=m: self.open_entity(f"mailto:{m}")))
        return out

    # ---- actions
    def copy_text(self):
        self.clip(self.text(), "Text copied.")

    def copy_result(self):
        self.clip(self.out.get("1.0", "end").strip(), "Result copied.")

    def copy_img(self):
        if not self.handoff_allowed():
            return
        copy_image(self.crop)
        self.status.configure(text="Image copied.")

    def save_img(self):
        p = filedialog.asksaveasfilename(parent=self.ov.top, defaultextension=".png", filetypes=[("PNG", "*.png")],
                                         initialfile=f"clip-{datetime.now():%Y%m%d-%H%M%S}.png")
        if p:
            try:
                shieldpolicy.require_local_path(p)
            except PermissionError as exc:
                self.status.configure(text=str(exc))
                return
            self.crop.save(p)
            self.status.configure(text=f"Saved {os.path.basename(p)}")

    def search_web(self):
        if not self.handoff_allowed():
            return
        webbrowser.open("https://www.bing.com/search?q=" + urllib.parse.quote(self.text()[:300]))
        self.ov.close()

    def search_recall(self):
        if not self.handoff_allowed():
            return
        tok = (mr.DATA / "token.txt").read_text().strip()
        q = " ".join(self.text().split())[:200]
        webbrowser.open(f"http://127.0.0.1:{self.cfg['web_port']}/?t={tok}&q={urllib.parse.quote(q)}")
        self.ov.close()

    def popup(self, items, cmd):
        m = self.skin.menu(self.frame, font=FONT)
        for it in items:
            m.add_command(label=it, command=lambda it=it: cmd(it))
        m.tk_popup(self.ov.top.winfo_pointerx(), self.ov.top.winfo_pointery())

    def rewrite_menu(self):
        self.popup(["more formal", "more casual", "shorter", "fix grammar"], lambda s: self.run(f"Rewrite: {s}"))

    def translate_menu(self):
        self.popup(LANGS, lambda lang: self.llm(f"Translate the following text into {lang}. Output only the translation.",
                                                self.text(), f"Translating to {lang}…"))

    def run(self, name):
        self.llm(PROMPTS[name], self.text(), f"{name}…")

    def ask(self):
        q = self.ask_var.get().strip()
        if q:  # the model sees the selected area itself, plus the text OCR read from it
            self.llm("Answer the user's question about the part of their screen they selected (shown as an image). "
                     "Be concise.", f"Text read from the selection (may be empty):\n\"\"\"\n{self.text()}\n\"\"\"\n\n"
                     f"Question: {q}", "Looking at your selection…", image=self.crop, need_text=False)

    def describe(self):
        self.llm("Describe what is shown in the image clearly and concisely: the main subject, notable details, and "
                 "any visible text. Two to four sentences.", "Describe this.", "Looking at the image…",
                 image=self.crop, need_text=False)

    def calendar(self):
        if not self.handoff_allowed():
            return
        self._cal = True
        self.llm(calendar_prompt(), resolve_dates(self.text()), "Reading the event details…", max_tokens=200)

    def llm(self, system, user, msg, max_tokens=700, image=None, need_text=True):
        if self.busy:
            return
        if need_text and not user.strip():
            self.status.configure(text="No text selected - edit the box above or select again.")
            return
        self.busy = True
        self._t0 = time.time()
        self._n = 0
        self.out.delete("1.0", "end")
        self.status.configure(text=msg + " (first use loads the NPU model, ~15 s)")
        threading.Thread(target=stream_llm, args=(self.cfg, system, user, self.q, max_tokens, image), daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, v = self.q.get_nowait()
                if kind == "tok":
                    self.out.insert("end", v)
                    self.out.see("end")
                    self._n += 1
                elif kind == "done":
                    self.busy = False
                    txt = self.out.get("1.0", "end-1c")
                    clean = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), txt)
                    clean = re.sub(r"(?m)^#{1,6}\s+|^\s*\*\s+", lambda m: "" if "#" in m.group(0) else "• ", clean)
                    if clean != txt:
                        self.out.delete("1.0", "end")
                        self.out.insert("1.0", clean)
                    dt = time.time() - self._t0
                    self.status.configure(text=f"Done in {dt:.1f}s on the NPU.")
                    if getattr(self, "_cal", False):
                        self._cal = False
                        self.finish_calendar()
                elif kind == "err":
                    self.busy = False
                    self._cal = False
                    self.status.configure(text=v)
        except queue.Empty:
            pass
        if self.frame.winfo_exists():
            self.frame.after(50, self.poll)

    def finish_calendar(self):
        if not self.handoff_allowed():
            return
        raw = self.out.get("1.0", "end")
        m = re.search(r"\{.*\}", raw, re.S)
        try:
            ev = json.loads(m.group(0))
            path = os.path.join(tempfile.gettempdir(), f"myrecall-event-{int(time.time())}.ics")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(make_ics(ev))
            shieldpolicy.require_unprotected()
            __import__("capyplatform").open_path(path)  # opens in your calendar app so you can review before saving
            self.status.configure(text=f"Opened “{ev.get('title')}” in your calendar app - review and save it there.")
        except Exception as e:
            self.status.configure(text=f"Couldn't read an event from that text ({e}).")

    def destroy(self):
        self.frame.destroy()


class App:
    def __init__(self):
        self.cfg = mr.load_config()
        self.root = tk.Tk()
        self.root.withdraw()
        self.q: queue.Queue = queue.Queue()
        self.overlay = None
        threading.Thread(target=hotkey_thread, args=(self.cfg.get("clicktodo_hotkey", "ctrl+alt+q"), self.q),
                         daemon=True).start()
        if self.cfg.get("fileindex"):
            threading.Thread(target=hotkey_thread, args=(self.cfg.get("files_hotkey", "ctrl+alt+f"), self.q, "files"),
                             daemon=True).start()
        if self.cfg.get("minibar_hotkey"):
            threading.Thread(target=hotkey_thread, args=(self.cfg["minibar_hotkey"], self.q, "minibar"), daemon=True).start()
        import minibar
        self.minibar = minibar.MiniBar(self.root)
        hub = (self.cfg.get("hub_hotkey") or "copilot").lower()
        if hub == "copilot":
            threading.Thread(target=hubwin.copilot_key_thread, args=(self.q, "hub"),
                             kwargs={"on_down": hubwin.overlay_prep, "on_tap": lambda: hubwin.toggle_hub(self.cfg)},
                             daemon=True).start()
        else:
            threading.Thread(target=hotkey_thread, args=(hub, self.q, "hub"), daemon=True).start()
        self.root.after(100, self.poll)

    def poll(self):
        try:
            while True:
                kind, v = self.q.get_nowait()
                if kind == "hotkey" and not self.overlay:
                    self.trigger()
                elif kind == "remote-clicktodo" and not self.overlay:
                    hubwin.hide_hub()  # started from the hub: get it out of the way first
                    self.root.after(450, self.trigger)
                elif kind == "hub":
                    threading.Thread(target=hubwin.toggle_hub, args=(self.cfg,), daemon=True).start()
                elif kind == "toggle-active-mode":
                    threading.Thread(target=self.toggle_active_mode, daemon=True).start()
                elif kind == "mode-feedback":
                    self._pill(v)
                    self._pill_hide(1500)
                elif kind == "minibar":
                    if self.minibar.w is not None and self.minibar.w.winfo_viewable():
                        self.minibar.hide()  # same shortcut again closes it
                    else:
                        self.minibar.show()
                elif kind == "files":
                    threading.Thread(target=hubwin.toggle_hub, args=(self.cfg, "files"), daemon=True).start()
                elif kind == "callprompt":
                    self.call_prompt(v)
                elif kind == "callprompt-close" and getattr(self, "cp", None) is v:
                    v.destroy()
                    self.cp = None
                elif kind == "error":
                    log.error(v)
        except queue.Empty:
            pass
        self.root.after(80, self.poll)

    # ---- local hub commands and transient feedback
    def _api(self, path, body=None):
        tok = (mr.DATA / "token.txt").read_text().strip()
        port = int(self.cfg["web_port"])
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                     json.dumps(body).encode() if body is not None else None,
                                     {"Content-Type": "application/json", "X-MyRecall-Token": tok, "X-MyRecall": "1"})
        with hubipc.open_request(req, timeout=120) as response:
            return json.loads(response.read())

    def _pill(self, text):
        if getattr(self, "pill", None) is None:
            p = self.pill = tk.Toplevel(self.root)
            p.title("Capy Space Status")
            p.overrideredirect(True)
            p.attributes("-topmost", True)
            skin = nativeglass.Surface(p, lambda: nativeglass.saved_theme(mr.CONFIG_PATH))
            self.pill_lbl = skin.paint(tk.Label(p, font=("Segoe UI Semibold", 13), padx=22, pady=12),
                                       bg="surface", fg="text")
            self.pill_lbl.pack()
        if getattr(self, "_pill_timer", None) is not None:
            self.root.after_cancel(self._pill_timer)
            self._pill_timer = None
        self.pill_lbl.configure(text=text)
        self.pill.update_idletasks()
        sw, sh = self.pill.winfo_screenwidth(), self.pill.winfo_screenheight()
        w, h = self.pill.winfo_reqwidth(), self.pill.winfo_reqheight()
        self.pill.geometry(f"+{(sw - w) // 2}+{sh - h - 140}")
        self.pill.deiconify()

    def _pill_hide(self, delay=0):
        if getattr(self, "pill", None) is not None:
            self._pill_timer = self.root.after(delay, self.pill.withdraw)

    def toggle_active_mode(self):
        try:
            result = self._api("/api/active-overlay/toggle-mode", {})
            if result["enabled"] and hubwin.is_hub_foreground():
                hubwin.hide_hub()
            message = "Active Overlay on" if result["enabled"] else "Active Overlay off"
        except urllib.error.HTTPError as exc:
            message = "Unlock Capy Space to switch modes" if exc.code == 423 else "Couldn’t switch overlay mode"
            log.warning("Active Overlay shortcut: HTTP %s", exc.code)
        except (OSError, ValueError, KeyError) as exc:
            message = "Couldn’t switch overlay mode"
            log.warning("Active Overlay shortcut: %s", exc)
        self.q.put(("mode-feedback", message))

    # ---- "Take meeting notes?" when a call app starts using the microphone
    def call_prompt(self, app_name: str):
        old = getattr(self, "cp", None)
        if old is not None:
            old.destroy()
        w = self.cp = tk.Toplevel(self.root)
        w.title("Capy Space Meeting notes")
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        skin = nativeglass.Surface(w, lambda: nativeglass.saved_theme(mr.CONFIG_PATH))
        title = tk.Label(w, text=f"📝  {app_name} is using your microphone", font=("Segoe UI Semibold", 12), anchor="w")
        skin.paint(title, bg="surface", fg="text").pack(fill="x", padx=18, pady=(14, 2))
        body = tk.Label(w, text="Take meeting notes? Transcribed and summarised on this PC - nothing leaves it.\n"
                        "Notes stop by themselves when the call ends.", font=("Segoe UI", 10), justify="left", anchor="w")
        skin.paint(body, bg="surface", fg="muted").pack(fill="x", padx=18)
        row = skin.paint(tk.Frame(w), bg="surface")
        row.pack(fill="x", padx=14, pady=(12, 14))

        def answer(choice):
            w.destroy()
            self.cp = None
            if choice == "take":
                self._pill(f"📝  Taking notes for your {app_name} call")
                self._pill_hide(3500)
            threading.Thread(target=lambda: self._safe(self._api, "/api/meetings/call", {"app": app_name, "choice": choice}),
                             daemon=True).start()

        def btn(text, choice, primary=False):
            b = skin.button(row, text, lambda: answer(choice), primary=primary,
                            font=("Segoe UI Semibold" if primary else "Segoe UI", 10), padx=14, pady=6)
            b.pack(side="left", padx=4)

        btn("Take notes", "take", True)
        btn("Not now", "later")
        btn(f"Never for {app_name}", "never")
        w.update_idletasks()
        wa = wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(wa), 0)  # SPI_GETWORKAREA (above the taskbar)
        ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
        w.geometry(f"+{wa.right - ww - 18}+{wa.bottom - wh - 18}")
        w.deiconify()

        def expire():
            if getattr(self, "cp", None) is w:
                w.destroy()
                self.cp = None
        self.root.after(75_000, expire)  # unanswered: just go away (Capy Space won't ask again during this call)

        def still_wanted():  # the call ended, or notes were started from the tray/hub: close the offer
            while getattr(self, "cp", None) is w:
                time.sleep(3)
                s = self._safe(self._api, "/api/meetings/status")
                if s is not None and (s.get("recording") or (s.get("call") or {}).get("prompt", {}) is None
                                      or ((s.get("call") or {}).get("prompt") or {}).get("app") != app_name):
                    self.q.put(("callprompt-close", w))
                    return
        threading.Thread(target=still_wanted, daemon=True).start()

    def _safe(self, fn, *a):
        try:
            return fn(*a)
        except Exception as e:
            log.warning("voice: %s", e)
            return None

    def trigger(self):
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        with mss.MSS() as s:
            mon = next((m for m in s.monitors[1:] if m["left"] <= pt.x < m["left"] + m["width"]
                        and m["top"] <= pt.y < m["top"] + m["height"]), s.monitors[1])
            shot = s.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        self.overlay = Overlay(self, img, mon)


def main():
    shieldpolicy.install()
    mr.DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=mr.DATA / "clicktodo.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 18201))  # single instance + local command channel for the hub
    except OSError:
        return
    lock.listen(4)
    HOTKEY_STATUS.unlink(missing_ok=True)  # fresh registration results for this run
    app = App()
    if len(sys.argv) > 1 and sys.argv[1] == "--now":  # open the overlay immediately (for testing)
        app.root.after(300, app.trigger)

    def control():
        while True:
            conn, _ = lock.accept()
            with conn:
                cmd = conn.recv(64).decode(errors="ignore").strip()
            if cmd == "clicktodo":
                app.q.put(("remote-clicktodo", None))
            elif cmd == "hub":
                app.q.put(("hub", None))
            elif cmd.startswith("callprompt "):  # Capy Space saw a call app take the mic
                name = re.sub(r"[^\w .+-]", "", cmd[11:])[:40]
                if name:
                    app.q.put(("callprompt", name))

    threading.Thread(target=control, daemon=True).start()
    log.info("Click to Do ready (hotkey %s, hub %s)", app.cfg.get("clicktodo_hotkey", "ctrl+alt+q"),
             app.cfg.get("hub_hotkey", "copilot"))
    app.root.mainloop()


if __name__ == "__main__":
    main()
