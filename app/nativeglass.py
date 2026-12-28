"""Shared Tk materials for Capy Space. Only a window's own chrome is painted."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import tkinter as tk
from tkinter import ttk

import activeoverlay as glasswin


@dataclass(frozen=True)
class Material:
    surface: str
    raised: str
    inset: str
    rim: str
    sheen: str
    text: str
    muted: str
    accent: str
    accent_text: str
    focus: str
    live: str
    dark: bool
    high_contrast: bool
    transparency: bool


def palette(theme, light_system, high_contrast, transparency):
    if high_contrast:
        return Material("SystemWindow", "SystemButtonFace", "SystemWindow", "SystemWindowFrame",
                        "SystemWindowText", "SystemWindowText", "SystemWindowText", "SystemHighlight",
                        "SystemHighlightText", "SystemHighlight", "SystemWindowText", False, True, False)
    colors = glasswin.panel_palette(theme, False, light_system)
    dark = theme == "dark" or (theme != "light" and not light_system)
    return Material(colors.body, "#38394d" if dark else "#e1e5f2", colors.well, colors.rim,
                    "#dbd9f8" if dark else "#ffffff", colors.text, colors.muted, colors.accent,
                    colors.on_accent, "#e0dbff" if dark else "#433896", "#ff9b96" if dark else "#a13545",
                    dark, False, transparency)


def appearance(theme="auto"):
    high, light, transparent = glasswin.windows_appearance()
    return palette(theme, light, high, transparent)


def saved_theme(path, default="auto"):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig")).get("theme", default)
    except (OSError, ValueError, AttributeError):
        value = default
    return value if value in ("dark", "light") else "auto"


class Surface:
    """Colors belong to each panel. Reopening it reapplies app and Windows preferences."""
    def __init__(self, widget, preference, *, floating=True):
        self.widget = widget
        widget._capy_surface = self
        self.preference = preference
        self.floating = floating
        self.backdrop_active = False
        self._applied_finish = None
        self._shape = None
        self.material = appearance(preference())
        self.paint(widget, bg="surface", highlightbackground="rim", highlightcolor="focus")
        widget.configure(highlightthickness=1)
        self.edge = tk.Canvas(widget, width=1, height=2, borderwidth=0, highlightthickness=0, takefocus=False)
        self.edge.pack(fill="x")
        self.edge.bind("<Configure>", lambda _: self._edge())
        widget.bind("<Map>", self._mapped, add="+")
        widget.bind("<<ThemeChanged>>", self._mapped, add="+")
        if floating:
            widget.bind("<Configure>", self._resized, add="+")

    def _mapped(self, event):
        if event.widget is self.widget:
            self.refresh()

    def _resized(self, event):
        if event.widget is self.widget and self._applied_finish:
            self._round_shell(self._applied_finish[0])

    def _round_shell(self, hwnd):
        # Limit the region to our own top-level. In high contrast Windows owns the full rectangular frame.
        widget = self.widget
        width, height = widget.winfo_width(), widget.winfo_height()
        contrast = self.material.high_contrast
        shape = (hwnd, width, height, contrast)
        if shape == self._shape or width <= 1 or height <= 1:
            return
        previous, self._shape = self._shape, shape
        if contrast:
            if previous and not previous[-1]:
                clear = glasswin.native(ctypes.windll.user32, "SetWindowRgn", ctypes.c_int, wintypes.HWND,
                                        wintypes.HANDLE, wintypes.BOOL)
                clear(hwnd, None, True)
        else:
            radius = min(round(widget.winfo_fpixels("1i")*14/96), height//2, width//2)
            glasswin.round_window(hwnd, width, height, radius)

    def _edge(self):
        p, edge = self.material, self.edge
        edge.delete("all")
        edge.configure(bg=p.rim)
        if p.high_contrast or not p.transparency:
            return
        # A narrow, asymmetric reflection across the rim. No underlying pixels are sampled.
        width = max(1, edge.winfo_width())
        stops = [(0, p.rim), (.18, p.sheen), (.38, p.rim), (.76, p.raised), (1, p.rim)]
        for (left, a), (right, b) in zip(stops, stops[1:]):
            rgb_a, rgb_b = bytes.fromhex(a[1:]), bytes.fromhex(b[1:])
            for i in range(12):
                x = width * (left + (right-left)*i/12)
                end = width * (left + (right-left)*(i+1)/12)
                color = "#" + bytes(round(v+(w-v)*i/11) for v,w in zip(rgb_a,rgb_b)).hex()
                edge.create_rectangle(x, 0, end+1, 1, width=0, fill=color)

    def refresh(self):
        material = appearance(self.preference())
        if material != self.material:
            self.material = material
            def apply(widget):
                self._apply(widget)
                for child in widget.winfo_children():
                    apply(child)
            apply(self.widget)
            self._edge()
        if self.floating:
            self._window_finish()

    def _window_finish(self):
        widget, p = self.widget, self.material
        if not widget.winfo_ismapped():
            return
        client = widget.winfo_id()
        ancestor = glasswin.native(ctypes.windll.user32, "GetAncestor", wintypes.HWND, wintypes.HWND, wintypes.UINT)
        hwnd = ancestor(client, 2)
        finish = (hwnd, client, p.dark, p.high_contrast, p.transparency)
        if not hwnd or hwnd == client or finish == self._applied_finish:
            return
        self._applied_finish = finish
        self._round_shell(hwnd)
        try:
            if self.backdrop_active:
                # Restore the Tk client's original style, including Windows' opacity preference.
                restore = glasswin.native(ctypes.windll.user32, "SetWindowLongPtrW", ctypes.c_ssize_t,
                                          wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
                restore(client, -20, self._client_style)
                margins = (ctypes.c_int * 4)()
                dwm = ctypes.windll.dwmapi
                glasswin.native(dwm, "DwmExtendFrameIntoClientArea", ctypes.c_long, wintypes.HWND,
                                ctypes.c_void_p)(hwnd, margins)
                set_attr = glasswin.native(dwm, "DwmSetWindowAttribute", ctypes.c_long, wintypes.HWND,
                                           wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
                set_attr(hwnd, 38, ctypes.byref(ctypes.c_int(1)), 4)
                self.backdrop_active = False
            if p.transparency and not p.high_contrast:
                style = glasswin.native(ctypes.windll.user32, "GetWindowLongPtrW", ctypes.c_ssize_t,
                                        wintypes.HWND, ctypes.c_int)(client, -20)
                if not style & 0x80000:
                    self._client_style = style
                    self.backdrop_active = glasswin.backdrop(hwnd, client, p.dark)
        except (AttributeError, OSError):
            self.backdrop_active = False

    def _apply(self, widget):
        p = self.material
        if hasattr(widget, "_glass_kind"):
            widget.configure(style=self._control_style(widget))
        for tag, roles in getattr(widget, "_capy_glass", {}).items():
            colors = {option:getattr(p, name) for option,name in roles.items()}
            if tag is None:
                widget.configure(**colors)
            else:
                widget.tag_configure(tag, **colors)

    def paint(self, widget, tag=None, **roles):
        if not hasattr(widget, "_capy_glass"):
            widget._capy_glass = {}
        widget._capy_glass.setdefault(tag, {}).update(roles)
        self._apply(widget)
        return widget

    def field(self, widget):
        widget.configure(relief="flat", borderwidth=0, highlightthickness=1)
        caret = {"insertbackground": "text"} if "insertbackground" in widget.keys() else {}  # a Listbox has no caret
        return self.paint(widget, bg="inset", fg="text", highlightbackground="rim", highlightcolor="focus",
                          selectbackground="accent", selectforeground="accent_text", **caret)

    def entry(self, parent, **options):
        entry = ttk.Entry(parent, **options)
        entry._glass_kind = "field"
        entry.configure(style=self._control_style(entry))
        return entry

    def button(self, parent, text, command, *, primary=False, **options):
        padding = (options.pop("padx", 6), options.pop("pady", 3))
        font = options.pop("font", "TkDefaultFont")
        button = ttk.Button(parent, text=text, command=command, takefocus=True, width=0,
                            cursor="hand2", padding=padding, **options)
        button._glass_font = font
        button.bind("<Return>", lambda _: (button.invoke(), "break")[1])
        self.button_colors(button, primary)
        return button

    def button_colors(self, button, primary):
        button._glass_kind = "primary" if primary else "button"
        button.configure(style=self._control_style(button))

    def _control_style(self, widget):
        p = self.material
        kind = widget._glass_kind
        suffix = "TEntry" if kind == "field" else "TButton"
        if p.high_contrast:
            return suffix
        from PIL import ImageTk
        style = ttk.Style(widget)
        root = widget._root()
        cache = getattr(root, "_capy_glass_styles", None)
        if cache is None:
            root._capy_glass_styles = cache = {}
        dpi = round(widget.winfo_fpixels("1i"))
        font = getattr(widget, "_glass_font", None)
        key = (style.theme_use(), dpi, p, kind, font)
        if key not in cache:
            name = f"CapyGlass{len(cache)}"
            colors = glasswin.panel_palette("dark" if p.dark else "light", False, False)
            images = {}
            for state in ("normal", "focus", "active"):
                tile, border = glasswin.glass_image(kind, colors, max(1, dpi/96), p.transparency, state)
                images[state] = ImageTk.PhotoImage(tile, master=widget)
            style.element_create(name, "image", images["normal"], ("focus", images["focus"]),
                                 ("active", images["active"]), border=border, padding=0, sticky="nsew")
            title = name + "." + suffix
            padding, content = ("Entry.padding", "Entry.textarea") if kind == "field" else ("Button.padding", "Button.label")
            style.layout(title, [(name, {"sticky": "nsew", "children": [
                (padding, {"sticky": "nsew", "children": [(content, {"sticky": "nsew"})]})
            ]})])
            if kind == "field":
                style.configure(title, foreground=p.text, fieldbackground=p.inset, insertcolor=p.text,
                                selectbackground=p.accent, selectforeground=p.accent_text,
                                padding=(max(6, round(dpi/12)), max(2, round(dpi/36))))
            else:
                fg = p.accent_text if kind == "primary" else p.text
                style.configure(title, foreground=fg, font=font, anchor="center")
                style.map(title, foreground=[("disabled", p.muted), ("!disabled", fg)])
            cache[key] = title, images
        return cache[key][0]

    def menu(self, parent, **options):
        menu = tk.Menu(parent, tearoff=0, **options)
        return self.paint(menu, bg="raised", fg="text", activebackground="accent", activeforeground="accent_text")
