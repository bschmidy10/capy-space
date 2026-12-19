"""Capy Screenshot on Windows: the capture overlay, editor, pinned shots and scrolling capture (Tk).

It lives in the Click to Do helper (app/clicktodo.py), which owns Capy's global shortcuts on Windows:

* Ctrl+Alt+S (`screenshot_hotkey`) freezes the screen under the pointer. Drag an area, press Space to pick a
  window, or Enter for the whole screen. A loupe shows the pixels, the position and the color under the pointer;
  C copies that color. The selection shows its size as you drag.
* Ctrl+Alt+R (`scrollshot_hotkey`) asks for an area, then captures it while you scroll (or press Auto-scroll), and
  joins the frames into one tall shot (shots.stitch).
* Every shot is copied, saved to the Screenshots folder and listed in clipboard history (the hub's
  /api/shots/save). A small preview in the corner offers Edit, Pin and Copy text, and goes away by itself.
* The editor marks shots up with arrows, boxes, highlights, blur, text, numbered steps and measurements, picks
  colors, and copies, saves or pins the result. A pinned shot floats above every app until closed.

Capy's own windows are excluded from capture (SetWindowDisplayAffinity), so they never show up in a shot.
"""
from __future__ import annotations

import ctypes
import functools
import logging
import queue
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
from tkinter import filedialog

from PIL import Image, ImageDraw, ImageEnhance, ImageTk

import shots

log = logging.getLogger("screenshot")
WINDOWS = sys.platform == "win32"
FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI Semibold", 10)
ACCENT = "#0a84ff"
COLORS = ("#ff3b30", "#ff9f0a", "#ffd60a", "#34c759", "#0a84ff", "#bf5af2", "#1c1c1e", "#ffffff")
TOOLS = (  # (key, label, shortcut)
    ("arrow", "Arrow", "a"), ("rect", "Box", "r"), ("highlight", "Highlight", "h"), ("blur", "Blur", "b"),
    ("text", "Text", "t"), ("step", "Step", "n"), ("measure", "Measure", "m"), ("pick", "Color", "i"),
)
LOUPE_CELLS, LOUPE_ZOOM = 15, 8
PREVIEW_SECONDS = 6
SCROLL_INTERVAL_MS = 120


# --------------------------------------------------------------------------- Win32 helpers


def _dll(name: str):
    """A Windows DLL through ctypes (only called on Windows)."""
    return getattr(getattr(ctypes, "windll"), name)


def exclude_from_capture(widget):
    """Keep one of our windows out of screenshots and screen sharing (Windows 10 2004 and later)."""
    if not WINDOWS:
        return
    try:
        widget.update_idletasks()
        hwnd = _dll("user32").GetParent(widget.winfo_id()) or widget.winfo_id()
        _dll("user32").SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE
    except Exception:  # older Windows: the window may appear in captures
        pass


def window_rects(mon: dict) -> list[tuple[int, int, int, int]]:
    """Visible top-level windows on the monitor, front to back, as boxes in monitor pixels."""
    if not WINDOWS:
        return []
    from ctypes import wintypes as wt
    user32, dwm = _dll("user32"), _dll("dwmapi")
    found: list[tuple[int, int, int, int]] = []

    @getattr(ctypes, "WINFUNCTYPE")(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        cloaked = wt.DWORD()
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))  # DWMWA_CLOAKED
        if cloaked.value:
            return True
        if user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW: tooltips, our own overlays
            return True
        rect = wt.RECT()
        if dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)):  # extended frame bounds
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
        box = (rect.left - mon["left"], rect.top - mon["top"], rect.right - mon["left"], rect.bottom - mon["top"])
        if box[2] - box[0] > 40 and box[3] - box[1] > 30 and box[2] > 0 and box[3] > 0:
            found.append(box)
        return True

    user32.EnumWindows(visit, 0)
    return found


def cursor_pos() -> tuple[int, int]:
    if not WINDOWS:
        return 0, 0
    from ctypes import wintypes as wt
    pt = wt.POINT()
    _dll("user32").GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def wheel(x: int, y: int, notches: int = -2):
    """Scroll the window at (x, y) on screen, as if the mouse wheel turned (negative: down)."""
    if not WINDOWS:
        return
    user32 = _dll("user32")
    old = cursor_pos()
    user32.SetCursorPos(x, y)
    user32.mouse_event(0x0800, 0, 0, ctypes.c_uint32(120 * notches & 0xFFFFFFFF).value, 0)  # MOUSEEVENTF_WHEEL
    user32.SetCursorPos(*old)


def grab(box: dict) -> Image.Image:
    import mss
    with mss.MSS() as s:
        shot = s.grab(box)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def monitor_under_cursor() -> dict:
    import mss
    x, y = cursor_pos()
    with mss.MSS() as s:
        return dict(next((m for m in s.monitors[1:] if m["left"] <= x < m["left"] + m["width"]
                          and m["top"] <= y < m["top"] + m["height"]), s.monitors[1]))


# --------------------------------------------------------------------------- the tool


class ScreenshotTool:
    """One per helper. `api(path, body, raw)` calls the hub; `copy_image(img)` and `copy_text(s)` use the
    clipboard; `ocr(img)` returns recognized lines (clicktodo.ocr_lines)."""

    def __init__(self, root: tk.Tk, *, api, copy_image, copy_text, ocr, theme=lambda: "auto"):
        self.root = root
        self.api, self.copy_image, self.copy_text, self.ocr = api, copy_image, copy_text, ocr
        self.theme = theme
        self.overlay: CaptureOverlay | None = None
        self.preview: ShotPreview | None = None
        self.scroller: ScrollCapture | None = None
        self.pins: list[PinnedShot] = []

    @property
    def busy(self) -> bool:
        return self.overlay is not None or self.scroller is not None

    def capture(self, scrolling: bool = False):
        if self.busy:
            return
        if self.preview:
            self.preview.close()
        mon = monitor_under_cursor()
        windows = window_rects(mon)
        image = grab(mon)
        self.overlay = CaptureOverlay(self, image, mon, windows, scrolling)

    def done_overlay(self):
        self.overlay = None

    # ---- a finished shot
    def finish(self, image: Image.Image, source: str = "region", preview: bool = True):
        png = shots.png_bytes(image)

        def work():
            note = ""
            try:
                self.api(f"/api/shots/save?source={urllib.parse.quote(source)}", raw=png)
            except Exception as exc:
                log.warning("screenshot save: %s", exc)
                note = "Copied, but not saved"
            try:
                self.copy_image(image)
            except PermissionError:
                note = "Capy Shield is on: saved, not copied"
            except Exception as exc:
                log.warning("screenshot copy: %s", exc)
                note = "Saved, but not copied"
            if preview:
                self.root.after(0, lambda: self.show_preview(image, note or "Copied and saved"))
        threading.Thread(target=work, daemon=True).start()

    def show_preview(self, image, note):
        if self.preview:
            self.preview.close()
        self.preview = ShotPreview(self, image, note)

    def edit(self, image: Image.Image):
        ShotEditor(self, image)

    def pin(self, image: Image.Image, at: tuple[int, int] | None = None):
        self.pins.append(PinnedShot(self, image, at))

    def copy_shot_text(self, image: Image.Image, done=None):
        def work():
            try:
                lines = self.ocr(image)
                text = "\n".join(line["text"] for line in lines)
                if text.strip():
                    self.copy_text(text)
                    message = f"Copied {len(text.split())} words"
                else:
                    message = "No text found in this shot"
            except PermissionError:
                message = "Capy Shield is on: text not copied"
            except Exception as exc:
                log.warning("screenshot text: %s", exc)
                message = "Couldn’t read the text"
            if done:
                self.root.after(0, lambda: done(message))
        threading.Thread(target=work, daemon=True).start()


# --------------------------------------------------------------------------- capture overlay


class CaptureOverlay:
    """The frozen screen. Drag an area, Space for windows, Enter for the whole screen, C copies the color."""

    def __init__(self, tool: ScreenshotTool, image: Image.Image, mon: dict, windows, scrolling: bool):
        self.tool, self.image, self.mon, self.windows, self.scrolling = tool, image, mon, windows, scrolling
        self.window_mode = False
        self.start = None
        self.box = None
        self.hover_window = None
        self.mouse = (0, 0)
        self.top = top = tk.Toplevel(tool.root)
        top.title("Capy Space Screenshot")  # "Capy Space" keeps screen history from recording this overlay
        top.overrideredirect(True)
        top.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
        top.attributes("-topmost", True)
        self.cv = cv = tk.Canvas(top, highlightthickness=0, bd=0, cursor="crosshair", bg="black")
        cv.pack(fill="both", expand=True)
        self.full_tk = ImageTk.PhotoImage(image)
        self.dim_tk = ImageTk.PhotoImage(ImageEnhance.Brightness(image).enhance(0.62))
        cv.create_image(0, 0, image=self.dim_tk, anchor="nw")
        self.lit_tk = None
        self.lit = cv.create_image(0, 0, anchor="nw")
        self.outline = cv.create_rectangle(0, 0, 0, 0, outline=ACCENT, width=2, state="hidden")
        self.hline = cv.create_line(0, 0, 0, 0, fill="#ffffff", dash=(3, 3))
        self.vline = cv.create_line(0, 0, 0, 0, fill="#ffffff", dash=(3, 3))
        self.size_tag = cv.create_text(0, 0, text="", fill="white", font=FONT_BOLD, anchor="nw", state="hidden")
        self.size_bg = cv.create_rectangle(0, 0, 0, 0, fill="#000000", outline="", state="hidden")
        cv.tag_raise(self.size_tag)
        self.loupe_tk = None
        self.loupe = cv.create_image(0, 0, anchor="nw")
        self.loupe_text = cv.create_text(0, 0, text="", fill="white", font=("Consolas", 9), anchor="nw")
        hint = ("Drag over the area to capture while you scroll  ·  Esc cancels" if scrolling else
                "Drag an area  ·  Space: window  ·  Enter: whole screen  ·  C: copy color  ·  Esc cancels")
        self.hint = cv.create_text(mon["width"] // 2, 34, text=hint, fill="white", font=("Segoe UI Semibold", 12))
        x0, y0, x1, y1 = cv.bbox(self.hint)
        self.hint_bg = cv.create_rectangle(x0 - 14, y0 - 7, x1 + 14, y1 + 7, fill="#000000", outline="", stipple="gray75")
        cv.tag_raise(self.hint)
        cv.bind("<Motion>", self.on_move)
        cv.bind("<ButtonPress-1>", self.on_down)
        cv.bind("<B1-Motion>", self.on_drag)
        cv.bind("<ButtonRelease-1>", self.on_up)
        cv.bind("<ButtonPress-3>", lambda e: self.close())
        top.bind("<Escape>", lambda e: self.close())
        top.bind("<space>", lambda e: self.toggle_windows())
        top.bind("<Return>", lambda e: self.take((0, 0, image.width, image.height), "screen"))
        top.bind("<KeyPress-c>", lambda e: self.copy_color())
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            top.bind(f"<{key}>", functools.partial(self.nudge, dx, dy))
        exclude_from_capture(top)
        top.focus_force()
        x, y = cursor_pos()
        self.on_move_xy(x - mon["left"], y - mon["top"])

    # ---- drawing
    def light(self, box):
        x0, y0, x1, y1 = (int(v) for v in box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(self.image.width, x1), min(self.image.height, y1)
        if x1 - x0 < 1 or y1 - y0 < 1:
            self.cv.itemconfigure(self.outline, state="hidden")
            self.cv.itemconfigure(self.lit, image="")
            return
        self.lit_tk = ImageTk.PhotoImage(self.image.crop((x0, y0, x1, y1)))
        self.cv.itemconfigure(self.lit, image=self.lit_tk)
        self.cv.coords(self.lit, x0, y0)
        self.cv.coords(self.outline, x0, y0, x1, y1)
        self.cv.itemconfigure(self.outline, state="normal")
        self.cv.itemconfigure(self.size_tag, text=f"{x1 - x0} × {y1 - y0}", state="normal")
        ty = y1 + 8 if y1 + 30 < self.image.height else y0 - 26
        self.cv.coords(self.size_tag, x0, ty)
        bx0, by0, bx1, by1 = self.cv.bbox(self.size_tag)
        self.cv.coords(self.size_bg, bx0 - 6, by0 - 3, bx1 + 6, by1 + 3)
        self.cv.itemconfigure(self.size_bg, state="normal")
        self.cv.tag_raise(self.size_bg)
        self.cv.tag_raise(self.size_tag)

    def draw_loupe(self, x, y):
        half = LOUPE_CELLS // 2
        crop = self.image.crop((x - half, y - half, x + half + 1, y + half + 1))
        big = crop.resize((LOUPE_CELLS * LOUPE_ZOOM,) * 2, Image.Resampling.NEAREST)
        d = ImageDraw.Draw(big)
        c = half * LOUPE_ZOOM
        d.rectangle((c, c, c + LOUPE_ZOOM - 1, c + LOUPE_ZOOM - 1), outline=(255, 255, 255))
        d.rectangle((0, 0, big.width - 1, big.height - 1), outline=(255, 255, 255))
        self.loupe_tk = ImageTk.PhotoImage(big)
        lx = x + 24 if x + 24 + big.width < self.image.width else x - 24 - big.width
        ly = y + 24 if y + 24 + big.height + 34 < self.image.height else y - 24 - big.height - 34
        self.cv.itemconfigure(self.loupe, image=self.loupe_tk)
        self.cv.coords(self.loupe, lx, ly)
        color = shots.hex_color(self.image.getpixel((min(max(x, 0), self.image.width - 1),
                                                     min(max(y, 0), self.image.height - 1))))
        self.cv.itemconfigure(self.loupe_text, text=f"{x}, {y}   {color}")
        self.cv.coords(self.loupe_text, lx + 2, ly + big.height + 4)
        for item in (self.loupe, self.loupe_text):
            self.cv.tag_raise(item)

    def on_move(self, e):
        self.on_move_xy(e.x, e.y)

    def on_move_xy(self, x, y):
        self.mouse = (x, y)
        self.cv.coords(self.hline, 0, y, self.image.width, y)
        self.cv.coords(self.vline, x, 0, x, self.image.height)
        if self.window_mode and self.start is None:
            self.hover_window = next((w for w in self.windows if w[0] <= x < w[2] and w[1] <= y < w[3]), None)
            if self.hover_window:
                self.light(self.hover_window)
        self.draw_loupe(x, y)

    def on_down(self, e):
        self.start = (e.x, e.y)

    def on_drag(self, e):
        if self.start is None:
            return
        self.box = (min(self.start[0], e.x), min(self.start[1], e.y), max(self.start[0], e.x) + 1, max(self.start[1], e.y) + 1)
        self.light(self.box)
        self.on_move_xy(e.x, e.y)

    def on_up(self, e):
        start, self.start = self.start, None
        if start is None:
            return
        if abs(e.x - start[0]) < 4 and abs(e.y - start[1]) < 4:  # a click
            if self.window_mode and self.hover_window:
                self.take(self.hover_window, "window")
            return
        self.take(self.box, "region")

    def nudge(self, dx, dy, event=None):
        if WINDOWS:
            x, y = cursor_pos()
            _dll("user32").SetCursorPos(x + dx, y + dy)
        self.on_move_xy(self.mouse[0] + dx, self.mouse[1] + dy)

    def toggle_windows(self):
        if self.scrolling:
            return
        self.window_mode = not self.window_mode
        self.cv.itemconfigure(self.outline, state="hidden")
        self.cv.itemconfigure(self.lit, image="")
        self.cv.itemconfigure(self.size_tag, state="hidden")
        self.cv.itemconfigure(self.size_bg, state="hidden")
        self.cv.configure(cursor="hand2" if self.window_mode else "crosshair")
        self.on_move_xy(*self.mouse)

    def copy_color(self):
        x, y = self.mouse
        color = shots.hex_color(self.image.getpixel((min(max(x, 0), self.image.width - 1), min(max(y, 0), self.image.height - 1))))
        try:
            self.tool.copy_text(color)
            self.cv.itemconfigure(self.hint, text=f"Copied {color}")
        except PermissionError:
            self.cv.itemconfigure(self.hint, text="Capy Shield is on: color not copied")

    def take(self, box, source):
        if not box:
            return
        x0, y0, x1, y1 = (int(v) for v in box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(self.image.width, x1), min(self.image.height, y1)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return
        self.close()
        if self.scrolling:
            region = {"left": self.mon["left"] + x0, "top": self.mon["top"] + y0, "width": x1 - x0, "height": y1 - y0}
            self.tool.scroller = ScrollCapture(self.tool, region)
        else:
            self.tool.finish(self.image.crop((x0, y0, x1, y1)), source)

    def close(self):
        self.top.destroy()
        self.tool.done_overlay()


# --------------------------------------------------------------------------- shared chrome


def _bar(tool: ScreenshotTool, parent):
    """A themed panel; falls back to plain Tk colors when the Windows materials aren't available."""
    try:
        import nativeglass
        import myrecall as mr
        skin = nativeglass.Surface(parent, lambda: nativeglass.saved_theme(mr.CONFIG_PATH))
        return skin
    except Exception:
        return None


def _button(skin, parent, text, command, primary=False):
    if skin is not None:
        return skin.button(parent, text, command, primary=primary, font=FONT_BOLD if primary else FONT, padx=10, pady=4)
    return tk.Button(parent, text=text, command=command, font=FONT_BOLD if primary else FONT, relief="flat", padx=10, pady=3)


# --------------------------------------------------------------------------- after a capture


class ShotPreview:
    """A thumbnail in the bottom-right corner: Edit, Pin, Copy text. Goes away by itself unless hovered."""

    def __init__(self, tool: ScreenshotTool, image: Image.Image, note: str):
        self.tool, self.image = tool, image
        self.top = top = tk.Toplevel(tool.root)
        top.title("Capy Space Screenshot preview")
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        skin = _bar(tool, top)
        thumb = image.copy()
        thumb.thumbnail((240, 150))
        self.thumb_tk = ImageTk.PhotoImage(thumb)
        pic = tk.Label(top, image=self.thumb_tk, cursor="hand2", bd=0)
        pic.pack(padx=10, pady=(10, 4))
        pic.bind("<Button-1>", lambda e: self.edit())
        self.note = tk.Label(top, text=note, font=FONT)
        if skin:
            skin.paint(self.note, bg="surface", fg="muted")
        self.note.pack(padx=10)
        row = tk.Frame(top)
        if skin:
            skin.paint(row, bg="surface")
        row.pack(padx=8, pady=(4, 10))
        _button(skin, row, "Edit", self.edit, primary=True).pack(side="left", padx=2)
        _button(skin, row, "Pin", self.pin).pack(side="left", padx=2)
        _button(skin, row, "Copy text", self.copy_text).pack(side="left", padx=2)
        _button(skin, row, "✕", self.close).pack(side="left", padx=2)
        top.bind("<Enter>", lambda e: self.hold(True))
        top.bind("<Leave>", lambda e: self.hold(False))
        top.update_idletasks()
        x, y = self.corner(top.winfo_reqwidth(), top.winfo_reqheight())
        top.geometry(f"+{x}+{y}")
        exclude_from_capture(top)
        self.timer = None
        self.hold(False)

    def corner(self, w, h):
        if WINDOWS:
            from ctypes import wintypes as wt
            wa = wt.RECT()
            _dll("user32").SystemParametersInfoW(0x30, 0, ctypes.byref(wa), 0)  # the work area, above the taskbar
            return wa.right - w - 16, wa.bottom - h - 16
        return self.top.winfo_screenwidth() - w - 16, self.top.winfo_screenheight() - h - 56

    def hold(self, inside):
        if self.timer is not None:
            self.top.after_cancel(self.timer)
            self.timer = None
        if not inside:
            self.timer = self.top.after(PREVIEW_SECONDS * 1000, self.close)

    def edit(self):
        self.close()
        self.tool.edit(self.image)

    def pin(self):
        self.close()
        self.tool.pin(self.image)

    def copy_text(self):
        self.note.configure(text="Reading text…")
        self.hold(True)
        self.tool.copy_shot_text(self.image, lambda message: (self.note.winfo_exists() and self.note.configure(text=message),
                                                              self.hold(False)))

    def close(self):
        if self.top.winfo_exists():
            self.top.destroy()
        if self.tool.preview is self:
            self.tool.preview = None


# --------------------------------------------------------------------------- editor


class ShotEditor:
    """Markup: pick a tool (or press its letter), drag on the shot. Ctrl+Z undoes, Ctrl+C copies, Ctrl+S saves."""

    def __init__(self, tool: ScreenshotTool, image: Image.Image):
        self.tool, self.image = tool, image.convert("RGB")
        self.marks: list[dict] = []
        self.current = "arrow"
        self.color = COLORS[0]
        self.step = 1
        self.start = None
        self.temp: list[int] = []
        self.top = top = tk.Toplevel(tool.root)
        top.title("Capy Space Screenshot editor")
        top.attributes("-topmost", True)
        skin = _bar(tool, top)
        bar = tk.Frame(top)
        if skin:
            skin.paint(bar, bg="surface")
        bar.pack(fill="x", padx=8, pady=6)
        self.tool_buttons = {}
        for key, label, shortcut in TOOLS:
            b = tk.Button(bar, text=label, font=FONT, relief="flat", padx=8, pady=3,
                          command=functools.partial(self.use, key))
            b.pack(side="left", padx=1)
            self.tool_buttons[key] = b
            top.bind(f"<KeyPress-{shortcut}>", functools.partial(self.use_key, key))
        tk.Frame(bar, width=14).pack(side="left")
        self.swatches = {}
        for color in COLORS:
            s = tk.Canvas(bar, width=18, height=18, highlightthickness=2, highlightbackground="#888888", bg=color,
                          cursor="hand2")
            s.pack(side="left", padx=2)
            s.bind("<Button-1>", functools.partial(self.use_color, color))
            self.swatches[color] = s
        right = tk.Frame(bar)
        if skin:
            skin.paint(right, bg="surface")
        right.pack(side="right")
        _button(skin, right, "Undo", self.undo).pack(side="left", padx=2)
        _button(skin, right, "Copy text", self.copy_text).pack(side="left", padx=2)
        _button(skin, right, "Pin", self.pin).pack(side="left", padx=2)
        _button(skin, right, "Save as…", self.save_as).pack(side="left", padx=2)
        _button(skin, right, "Copy", self.copy, primary=True).pack(side="left", padx=2)
        self.status = tk.Label(top, text="", font=FONT, anchor="w")
        if skin:
            skin.paint(self.status, bg="surface", fg="muted")
        self.status.pack(side="bottom", fill="x", padx=10, pady=(0, 6))
        sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
        self.scale = min(1.0, (sw * 0.85) / self.image.width, (sh * 0.78) / self.image.height)
        w, h = max(1, int(self.image.width * self.scale)), max(1, int(self.image.height * self.scale))
        self.cv = tk.Canvas(top, width=w, height=h, highlightthickness=0, bd=0, cursor="crosshair", bg="#202020")
        self.cv.pack(padx=10, pady=(0, 6))
        self.base = self.cv.create_image(0, 0, anchor="nw")
        self.cv.bind("<ButtonPress-1>", self.on_down)
        self.cv.bind("<B1-Motion>", self.on_drag)
        self.cv.bind("<ButtonRelease-1>", self.on_up)
        self.cv.bind("<Motion>", self.on_move)
        top.bind("<Control-z>", lambda e: self.undo())
        top.bind("<Control-c>", lambda e: self.copy())
        top.bind("<Control-s>", lambda e: self.save_as())
        top.bind("<KeyPress-p>", lambda e: self.pin() if not self.typing() else None)
        top.bind("<Escape>", lambda e: self.cancel_text() if self.typing() else self.top.destroy())
        self.entry = None
        exclude_from_capture(top)
        self.use("arrow")
        self.use_color(self.color)
        self.redraw()
        top.focus_force()

    # ---- state
    def typing(self):
        return self.entry is not None

    def use_key(self, key, event=None):
        if not self.typing():
            self.use(key)

    def use(self, key):
        self.commit_text()
        self.current = key
        for k, b in self.tool_buttons.items():
            b.configure(relief="sunken" if k == key else "flat")
        self.status.configure(text={
            "measure": "Drag to measure. Click to measure the space around a point.",
            "pick": "Click a pixel to copy its color.", "step": "Click to place the next number.",
            "text": "Click where the text goes, type, then press Enter."}.get(key, "Drag on the shot."))

    def use_color(self, color, event=None):
        self.color = color
        for c, s in self.swatches.items():
            s.configure(highlightbackground=ACCENT if c == color else "#888888")

    def image_xy(self, e):
        return e.x / self.scale, e.y / self.scale

    def rendered(self) -> Image.Image:
        return shots.render(self.image, self.marks)

    def redraw(self):
        shown = self.rendered()
        if self.scale != 1.0:
            shown = shown.resize((max(1, int(shown.width * self.scale)), max(1, int(shown.height * self.scale))),
                                 Image.Resampling.LANCZOS)
        self.base_tk = ImageTk.PhotoImage(shown)
        self.cv.itemconfigure(self.base, image=self.base_tk)

    # ---- mouse
    def on_move(self, e):
        if self.current == "pick":
            x, y = self.image_xy(e)
            if 0 <= x < self.image.width and 0 <= y < self.image.height:
                self.status.configure(text=f"{int(x)}, {int(y)}   {shots.hex_color(self.image.getpixel((int(x), int(y))))}"
                                           "   Click to copy.")

    def on_down(self, e):
        if self.current == "text":
            self.place_text(e)
            return
        self.commit_text()
        self.start = (e.x, e.y)

    def on_drag(self, e):
        if self.start is None:
            return
        for item in self.temp:
            self.cv.delete(item)
        x0, y0 = self.start
        kind = self.current
        if kind == "arrow":
            self.temp = [self.cv.create_line(x0, y0, e.x, e.y, fill=self.color, width=4, arrow="last",
                                             arrowshape=(16, 20, 6))]
        elif kind in ("rect", "blur", "highlight"):
            self.temp = [self.cv.create_rectangle(x0, y0, e.x, e.y, outline=self.color if kind == "rect" else ACCENT,
                                                  width=3 if kind == "rect" else 1, dash=() if kind == "rect" else (4, 3))]
        elif kind == "measure":
            label = shots.measure_label((x0 / self.scale, y0 / self.scale), (e.x / self.scale, e.y / self.scale))
            self.temp = [self.cv.create_rectangle(x0, y0, e.x, e.y, outline=self.color),
                         self.cv.create_text(e.x + 8, e.y + 8, text=label, anchor="nw", fill="white",
                                             font=FONT_BOLD)]

    def on_up(self, e):
        start, self.start = self.start, None
        for item in self.temp:
            self.cv.delete(item)
        self.temp = []
        if start is None:
            return
        a = (start[0] / self.scale, start[1] / self.scale)
        b = self.image_xy(e)
        click = abs(e.x - start[0]) < 4 and abs(e.y - start[1]) < 4
        kind = self.current
        if kind == "pick":
            x, y = int(b[0]), int(b[1])
            if 0 <= x < self.image.width and 0 <= y < self.image.height:
                color = shots.hex_color(self.image.getpixel((x, y)))
                self.copy_plain(color, f"Copied {color}")
            return
        if kind == "step":
            self.marks.append({"type": "step", "at": list(b), "n": self.step, "color": self.color})
            self.step += 1
        elif kind == "measure" and click:
            x0, x1 = shots.edge_span(self.image, b[0], b[1], "x")
            y0, y1 = shots.edge_span(self.image, b[0], b[1], "y")
            self.marks.append({"type": "measure", "from": [x0, b[1]], "to": [x1 + 1, b[1]], "color": self.color})
            self.marks.append({"type": "measure", "from": [b[0], y0], "to": [b[0], y1 + 1], "color": self.color})
            self.status.configure(text=f"{x1 - x0 + 1} × {y1 - y0 + 1} px around that point")
        elif click:
            return
        elif kind in ("arrow", "measure"):
            self.marks.append({"type": kind, "from": list(a), "to": list(b), "color": self.color, "width": 4})
        elif kind in ("rect", "blur", "highlight"):
            mark = {"type": kind, "box": [a[0], a[1], b[0], b[1]], "width": 4}
            if kind != "blur":
                mark["color"] = self.color if kind == "rect" else ("#FFD60A" if self.color in ("#ff3b30",) else self.color)
            self.marks.append(mark)
        self.redraw()

    # ---- text
    def place_text(self, e):
        self.commit_text()
        self.text_at = self.image_xy(e)
        self.entry = tk.Entry(self.cv, font=("Segoe UI Semibold", max(9, int(20 * self.scale))), fg=self.color,
                              relief="flat", insertbackground=self.color, bg="#ffffff")
        self.entry_id = self.cv.create_window(e.x, e.y, window=self.entry, anchor="nw")
        self.entry.bind("<Return>", lambda ev: (self.commit_text(), "break")[1])
        self.entry.bind("<Escape>", lambda ev: (self.cancel_text(), "break")[1])
        self.entry.focus_set()

    def commit_text(self):
        if self.entry is None:
            return
        text = self.entry.get().strip()
        self.cancel_text()
        if text:
            self.marks.append({"type": "text", "at": list(self.text_at), "text": text, "color": self.color, "size": 20})
            self.redraw()

    def cancel_text(self):
        if self.entry is not None:
            self.cv.delete(self.entry_id)
            self.entry.destroy()
            self.entry = None
            self.top.focus_set()

    # ---- actions
    def undo(self):
        if self.typing():
            return self.cancel_text()
        if self.marks:
            mark = self.marks.pop()
            if mark["type"] == "step":
                self.step = max(1, self.step - 1)
            elif mark["type"] == "measure" and self.marks and self.marks[-1]["type"] == "measure":
                pass
            self.redraw()

    def copy_plain(self, text, message):
        try:
            self.tool.copy_text(text)
            self.status.configure(text=message)
        except PermissionError:
            self.status.configure(text="Capy Shield is on, so Capy didn’t copy it.")

    def copy(self):
        self.commit_text()
        self.tool.finish(self.rendered(), "edit", preview=False)
        self.status.configure(text="Copied and saved.")

    def save_as(self):
        self.commit_text()
        path = filedialog.asksaveasfilename(parent=self.top, defaultextension=".png", filetypes=[("PNG image", "*.png")],
                                            initialfile=shots.file_name())
        if path:
            self.rendered().save(path, "PNG")
            self.status.configure(text=f"Saved {path}")

    def pin(self):
        self.commit_text()
        self.tool.pin(self.rendered())

    def copy_text(self):
        self.status.configure(text="Reading text…")
        self.tool.copy_shot_text(self.image, lambda message: self.top.winfo_exists() and self.status.configure(text=message))


# --------------------------------------------------------------------------- pinned shot


class PinnedShot:
    """A shot that floats above every app. Drag to move, wheel to zoom, Ctrl+wheel for opacity,
    double-click or Esc to close, right-click for more."""

    def __init__(self, tool: ScreenshotTool, image: Image.Image, at=None):
        self.tool, self.image = tool, image
        self.zoom, self.alpha = 1.0, 1.0
        self.top = top = tk.Toplevel(tool.root)
        top.title("Capy Space Pinned shot")
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg=ACCENT)
        self.label = tk.Label(top, bd=0, cursor="fleur")
        self.label.pack(padx=1, pady=1)
        self.show()
        x, y = at or cursor_pos()
        top.geometry(f"+{max(0, x - 20)}+{max(0, y - 20)}")
        self.label.bind("<ButtonPress-1>", self.grab)
        self.label.bind("<B1-Motion>", self.move)
        self.label.bind("<Double-Button-1>", lambda e: self.close())
        self.label.bind("<MouseWheel>", self.wheel)
        self.label.bind("<Button-3>", self.menu)
        top.bind("<Escape>", lambda e: self.close())
        top.bind("<Control-c>", lambda e: self.copy())
        exclude_from_capture(top)

    def show(self):
        w, h = max(16, int(self.image.width * self.zoom)), max(16, int(self.image.height * self.zoom))
        self.tk_image = ImageTk.PhotoImage(self.image.resize((w, h), Image.Resampling.LANCZOS) if self.zoom != 1 else self.image)
        self.label.configure(image=self.tk_image)

    def grab(self, e):
        self.offset = (e.x, e.y)

    def move(self, e):
        self.top.geometry(f"+{self.top.winfo_x() + e.x - self.offset[0]}+{self.top.winfo_y() + e.y - self.offset[1]}")

    def wheel(self, e):
        step = 1 if e.delta > 0 else -1
        if e.state & 0x4:  # Ctrl: opacity
            self.alpha = min(1.0, max(0.2, self.alpha + 0.1 * step))
            self.top.attributes("-alpha", self.alpha)
        else:
            self.zoom = min(4.0, max(0.2, self.zoom * (1.1 if step > 0 else 1 / 1.1)))
            self.show()

    def menu(self, e):
        m = tk.Menu(self.top, tearoff=False)
        m.add_command(label="Copy", command=self.copy)
        m.add_command(label="Edit", command=lambda: self.tool.edit(self.image))
        m.add_command(label="Copy text", command=lambda: self.tool.copy_shot_text(self.image))
        m.add_command(label="Actual size", command=lambda: (setattr(self, "zoom", 1.0), self.show()))
        m.add_separator()
        m.add_command(label="Close", command=self.close)
        m.tk_popup(e.x_root, e.y_root)

    def copy(self):
        try:
            self.tool.copy_image(self.image)
        except PermissionError:
            pass

    def close(self):
        self.top.destroy()
        if self in self.tool.pins:
            self.tool.pins.remove(self)


# --------------------------------------------------------------------------- scrolling capture


class ScrollCapture:
    """Captures an area while you scroll it, then joins the frames. A frame around the area and a small bar
    (Auto-scroll, Done, Cancel) stay out of the capture."""

    def __init__(self, tool: ScreenshotTool, region: dict):
        self.tool, self.region = tool, region
        self.frames: list[Image.Image] = []
        self.last = None
        self.auto = False
        self.stopped = False
        self.queue: queue.Queue = queue.Queue()
        root = tool.root
        x, y, w, h = region["left"], region["top"], region["width"], region["height"]
        self.edges = []
        for gx, gy, gw, gh in ((x - 3, y - 3, w + 6, 2), (x - 3, y + h + 1, w + 6, 2), (x - 3, y - 3, 2, h + 6),
                               (x + w + 1, y - 3, 2, h + 6)):
            edge = tk.Toplevel(root)
            edge.overrideredirect(True)
            edge.attributes("-topmost", True)
            edge.configure(bg="#ff3b30")
            edge.geometry(f"{gw}x{gh}+{gx}+{gy}")
            exclude_from_capture(edge)
            self.edges.append(edge)
        self.bar = bar = tk.Toplevel(root)
        bar.title("Capy Space Scrolling capture")
        bar.overrideredirect(True)
        bar.attributes("-topmost", True)
        skin = _bar(tool, bar)
        self.label = tk.Label(bar, text="Scroll down slowly…", font=FONT_BOLD)
        if skin:
            skin.paint(self.label, bg="surface", fg="text")
        self.label.pack(side="left", padx=(12, 8), pady=8)
        self.auto_button = _button(skin, bar, "Auto-scroll", self.toggle_auto)
        self.auto_button.pack(side="left", padx=2, pady=6)
        _button(skin, bar, "Done", self.done, primary=True).pack(side="left", padx=2, pady=6)
        _button(skin, bar, "Cancel", self.cancel).pack(side="left", padx=(2, 8), pady=6)
        bar.update_idletasks()
        bw, bh = bar.winfo_reqwidth(), bar.winfo_reqheight()
        by = y + h + 10 if y + h + 10 + bh < bar.winfo_screenheight() else max(0, y - bh - 10)
        bar.geometry(f"+{max(0, x + (w - bw) // 2)}+{by}")
        bar.bind("<Return>", lambda e: self.done())
        bar.bind("<Escape>", lambda e: self.cancel())
        exclude_from_capture(bar)
        threading.Thread(target=self.loop, daemon=True).start()
        root.after(SCROLL_INTERVAL_MS, self.poll)

    def loop(self):
        while not self.stopped:
            started = time.monotonic()
            try:
                frame = grab(self.region)
                if self.last is None or frame.tobytes() != self.last:
                    self.last = frame.tobytes()
                    self.queue.put(frame)
                if self.auto:
                    wheel(self.region["left"] + self.region["width"] // 2, self.region["top"] + self.region["height"] // 2)
            except Exception as exc:
                log.warning("scrolling capture: %s", exc)
            time.sleep(max(0.0, SCROLL_INTERVAL_MS / 1000 - (time.monotonic() - started)))

    def poll(self):
        if self.stopped:
            return
        while not self.queue.empty():
            if len(self.frames) >= shots.MAX_FRAMES:
                return self.done()
            self.frames.append(self.queue.get())
        n = len(self.frames)
        self.label.configure(text=f"Scroll down slowly…  {n} frame{'s' if n != 1 else ''}")
        self.tool.root.after(SCROLL_INTERVAL_MS, self.poll)

    def toggle_auto(self):
        self.auto = not self.auto
        self.auto_button.configure(text="Stop scrolling" if self.auto else "Auto-scroll")

    def stop(self):
        self.stopped = True
        while not self.queue.empty():
            self.frames.append(self.queue.get())
        for w in self.edges + [self.bar]:
            w.destroy()
        self.tool.scroller = None

    def done(self):
        self.stop()
        if not self.frames:
            return
        result = shots.stitch(self.frames)
        log.info("scrolling capture: %d frames used, %d skipped", result.used, result.skipped)
        self.tool.finish(result.image, "scroll")

    def cancel(self):
        self.stop()
