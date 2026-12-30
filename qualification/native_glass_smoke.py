"""Qualify the native Tk glass surfaces on an inactive Windows desktop with fixture data.

venv/Scripts/python.exe -I -B qualification/native_glass_smoke.py --record
"""
import argparse
from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from native_smoke import (APP, check, component_process, current_desktop, fixture_directory, fixture_env,
                          private_desktop, required, winfn)


class BitmapHeader(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("width", wt.LONG), ("height", wt.LONG),
                ("planes", wt.WORD), ("depth", wt.WORD), ("compression", wt.DWORD),
                ("bytes", wt.DWORD), ("xppm", wt.LONG), ("yppm", wt.LONG),
                ("used", wt.DWORD), ("important", wt.DWORD)]


def contrast(widget, foreground, background):
    def luminance(color):
        channels = [x / 65535 for x in widget.winfo_rgb(color)]
        linear = [(x / 12.92 if x <= .04045 else ((x + .055) / 1.055)**2.4) for x in channels]
        return sum(a*b for a,b in zip(linear, (.2126, .7152, .0722)))
    a, b = sorted(map(luminance, (foreground, background)))
    return round((b + .05) / (a + .05), 2)


def fixture_image(widget, desktop):
    """WM_PRINT only to the known owned widget, using an empty memory DC."""
    from PIL import Image
    check(current_desktop() == desktop and desktop.startswith("CapyMaterial_"), "Private desktop required")
    hwnd = widget.winfo_id()
    pid = wt.DWORD()
    required(winfn("user32", "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))(hwnd, ct.byref(pid)))
    check(pid.value == os.getpid(), "Can print fixture-owned windows only")
    width, height = widget.winfo_width(), widget.winfo_height()
    check(30 < width < 2600 and 12 < height < 1800, "Unmapped fixture widget")
    dc = required(winfn("gdi32","CreateCompatibleDC",wt.HDC,wt.HDC)(None))
    bits = ct.c_void_p()
    header = BitmapHeader(size=ct.sizeof(BitmapHeader),width=width,height=-height,planes=1,depth=32)
    create = winfn("gdi32","CreateDIBSection",wt.HBITMAP,wt.HDC,ct.c_void_p,wt.UINT,ct.POINTER(ct.c_void_p),wt.HANDLE,wt.DWORD)
    select = winfn("gdi32","SelectObject",wt.HANDLE,wt.HDC,wt.HANDLE)
    bm = old = None
    try:
        bm = required(create(dc,ct.byref(header),0,ct.byref(bits),None,0))
        old = required(select(dc,bm))
        required(winfn("user32","PrintWindow",wt.BOOL,wt.HWND,wt.HDC,wt.UINT)(hwnd,dc,3))
        winfn("gdi32","GdiFlush",wt.BOOL)()
        im = Image.frombytes("RGB",(width,height),ct.string_at(bits,width*height*4),"raw","BGRX")
        check(len(im.getcolors(width * height) or []) > 12, "Fixture window print was blank")
        return im
    finally:
        if old:
            select(dc,old)
        if bm:
            winfn("gdi32","DeleteObject",wt.BOOL,wt.HANDLE)(bm)
        winfn("gdi32","DeleteDC",wt.BOOL,wt.HDC)(dc)


def mini_recovery(bar, settle):
    """Hold two synthetic streams at the header boundary and complete them out of order."""
    import io
    import threading
    import urllib.error
    import minibar

    started = {name: threading.Event() for name in ("first", "second")}
    release = {name: threading.Event() for name in started}

    def request(path, body):
        check(path == "/api/quick", "Unexpected mini bar route")
        name = body["q"]
        if name == "locked":
            raise urllib.error.HTTPError("fixture", 423, "Locked", {}, None)
        started[name].set()
        check(release[name].wait(8), "Fixture response not released")
        response = io.BytesIO((json.dumps({"t": name + " answer"}) + "\n" +
                               json.dumps({"grounding": {"turn": name}}) + "\n").encode())
        response.headers = {"Content-Type": "application/x-ndjson", "X-Kind": "chat"}
        return response

    def until(predicate):
        deadline = time.monotonic() + 4
        while True:
            settle()
            if predicate():
                return
            check(time.monotonic() < deadline, "Mini bar did not reach the expected state")
            time.sleep(.01)

    finished = {name: threading.Event() for name in started}
    stream = bar._stream
    def observe_stream(body, replies):
        try:
            stream(body, replies)
        finally:
            if body["q"] in finished:
                finished[body["q"]].set()

    with patch.object(minibar, "_req", side_effect=request), patch.object(bar, "_stream", observe_stream):
        try:
            bar.show(file="Locked fixture.txt", ask="locked")
            until(lambda: not bar.busy)
            labels = [b.cget("text") for b in bar.btns.winfo_children()]
            check("Unlock with Windows Hello" in labels and "locked" in bar.out.get("1.0","end"),
                  "An initial lock response did not expose recovery")
            bar.show(file="First fixture.txt", ask="first")
            until(started["first"].is_set)
            bar.hide()
            bar.show(file="Second fixture.txt", ask="second")
            until(started["second"].is_set)
            bar.entry.insert(0, "My next fixture question")
            bar.out.focus_force()
            check(str(bar.out.cget("state")) == "disabled", "The streaming response can be edited")
            # The newer stream is still held when the obsolete reply arrives.
            release["first"].set()
            until(finished["first"].is_set)
            check(bar.busy and "first" not in bar.out.get("1.0","end") and bar.previous_turn is None,
                  "The earlier request replaced or completed the new request")
            release["second"].set()
            until(lambda: not bar.busy and "second answer" in bar.out.get("1.0","end"))
            check(bar.out.get("1.0","end-1c") == "second answer" and bar.previous_turn == "second",
                  "Stale answer or grounding in reopened bar")
            check(bar.entry.get() == "My next fixture question" and bar.w.focus_lastfor() == bar.out,
                  "Completing the stream erased the draft or moved keyboard focus")
            following = bar.out.tk_focusNext()
            bar.out.event_generate("<Tab>")
            settle()
            check(bar.w.focus_lastfor() == following and following != bar.out, "Tab trapped in the response")
            following.event_generate("<Shift-Tab>")
            settle()
            check(bar.w.focus_lastfor() == bar.out, "Shift-Tab skipped the read-only response")
        finally:
            for gate in release.values():
                gate.set()


def worker(tmp, desktop):
    check(current_desktop() == desktop and desktop.startswith("CapyMaterial_"), "Expected isolated desktop")
    check(Path(os.environ["MYRECALL_ROOT"]).resolve().is_relative_to(tmp), "Expected isolated profile")
    def offline(event, args):
        if event in {"socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"}:
            raise AssertionError("Unexpected network operation")
    sys.addaudithook(offline)
    sys.path.insert(0, str(APP))
    import tkinter as tk
    from tkinter import ttk
    from PIL import Image, ImageTk
    import clicktodo, livecaptions, minibar, nativeglass
    sys.modules["PIL.ImageGrab"] = None
    errors = []
    prefs = {"theme":"dark", "contrast":False, "transparency":True}
    setting = lambda: (prefs["contrast"], False, prefs["transparency"])
    captures = []
    report = {}
    def failed(kind, value, trace):
        errors.append(f"{kind.__name__}: {value}")

    with ExitStack() as seams:
        seams.enter_context(patch.object(nativeglass.glasswin, "windows_appearance", side_effect=setting))
        seams.enter_context(patch.object(nativeglass, "saved_theme", side_effect=lambda *_: prefs["theme"]))
        seams.enter_context(patch.object(minibar, "_screenshot_data_url", side_effect=AssertionError("Unexpected screen capture")))
        seams.enter_context(patch.object(clicktodo.mss, "MSS", side_effect=AssertionError("Unexpected screen capture")))
        seams.enter_context(patch.object(clicktodo, "ocr_lines", return_value=[]))
        seams.enter_context(patch.object(livecaptions.mr, "load_config", return_value={}))
        seams.enter_context(patch.object(livecaptions, "hotkey_thread", return_value=None))
        seams.enter_context(patch.object(livecaptions, "Engine", return_value=SimpleNamespace(stop=lambda: None)))
        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = failed
        app = clicktodo.App.__new__(clicktodo.App)
        app.root, app.cfg, app.q = root, {}, queue.Queue()
        app._api = lambda *_: {"call":{"prompt":{"app":"Fixture"}}}
        # Use the shipped public icon while every path containing preferences/data points at the fixture.
        bar = minibar.MiniBar(root)
        with patch.object(minibar, "ROOT", APP.parent):
            bar.show(file="Fixture brief.txt")
        app._pill("Listening to fixture audio")
        app.call_prompt("Fixture")
        synthetic = Image.new("RGB", (1100, 850), (47, 75, 109))
        overlay = clicktodo.Overlay(app, synthetic, {"width":1100, "height":850, "left":0, "top":0})
        box = (30, 50, 115, 85)
        overlay.show(box, final=True)
        overlay.open_panel(box, "The fixture forecast is clear.")
        panel = overlay.panel
        captions = livecaptions.CaptionBar()
        captions.root.report_callback_exception = failed
        captions.root.deiconify()
        captions.lines = {1:{"orig":"The fixture forecast is clear.", "trans":None, "lang":"en"}}
        captions.order = [1]
        captions.partial, captions.status = "The next line is arriving.", "live"
        captions.render()

        def settle():
            root.update()
            captions.root.update()
            check(not errors, "Tk callback errors: " + str(errors))

        settle()
        owners = {"minibar":bar.w, "actions":panel.frame, "captions":captions.root,
                  "voice":app.pill, "meeting":app.cp}
        skins = {name:widget._capy_surface for name, widget in owners.items()}
        check(all(w.winfo_viewable() for w in owners.values()), "An app surface was not mapped")
        report["native_acrylic"] = {k:v.backdrop_active for k,v in skins.items()}
        check(not skins["actions"].backdrop_active and not skins["captions"].backdrop_active,
              "Caption text or selection canvas used native alpha")
        expected = synthetic.crop((26,46,119,89))
        check(ImageTk.getimage(overlay.crop_tk).convert("RGB").tobytes() == expected.tobytes(),
              "Selection pixels changed")
        check(captions.text.get("1.0","end").strip().endswith(captions.partial), "Caption content missing")
        check(str(captions.text.cget("state")) == "disabled", "Transcript should remain read-only")
        check(float(captions.root.attributes("-alpha")) == 1, "Caption text became transparent")
        check("Fixture brief.txt" in bar.file_label.cget("text") and bar.file_label.winfo_ismapped(),
              "File context did not survive the material treatment")
        check(0 <= panel.frame.winfo_y() <= 850 - panel.frame.winfo_height(), "Action panel clipped vertically")
        report["selection_pixels_equal"] = True
        report["captions_opaque"] = True

        bar.file, bar.shot = None, "synthetic"
        bar._reset()
        bar.chip.focus_force()
        settle()
        bar.chip.event_generate("<Return>")
        check(bar.use_shot, "Keyboard activation did not toggle screen scope")
        bar.shot, bar.file = None, "Fixture brief.txt"
        bar._reset()

        def controls(w):
            yield w
            for child in w.winfo_children():
                yield from controls(child)
        modes = {}
        for name, light, high, transparent in (("dark",False,False,True), ("light",True,False,True),
                                                ("reduced",False,False,False), ("high_contrast",False,True,True)):
            prefs.update(theme="light" if light else "dark", contrast=high, transparency=transparent)
            for skin in skins.values():
                skin.refresh()
            settle()
            p = captions.skin.material
            caption_contrasts = {tag:contrast(captions.text,captions.text.tag_cget(tag,"foreground"),
                                              captions.text.cget("bg")) for tag in ("main","orig","partial")}
            if not high:
                check(all(x >= 4.5 for x in caption_contrasts.values()), "Caption contrast failed")
                check(contrast(bar.w, p.muted, p.surface) >= 4.5 and contrast(bar.w, p.accent_text,p.accent) >= 4.5,
                      "Control text contrast failed")
            buttons = [w for owner in owners.values() for w in controls(owner) if isinstance(w,ttk.Button)]
            check(all(w.cget("takefocus") for w in buttons), "An action lost keyboard traversal")
            if high:
                check(all(w.cget("style") == "TButton" for w in buttons), "Expected system button style")
            if high or not transparent:
                check(not any(skin.backdrop_active for skin in skins.values()), "Opaque system preference was ignored")
            for widget in [panel.src, panel.out, captions.text, bar.entry]:
                check(widget.winfo_width() > 30 and widget.winfo_height() > 10, "Field clipped")
            if name in ("dark", "light"):
                captures.append({key:fixture_image(w,desktop) for key,w in owners.items()})
            modes[name] = {"caption_contrast":caption_contrasts, "focusable_buttons":len(buttons)}
        report["themes"] = modes
        report["fixture_dpi"] = round(bar.w.winfo_fpixels("1i"))
        with patch.object(nativeglass.glasswin, "backdrop", return_value=False) as unsupported:
            prefs.update(theme="dark", contrast=False, transparency=True)
            for skin in skins.values():
                skin.refresh()
            settle()
            check(unsupported.call_count >= 3 and not any(skin.backdrop_active for skin in skins.values()),
                  "Compositor rejection did not yield the solid material")
            check(bar.entry.get() == "" and panel.text() == "The fixture forecast is clear.",
                  "Compositor rejection changed field content")
            report["unsupported_compositor_fallback"] = True
        later = next(w for w in controls(app.cp) if isinstance(w,ttk.Button) and w.cget("text") == "Not now")
        later.focus_force()
        settle()
        later.event_generate("<Return>")
        check(app.cp is None, "Meeting prompt did not accept keyboard dismissal")
        report["keyboard_actions"] = ["minibar screen scope", "meeting Not now"]
        mini_recovery(bar, settle)
        report["mini_recovery"] = ["first request locked", "reopen during stream", "draft and focus retained"]
        captions.root.destroy()
        root.destroy()
        check(not errors, "Tk callback errors: " + str(errors))

    # All panels below are window-only prints from the synthetic desktop.
    columns = []
    for images in captures:
        width = max(im.width for im in images.values())
        height = sum(im.height for im in images.values()) + 12 * (len(images)-1)
        column = Image.new("RGB", (width,height), "#111322")
        y = 0
        for im in images.values():
            column.paste(im, (0,y))
            y += im.height + 12
        columns.append(column)
    sheet = Image.new("RGB",(sum(i.width for i in columns)+16,max(i.height for i in columns)), "#111322")
    x = 0
    for col in columns:
        sheet.paste(col,(x,0))
        x += col.width+16
    sheet.save(tmp / "preview.png")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record",action="store_true")
    parser.add_argument("--worker",nargs=2)
    args = parser.parse_args()
    if args.worker:
        tmp, desktop = Path(args.worker[0]).resolve(), args.worker[1]
        try:
            result = {"passed":True, **worker(tmp,desktop)}
        except Exception as exc:
            import traceback
            result = {"passed":False,"error":type(exc).__name__+": "+str(exc),"trace":traceback.format_exc()}
        data = tmp/"out.json"
        data.with_suffix(".tmp").write_text(json.dumps(result), encoding="utf-8")
        data.with_suffix(".tmp").replace(data)
        return
    with fixture_directory() as tmp:
        desktop = "CapyMaterial_"+uuid.uuid4().hex
        env = fixture_env(tmp)
        argv = [sys.executable,"-I","-B",__file__,"--worker",tmp,desktop]
        with private_desktop(desktop), component_process(argv,env,tmp,desktop) as alive:
            deadline = time.monotonic()+70
            while not (tmp/"out.json").exists():
                check(alive() and time.monotonic()<deadline,"Fixture worker did not complete")
                time.sleep(.05)
            result = json.loads((tmp/"out.json").read_text(encoding="utf-8"))
        print(json.dumps(result,indent=2))
        check(result["passed"],"Native glass qualification failed")
        if args.record:
            result.update(utc=datetime.now(timezone.utc).isoformat(), preview="native-glass-preview.png",
                          fixture="Inactive private desktop. Synthetic selection, captions, voice, and meeting state. "
                                  "Preferences injected in memory. No capture, hotkey registration, audio, network, or model.")
            out = HERE/"results"
            (out/"native-glass-smoke.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
            (out/"native-glass-preview.png").write_bytes((tmp/"preview.png").read_bytes())


if __name__ == "__main__":
    main()
