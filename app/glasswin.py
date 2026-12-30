"""Glass colors, images and window effects for Capy's own Windows panels (see nativeglass), and the system's appearance."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import sys


def native(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn


@dataclass(frozen=True)
class PanelColors:
    body: str
    well: str
    text: str
    muted: str
    rim: str
    accent: str
    on_accent: str


def panel_palette(pref, high_contrast, light_system):
    if high_contrast:
        return None
    if pref == "light" or (pref != "dark" and light_system):
        return PanelColors("#EEF0F8", "#FAFBFF", "#272635", "#525367", "#9DA8C5", "#574581", "#FFFFFF")
    return PanelColors("#252637", "#191B2B", "#F5F3FF", "#C0BFD4", "#737897", "#CEC2F8", "#282139")


def windows_appearance():
    """Read the per-user Windows preferences. A failed query selects opaque material.
    macOS: (high contrast off, light unless Dark appearance is on, no transparency)."""
    if sys.platform == "darwin":
        import subprocess
        try:
            dark = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True,
                                  text=True, timeout=5).stdout.strip() == "Dark"
        except (OSError, subprocess.SubprocessError):
            dark = False
        return False, not dark, False
    if sys.platform != "win32":
        return False, True, False
    import winreg
    hc = HighContrast(size=ct.sizeof(HighContrast))
    query = native(ct.windll.user32, "SystemParametersInfoW", wt.BOOL, wt.UINT, wt.UINT, ct.c_void_p, wt.UINT)
    if not query(0x42, hc.size, ct.byref(hc), 0) or hc.flags & 1:
        return True, False, False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            def value(name, default):
                try:
                    return winreg.QueryValueEx(key, name)[0] == 1
                except OSError:
                    return default
            return False, value("AppsUseLightTheme", True), value("EnableTransparency", False)
    except OSError:
        return False, True, False


def mixed(a, b, amount):
    from PIL import ImageColor
    return tuple(round(x + (y-x)*amount) for x,y in zip(ImageColor.getrgb(a), ImageColor.getrgb(b)))


def glass_image(kind, colors, scale, sheen, state="normal"):
    """A small nine-slice image. Its central pixels stretch; the curved rim stays at device scale."""
    from PIL import Image, ImageDraw
    dark = colors.body == "#252637"
    ink = colors.body
    base = {"shell": ink, "field": colors.well, "primary": colors.accent,
            "button": "#38394D" if dark else "#E1E5F2", "quiet": ink}[kind]
    radius = {"shell": 21, "field": 13, "primary": 11, "button": 11, "quiet": 10}[kind]
    if state == "disabled":
        base = ink
    if state == "active" and kind == "quiet":
        base = "#35364A" if dark else "#DFE3F0"
    size = round((radius*2+14)*scale)
    # Supersample only the reusable caps, never the popup or desktop.
    n = size*3
    rad = round(radius*scale*3)
    img = Image.new("RGB",(n,n),ink)
    d = ImageDraw.Draw(img)
    mask = Image.new("L",(n,n))
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0,0,n-1,n-1),rad,fill=255)
    etched = kind != "quiet" or state == "focus"
    light = "#F0E8FF" if dark else "#FFFFFF"
    lower = "#8F91BE" if dark else "#8595BA"
    edge = colors.accent if state == "focus" else colors.rim
    if state == "focus" and not dark:
        edge = "#594988"
    border = max(2,round((1.65 if state=="focus" else 1)*scale*3)) if etched else 0
    for y in range(n):
        t = y / max(1,n-1)
        top = max(0, 1-t/(.19 if kind=="shell" else .36))**2 if sheen else 0
        tail = .14 if kind=="shell" else .28
        bottom = max(0, (t-1+tail)/tail)**2 if sheen else 0
        if kind == "quiet":
            fill = base
        else:
            amount = top * (0.19 if dark else 0.55) if kind=="shell" else top*.10
            if state == "active":
                amount = min(1,amount+.11)
            fill = mixed(base, light, amount) if not bottom else mixed(base, lower, bottom*.12)
        d.line((0,y,n,y),fill=fill)
    body = img.copy()
    if etched:
        for y in range(n):
            t = y/max(1,n-1)
            d.line((0,y,n,y),fill=mixed(edge,light,(1-t)**3*.56 if sheen else 0))
        inset = Image.new("L",(n,n))
        ImageDraw.Draw(inset).rounded_rectangle((border,border,n-1-border,n-1-border),max(0,rad-border),fill=255)
        img.paste(body,mask=inset)
    if state == "focus" and kind == "primary":
        pad = border + max(1,round(scale*3))
        d.rounded_rectangle((pad,pad,n-1-pad,n-1-pad),max(0,rad-pad),
                            outline=colors.on_accent,width=max(2,round(scale*3)))
    if sheen and kind in ("shell","field"):
        # Feather short reflections into the bevel; the typing area stays quiet.
        import math
        glints = Image.new("RGBA",(n,n))
        pen = ImageDraw.Draw(glints)
        inset_px = border + max(1,round(scale*2))
        for bbox, start, tint in (((inset_px,inset_px,2*rad,2*rad),188,(209,231,255)),
                                  ((n-2*rad,n-2*rad,n-1-inset_px,n-1-inset_px),9,(202,184,251))):
            for angle in range(0,76,4):
                alpha = round((140 if kind=="shell" else 92) * math.sin(math.pi*(angle+2)/78))
                pen.arc(bbox,start+angle,start+angle+4,fill=(*tint,alpha),width=max(2,round(scale*2)))
        img.paste(glints,mask=glints.getchannel("A"))
    if kind == "shell":
        outside = Image.new("RGBA",(n,n))
        outside.paste(img,(0,0),mask)
    else:
        outside = Image.new("RGB",(n,n),ink)
        outside.paste(img,mask=mask)
    return outside.resize((size,size),Image.Resampling.LANCZOS), round((radius+2)*scale)


def backdrop(hwnd, client, dark):
    """Request DWM transient acrylic behind the actual popup, including the control plate.

    Only the Tk child is alpha-composited. The trusted TkTopLevel root stays a
    regular redirected window, with its margins open to the system backdrop.
    """
    if not client or client == hwnd:
        return False
    dwm = ct.windll.dwmapi
    set_attr = native(dwm,"DwmSetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,ct.c_void_p,wt.DWORD)
    get_attr = native(dwm,"DwmGetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,ct.c_void_p,wt.DWORD)
    def attr(key, number):
        value = ct.c_int(number)
        return set_attr(hwnd,key,ct.byref(value),ct.sizeof(value)) == 0
    get_style = native(ct.windll.user32,"GetWindowLongPtrW",ct.c_ssize_t,wt.HWND,ct.c_int)
    set_style = native(ct.windll.user32,"SetWindowLongPtrW",ct.c_ssize_t,wt.HWND,ct.c_int,ct.c_ssize_t)
    alpha = native(ct.windll.user32,"SetLayeredWindowAttributes",wt.BOOL,wt.HWND,wt.DWORD,ct.c_ubyte,wt.DWORD)
    extend = native(dwm,"DwmExtendFrameIntoClientArea",ct.c_long,wt.HWND,ct.c_void_p)
    attr(20, int(dark))
    if not attr(38,3):  # DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW
        return False
    value = ct.c_int()
    style = get_style(client,-20)
    ok = False
    try:
        if get_attr(hwnd,38,ct.byref(value),4) or value.value != 3:
            return False
        if extend(hwnd,(ct.c_int*4)(-1,-1,-1,-1)):
            return False
        set_style(client,-20,style | 0x80000)  # WS_EX_LAYERED on child HWNDs, Windows 8+
        opacity = 218 if dark else 228
        if style & 0x80000 or not (get_style(client,-20) & 0x80000 and alpha(client,0,opacity,2)):
            return False
        read_alpha = native(ct.windll.user32,"GetLayeredWindowAttributes",wt.BOOL,wt.HWND,
                            ct.c_void_p,ct.POINTER(ct.c_ubyte),ct.POINTER(wt.DWORD))
        actual, flags = ct.c_ubyte(), wt.DWORD()
        if not read_alpha(client,None,ct.byref(actual),ct.byref(flags)) or actual.value!=opacity or not flags.value & 2:
            return False
        attr(33,2)  # DWMWCP_ROUND
        ok = True
        return True
    finally:
        if not ok:
            set_style(client,-20,style)
            extend(hwnd,(ct.c_int*4)(0,0,0,0))
            attr(38,1)  # DWMSBT_NONE


def round_window(hwnd, width, height, radius, inset=0):
    create = native(ct.windll.gdi32,"CreateRoundRectRgn",wt.HANDLE,ct.c_int,ct.c_int,ct.c_int,
                    ct.c_int,ct.c_int,ct.c_int)
    apply = native(ct.windll.user32,"SetWindowRgn",ct.c_int,wt.HWND,wt.HANDLE,wt.BOOL)
    region = create(inset,inset,width-inset+1,height-inset+1,radius*2,radius*2)
    if region and not apply(hwnd,region,True):
        native(ct.windll.gdi32,"DeleteObject",wt.BOOL,wt.HANDLE)(region)


class HighContrast(ct.Structure):
    _fields_ = [("size", wt.UINT), ("flags", wt.DWORD), ("scheme", wt.LPWSTR)]
