"""Synthetic Active Overlay checks. Run --native-smoke for the private Windows desktop fixture."""
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import activeoverlay as ao

BASE = ao.BASE
T = ao.Target(-230, 45, 0x100234567, 712)
STATUS = dict(locked=False, enabled=True, screen_aware=True, command_id=0, command="idle", helper_pid=22)


class ActiveOverlayTests(unittest.TestCase):
    def setUp(self):
        self.ui = Mock()
        self.ui.pointer.return_value = ((T.x,T.y), (-1200,-100,0,900), 50)
        self.ui.on_sprite.return_value = False
        self.ui.target_at.return_value = T
        self.ui.prepare.return_value = True
        self.send = Mock()
        self.o = ao.Overlay(self.ui, self.send, 22)

    def opened(self):
        self.o.status(dict(STATUS, command="prompt"))
        self.assertEqual(self.o.target,T)

    @unittest.skipUnless(sys.platform == "win32", "Win32 named mutex (ctypes.set_last_error)")
    def test_singleton_reacquires_after_old_child_and_bounds_its_wait(self):
        create=Mock(side_effect=(71,72,73))
        close,wait=Mock(),Mock()
        self.assertEqual(ao.acquire_instance(create,close,Mock(side_effect=(183,183,0)),wait),73)
        self.assertEqual([c.args for c in close.call_args_list],[(71,),(72,)])
        self.assertEqual(wait.call_count,2)
        close.reset_mock()
        wait.reset_mock()
        self.assertIsNone(ao.acquire_instance(Mock(return_value=44),close,lambda:183,wait))
        self.assertEqual(close.call_count,25)
        self.assertEqual(wait.call_count,24)

    def test_signed_bounds_catch_and_stationary_grace(self):
        f = ao.Follow()
        a = (-1920,-200,0,790)
        p,_ = f.place((-900,100),a,75,0)
        for pt,now in (((-890,110),.05),(p,.25),(p,.9)):
            self.assertEqual(f.place(pt,a,75,now),(p,True))
        q,held = f.place((-5,785),a,75,2)
        self.assertFalse(held)
        self.assertLessEqual(q[0]+75,0)
        self.assertLessEqual(q[1]+75,790)
        self.assertEqual(ao.anchored((-1919,-200),a,400,300,10),(-1909,-190))
        self.assertEqual(f.place((5,0),(0,0,1600,900),50,3)[0],(27,22))

    def test_no_follow_traffic_and_freeze_before_click(self):
        self.o.status(STATUS)
        self.o.tick(1)
        self.ui.on_sprite.return_value = True
        self.ui.target_at.return_value = None
        self.o.open()
        self.o.tick(2)
        self.send.assert_not_called()
        self.o.action("ask","  synthetic?  ")
        gen,k,path,body = self.send.call_args.args
        self.assertEqual((k,path,body),("ask",BASE+"ask",T.body("synthetic?")))
        self.o.action("ask","duplicate")
        self.assertEqual(self.send.call_count,1)
        self.o.reply(gen,k,{"answer":"fixture answer"})
        self.assertEqual(self.o.message,"fixture answer")
        self.ui.show_panel.assert_called_with(False)

    def test_commands_lock_offline_and_instance_replacement(self):
        self.o.status(dict(STATUS, command="toggle"))
        self.assertEqual(self.o.mode,"panel")
        self.o.status(dict(STATUS, command="toggle"))
        self.assertEqual(self.o.mode,"panel")
        self.o.action("ask","example")
        stale=self.o.generation
        self.o.status(dict(STATUS, locked=True))
        self.o.reply(stale,"ask",{"answer":"late"})
        self.assertEqual((self.o.mode,self.o.target,self.o.message),("hidden",None,""))
        self.o.status(dict(STATUS, command_id=1,command="prompt"))
        self.o.status(ConnectionError())
        self.assertEqual(self.o.mode,"hidden")
        self.o.status(ConnectionError())
        self.ui.quit.assert_not_called()
        self.o.status(ConnectionError())
        self.ui.quit.assert_called_once()
        for status in (dict(STATUS,enabled=False),dict(STATUS,helper_pid=23)):
            self.ui.quit.reset_mock()
            self.o.status(status)
            self.ui.quit.assert_called_once()

    def test_screen_off_private_locked_and_no_target(self):
        self.o.status(dict(STATUS, command="prompt",screen_aware=False))
        self.o.action("ask","q")
        self.send.assert_not_called()
        self.assertIn("off",self.o.message)
        self.o.status(dict(STATUS, command_id=1,command="prompt"))
        self.o.action("ask","q")
        self.o.reply(self.o.generation,"ask",ao.HubError(403,"Excluded fixture window"))
        self.assertIn("Excluded",self.o.message)
        self.assertIsNone(self.o.target)
        self.o.action("dismiss")
        self.o.open()
        self.o.action("act","do this")
        self.o.reply(self.o.generation,"act",ao.HubError(423,"locked"))
        self.assertTrue(self.o.locked)
        self.assertIsNone(self.o.target)
        self.assertIn("locked",self.o.message)

    def test_first_probe_is_early_only_for_an_unsettled_new_run(self):
        self.opened()
        self.o.action("act", "fixture task")
        gen = self.o.generation
        thinking = {"run_id": "ours", "state": "thinking"}
        with patch.object(ao.time, "monotonic", return_value=10):
            self.o.reply(gen, "act", thinking)
        self.send.reset_mock()
        self.o.tick(10.05)
        self.send.assert_not_called()
        self.o.tick(10.07)
        self.o.tick(11)
        self.send.assert_called_once_with(gen, "poll", ao.AGENT+"status", None)

        with patch.object(ao.time, "monotonic", return_value=11):
            self.o.reply(gen, "poll", thinking)
        self.o.tick(11.6)
        self.assertEqual(self.send.call_count, 1)
        self.o.tick(11.71)
        self.assertEqual(self.send.call_count, 2)
        self.o.action("dismiss")
        self.o.reply(gen, "poll", dict(thinking, pending={"id": "old", "describe": "Old proposal"}))
        self.assertIsNone(self.o.pending)

        self.o.open()
        self.o.action("act", "already pending")
        with patch.object(ao.time, "monotonic", return_value=12):
            self.o.reply(self.o.generation, "act", dict(thinking, state="waiting",
                         pending={"id": "new", "describe": "New proposal"}))
        self.send.reset_mock()
        self.o.tick(12.6)
        self.send.assert_not_called()
        self.assertEqual(self.o.pending["id"], "new")

    def test_only_issued_run_and_displayed_approval(self):
        self.opened()
        self.o.action("act","fixture task")
        status={"run_id":"ours","state":"waiting","pending":{"id":"ours:1","describe":"Set fixture value"}}
        self.o.reply(self.o.generation,"act",status)
        self.assertIn("Set fixture",self.o.message)
        self.o.tick(1e30)
        poll_gen=self.o.generation
        self.o.action("approve")
        self.assertEqual(self.send.call_args.args[1:],("decide",ao.AGENT+"decide",
                         {"run_id":"ours","decision_id":"ours:1","approve":True}))
        self.o.reply(poll_gen,"poll",status)
        self.assertIsNone(self.o.pending)
        self.o.reply(self.o.generation,"decide",dict(status,pending={"kind":"question","id":"ours:2","question":"Which?"}))
        self.o.action("answer","Synthetic")
        self.assertEqual(self.send.call_args.args[-1],dict(run_id="ours",decision_id="ours:2",approve=True,answer="Synthetic"))
        self.o.reply(self.o.generation,"decide",{"run_id":"other","summary":"unrelated private data"})
        self.assertIsNone(self.o.run)
        self.assertNotIn("private",self.o.message)
        count=self.send.call_count
        self.o.action("stop")
        self.o.tick(1e30)
        self.assertEqual(self.send.call_count,count)

    def test_dismiss_blocks_late_answer_and_unchanged_target_gate(self):
        self.opened()
        self.ui.prepare.return_value = False
        self.o.action("act","fixture")
        self.send.assert_not_called()
        self.assertIsNone(self.o.target)
        self.o.action("hide")
        self.o.open()
        self.ui.prepare.return_value = True
        self.o.action("ask","test")
        gen=self.o.generation
        self.o.action("dismiss")
        self.o.reply(gen,"ask",{"answer":"stale"})
        self.assertNotIn("stale",self.o.message)

    def test_handoff_never_activates_over_a_third_party(self):
        for foreground,at,allowed,count in [
                ([41],True,False,0), ([20,41,41],True,False,0),
                ([20,20,T.hwnd],True,True,1), ([20],False,False,0),
                ([T.hwnd,41],True,False,0), ([T.hwnd,T.hwnd],True,True,0)]:
            activate=Mock()
            result=ao.handoff(T,20,Mock(side_effect=foreground),lambda t:at,Mock(),activate)
            self.assertEqual(result,allowed)
            self.assertEqual(activate.call_count,count)

    def test_cancel_only_owned_run_for_each_exit(self):
        for exit_kind in ("dismiss","hide","locked","disabled","replaced","agent","offline"):
            with self.subTest(exit=exit_kind):
                self.setUp()
                self.opened()
                self.o.action("act","synthetic")
                self.o.reply(self.o.generation,"act",{"run_id":"pointed","state":"waiting",
                              "pending":{"id":"decision","describe":"Proposed fixture edit"}})
                self.send.reset_mock()
                if exit_kind in ("locked","disabled","replaced"):
                    changed={"locked":{"locked":True},"disabled":{"enabled":False},
                             "replaced":{"helper_pid":23}}[exit_kind]
                    self.o.status(dict(STATUS,**changed))
                elif exit_kind=="offline":
                    self.o.status(ConnectionError())
                else:
                    self.o.action(exit_kind)
                stops=[c.args[3] for c in self.send.call_args_list if c.args[2]==ao.AGENT+"stop"]
                self.assertEqual(stops,[{"run_id":"pointed"}])
                self.assertIsNone(self.o.pending)

    def test_late_act_is_cancelled_without_affecting_reopened_panel(self):
        self.opened()
        self.o.action("act","first")
        old=self.o.generation
        self.o.action("dismiss")
        self.o.open()
        self.o.action("act","second")
        self.o.reply(self.o.generation,"act",{"run_id":"new","state":"thinking"})
        self.send.reset_mock()
        self.o.reply(old,"act",{"run_id":"old","state":"waiting"})
        self.assertEqual(self.send.call_args.args[1:],("release",ao.AGENT+"stop",{"run_id":"old"}))
        self.assertEqual(self.o.run,"new")
        self.o.reply(old,"poll",{"run_id":"unrelated","state":"waiting"})
        self.assertEqual(self.send.call_count,1)

    def test_glass_contrast_and_material_caps(self):
        from PIL import ImageColor
        def luminance(rgb):
            def linear(c):
                value=c/255
                return value/12.92 if value<=.04045 else ((value+.055)/1.055)**2.4
            return sum(k*linear(c) for k,c in zip((.2126,.7152,.0722),rgb))
        for theme in ("light","dark"):
            p=ao.panel_palette(theme,False,False)
            for fg,bg in ((p.text,p.well),(p.muted,p.body),(p.on_accent,p.accent)):
                for under in (0,255):
                    opacity=218/255 if theme=="dark" else 228/255
                    def lum(color):
                        return luminance([opacity*c+(1-opacity)*under for c in ImageColor.getrgb(color)])
                    a,b=sorted((lum(fg),lum(bg)))
                    self.assertGreater((b+.05)/(a+.05),4.5)
            for scale in (1,1.5,2):
                sheen,cap=ao.glass_image("shell",p,scale,True)
                solid,_=ao.glass_image("shell",p,scale,False)
                self.assertEqual(sheen.getpixel((0,0))[3],0)
                self.assertLess(cap*2,sheen.width)
                self.assertNotEqual(sheen.tobytes(),solid.tobytes())
                self.assertEqual(solid.getpixel((solid.width//2,solid.height//2))[:3], ImageColor.getrgb(p.body))
                normal,_=ao.glass_image("field",p,scale,True)
                focus,_=ao.glass_image("field",p,scale,True,"focus")
                self.assertNotEqual(normal.tobytes(),focus.tobytes())

    def test_theme_preferences_and_windows_contrast(self):
        dark = ao.panel_palette("dark",False,True)
        light = ao.panel_palette("light",False,False)
        self.assertEqual(ao.panel_palette("auto",False,True),light)
        self.assertEqual(ao.panel_palette("auto",False,False),dark)
        self.assertIsNone(ao.panel_palette("dark",True,False))
        self.assertNotEqual(light,dark)
        with tempfile.TemporaryDirectory() as tmp:
            prefs=Path(tmp)/"config.json"
            hub=ao.Hub(Path(tmp))
            self.assertEqual(hub.preferred_theme(),"auto")
            prefs.write_text('{"theme":"light"}')
            self.assertEqual(hub.preferred_theme(),"light")

    def test_full_app_handoffs_carry_only_the_selected_view(self):
        self.opened()
        for kind,body in (("hub",{}),("prefs",{"view":"prefs"}),("agent",{"view":"agent"})):
            self.o.action(kind,"fixture text must stay here")
            self.assertEqual(self.send.call_args.args[1:],("hub",BASE+"hub",body))

    def test_no_config_writes_and_authenticated_local_envelope(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/"data").mkdir()
            (root/"data/token.txt").write_text("synthetic-token")
            hub=ao.Hub(root)
            self.assertFalse((root/"config.json").exists())
            from io import BytesIO
            with patch.object(ao.hubipc,"open_request",return_value=BytesIO(b'{"ok":true}')) as op:
                self.assertTrue(ao.register(hub,"fixture-instance",55))
                req=op.call_args.args[0]
                self.assertEqual(req.full_url,"http://127.0.0.1:18200/api/active-overlay/register")
                self.assertEqual(json.loads(req.data),dict(instance="fixture-instance",pid=55))
                self.assertEqual({k.lower():v for k,v in req.header_items()}["x-myrecall-token"],"synthetic-token")
            self.assertFalse(ao.register(Mock(),"",55))


def qualification():
    sys.path.insert(0,str(ROOT/"qualification"))
    import native_smoke
    return native_smoke


def verify_panel_identity(ui):
    ns = qualification()
    title = ct.create_unicode_buffer(160)
    cls = ct.create_unicode_buffer(80)
    panel = ui.hwnd()
    ns.winfn("user32","GetWindowTextW",ct.c_int,wt.HWND,wt.LPWSTR,ct.c_int)(panel,title,len(title))
    ns.winfn("user32","GetClassNameW",ct.c_int,wt.HWND,wt.LPWSTR,ct.c_int)(panel,cls,len(cls))
    ns.check(cls.value=="TkTopLevel" and title.value==ao.TITLE,"Trusted wrapper class/title changed")
    return panel


def print_fixture_panel(desktop, ui, destination):
    from PIL import Image
    ns = qualification()
    ns.check(desktop.startswith("CapySmoke-") and desktop == ns.current_desktop(), "Private desktop required")
    panel = ui.hwnd()
    ns.check(panel and ui.win.pid(panel) == os.getpid() and ui.panel.title() == ao.TITLE, "Expected own fixture panel")
    ns.winfn("user32","RedrawWindow",wt.BOOL,wt.HWND,ct.c_void_p,wt.HANDLE,wt.UINT)(
        panel,None,None,0x0585)  # INVALIDATE | ERASE | ALLCHILDREN | UPDATENOW | FRAME
    rect = wt.RECT()
    ns.required(ns.winfn("user32","GetWindowRect",wt.BOOL,wt.HWND,ct.POINTER(wt.RECT))(panel,ct.byref(rect)))
    w,h = rect.right-rect.left,rect.bottom-rect.top
    ns.check(80 < w <= 2000 and 60 < h <= 1600, "Unexpected fixture panel dimensions")
    dc = ns.required(ui.win.dc(None))
    bmp = old = None
    try:
        header = ao.BitmapHeader(size=ct.sizeof(ao.BitmapHeader),width=w,height=-h,planes=1,depth=32)
        bits = ct.c_void_p()
        bmp = ns.required(ui.win.dib(dc,ct.byref(header),0,ct.byref(bits),None,0))
        old = ui.win.select(dc,bmp)
        # PrintWindow asks exactly this HWND to paint into the otherwise empty memory DC.
        if not ns.winfn("user32","PrintWindow",wt.BOOL,wt.HWND,wt.HDC,wt.UINT)(panel,dc,2):
            return False
        image = Image.frombytes("RGB",(w,h),ct.string_at(bits,w*h*4),"raw","BGRX")
        client = image.crop((5,h//3,w-5,h-8))
        if len(client.getcolors(w*h) or []) < 20:
            return False
        # PrintWindow can paint the rectangular backing store outside a shaped
        # HWND. Retain alpha only from this same window's actual USER region.
        region=ns.winfn("gdi32","CreateRectRgn",wt.HANDLE,ct.c_int,ct.c_int,ct.c_int,ct.c_int)(0,0,0,0)
        try:
            if ns.winfn("user32","GetWindowRgn",ct.c_int,wt.HWND,wt.HANDLE)(panel,region)>1:
                data=ns.winfn("gdi32","GetRegionData",wt.DWORD,wt.HANDLE,wt.DWORD,ct.c_void_p)
                buffer=ct.create_string_buffer(data(region,0,None))
                if data(region,len(buffer),buffer):
                    from PIL import ImageDraw
                    header=(wt.DWORD*4).from_buffer(buffer)
                    rects=(wt.RECT*header[2]).from_buffer(buffer,header[0])
                    alpha=Image.new("L",image.size)
                    draw=ImageDraw.Draw(alpha)
                    for rect in rects:
                        draw.rectangle((rect.left,rect.top,rect.right-1,rect.bottom-1),fill=255)
                    image.putalpha(alpha)
        finally:
            ui.win.del_obj(region)
        image.save(destination)
        return True
    finally:
        if old:
            ui.win.select(dc,old)
        if bmp:
            ui.win.del_obj(bmp)
        ui.win.del_dc(dc)


def fixture_child(role):
    # Verify the assigned desktop before loading any GUI or calling a user32 window API.
    ns=qualification()
    desktop=os.environ["CAPY_DESKTOP"]
    ns.check(desktop.startswith("CapySmoke-") and ns.current_desktop()==desktop, "Private fixture desktop required")
    tmp=Path(os.environ["CAPY_TEST_TEMP"])
    ns.check(Path(os.environ["MYRECALL_ROOT"]).resolve().is_relative_to(tmp.resolve()), "Temporary profile required")
    sys.modules["mss"]=None
    sys.modules["PIL.ImageGrab"]=None
    import tkinter as tk
    win=ao.Windows()
    if role=="target":
        root=tk.Tk()
        root.title("Synthetic overlay target")
        root.geometry("320x210+80+80")
        tk.Label(root,text="Public test surface").pack()
        root.update()
        hwnd=win.ancestor(root.winfo_id(),2)
        point=(root.winfo_rootx()+50,root.winfo_rooty()+60)
        ns.check(win.window_at(point)==hwnd, "Fixture point missed the synthetic target")
        (tmp/"target.json").write_text(json.dumps([hwnd,os.getpid(),point]))
        root.mainloop()
        return

    from contextlib import ExitStack
    import traceback
    import threading
    hwnd,pid,point=json.loads((tmp/"target.json").read_text())
    point=tuple(point)
    ns.check(win.pid(hwnd)==pid and win.window_at(point)==hwnd, "Target must belong to the fixture child")
    status=dict(STATUS,helper_pid=os.getpid())
    fake=Mock()
    fake.preferred_theme.return_value="dark"
    calls=[]
    release_answer=threading.Event()
    pending={"run_id":"fixture-run","state":"waiting","pending":{"kind":"approval","id":"fixture-step","describe":"Approve the fixture change"}}
    def api(path,body=None):
        calls.append(path)
        if path==BASE+"status":
            return dict(status)
        if path==BASE+"register":
            ns.check(body=={"instance":"isolated","pid":os.getpid()}, "Registration mismatch")
            return {"ok":True}
        if path in (BASE+"ask",BASE+"act"):
            ns.check(body==ao.Target(*point,hwnd,pid).body("Fixture question"),"Unexpected contextual request")
            if path==BASE+"ask":
                ns.check(release_answer.wait(8),"Fixture response wait expired")
                return {"answer":"Fixture answer"}
            return pending
        if path==ao.AGENT+"status":
            return pending
        if path==ao.AGENT+"decide":
            ns.check(body=={"run_id":"fixture-run","decision_id":"fixture-step","approve":True},"Incorrect approval scope")
            return {"run_id":"fixture-run","state":"done","outcome":"verified","summary":"Fixture complete"}
        raise AssertionError("Unexpected fixture route "+path)
    fake.request.side_effect=api
    real=ao.Desktop
    result=[]
    class ObservedDesktop(real):
        def __init__(self, win, root):
            super().__init__(win,root)
            self.stage=self.proof_phase=0
            self.read_appearance=lambda:(False,False,True)
            self.deadline=time.monotonic()+25
            self.win.point=lambda:point
            # The private desktop is deliberately never switched to the input
            # desktop. Simulate foreground ownership, but resolve the target
            # HWND/PID at the signed point through the real Win32 hit test.
            self.fixture_foreground=hwnd
            self.win.foreground=lambda:self.fixture_foreground
            def activate_fixture_only(window):
                ns.check(window==hwnd or (self.panel and window==self.hwnd()),"Unknown fixture foreground")
                self.fixture_foreground=window
                return True
            self.win.activate=activate_fixture_only
            def report(exc,value,tb):
                (tmp/"failed.txt").write_text("".join(traceback.format_exception(exc,value,tb)),encoding="utf-8")
                self.quit()
            self.root.report_callback_exception=report
            self.root.after(60,self.drive)
        def clear(self):
            previous=self.hwnd()
            super().clear()
            if previous and self.fixture_foreground==previous:
                self.fixture_foreground=hwnd

        def drive(self):
            try:
                ns.check(time.monotonic()<self.deadline,f"Timed out at fixture stage {self.stage}; mode={self.controller.mode}; panel={bool(self.panel)}")
                c=self.controller
                if self.stage==0 and c.mode=="follow" and self.last_pos:
                    ns.check(c.candidate==ao.Target(*point,hwnd,pid),"Did not resolve synthetic HWND/PID")
                    msg=ns.winfn("user32","SendMessageW",ct.c_ssize_t,wt.HWND,wt.UINT,ct.c_size_t,ct.c_ssize_t)
                    ns.check(msg(self.sprite,0x21,0,0)==3,"Sprite activated on click")
                    msg(self.sprite,0x201,1,0)
                    msg(self.sprite,0x202,0,0)
                    self.stage+=1
                elif self.stage==1 and self.panel and self.panel.winfo_viewable():
                    ns.check(c.target==ao.Target(*point,hwnd,pid),"Click lost frozen target")
                    if not hasattr(self,"settled"):
                        self.settled=True
                        self.root.after(350,self.drive)
                        return
                    for key in ("ask","act","dismiss","hide"):
                        button=self.buttons[key]
                        ns.check(button.winfo_viewable() and not button.instate(["disabled"]),
                                 f"{key}: {button.winfo_manager()} {button.winfo_geometry()} {button.state()} "
                                 f"mapped={button.winfo_ismapped()} parent={button.master.winfo_geometry()}")
                    traversal=set()
                    widget=self.entry
                    for _ in range(20):
                        widget=widget.tk_focusNext()
                        if str(widget) in traversal:
                            break
                        traversal.add(str(widget))
                    ns.check(all(str(w) in traversal for w in (self.entry,self.more,self.buttons["ask"],
                             self.buttons["act"],self.buttons["dismiss"],self.buttons["hide"])),
                             "An initial control is missing from keyboard traversal")
                    ns.check(not self.output.winfo_ismapped() and not c.message,"Redundant initial response area")
                    preview=os.environ.get("CAPY_FIXTURE_PREVIEW")=="1"
                    def capture(name):
                        if preview:
                            ns.check(print_fixture_panel(desktop,self,tmp/name),"Blank fixture capture: "+name)
                    handle=verify_panel_identity(self)
                    if self.proof_phase==0:
                        self.probe=self.material
                        self.original_panel=handle
                        if self.probe=="acrylic":
                            kind=ct.c_int()
                            ns.check(ns.winfn("dwmapi","DwmGetWindowAttribute",ct.c_long,wt.HWND,wt.DWORD,
                                              ct.c_void_p,wt.DWORD)(handle,38,ct.byref(kind),4)==0 and kind.value==3,
                                     "Missing system backdrop")
                            capture("native.png")
                        self.entry.insert(0,"What does this button do?")
                        self.apply_backdrop=lambda *args:False  # unsupported compositor simulation
                        self.read_theme=lambda:"light"
                    elif self.proof_phase==1:
                        ns.check(self.material=="fallback" and self.entry.get()=="What does this button do?","Light fallback lost draft")
                        capture("light.png")
                        self.entry.delete(0,"end")
                        self.read_theme=lambda:"dark"
                    elif self.proof_phase==2:
                        ns.check(self.material=="fallback" and handle==self.original_panel,"Dark fallback changed root")
                        capture("panel.png")
                        self.read_appearance=lambda:(False,False,False)
                    elif self.proof_phase==3:
                        ns.check(self.material=="opaque","Reduced transparency ignored")
                        self.read_appearance=lambda:(True,False,True)
                    elif self.proof_phase==4:
                        ns.check(self.material=="contrast" and self.colors is None,"High contrast ignored")
                        self.read_appearance=lambda:(False,False,True)
                    if self.proof_phase<5:
                        self.proof_phase+=1
                        self.refresh_material()
                        ns.check(c.target==ao.Target(*point,hwnd,pid) and self.hwnd()==self.original_panel,
                                 "Appearance change replaced target or wrapper")
                        self.root.after(200,self.drive)
                        return
                    self.entry.insert(0,"discard on lock")
                    self.buttons["dismiss"].invoke()
                    ns.check(c.mode=="follow" and self.panel is None,"Dismiss failed")
                    status.update(command_id=1,command="prompt")
                    self.stage+=1
                elif self.stage==2 and self.panel:
                    self.entry.insert(0,"synthetic draft")
                    c.message="synthetic answer"
                    c.render()
                    status["locked"]=True
                    self.stage+=1
                elif self.stage==3 and c.locked:
                    ns.check(self.panel is None and c.target is None and not c.message,"Lock retained content")
                    status.update(locked=False,command_id=2,command="prompt")
                    self.stage+=1
                elif self.stage==4 and self.panel:
                    ns.check(not self.entry.get() and "synthetic answer" not in self.output.get("1.0","end"),"Draft or answer resurfaced")
                    self.entry.insert(0,"Fixture question")
                    self.buttons["ask"].invoke()
                    ns.check(c.busy=="ask","Ask button failed to submit: "+c.message)
                    status.update(command_id=3,command="prompt")
                    self.stage+=1
                elif self.stage==5 and c.last_command==3 and c.busy=="ask":
                    ns.check("Waiting" in self.output.get("1.0","end") and self.fixture_foreground==hwnd,
                             "Pending response was inaccessible or activated")
                    release_answer.set()
                    self.stage+=1
                elif self.stage==6 and c.message=="Fixture answer":
                    ns.check(self.output.get("1.0","end-1c")=="Fixture answer","Answer missing")
                    self.buttons["act"].invoke()
                    self.stage+=1
                elif self.stage==7 and c.pending and self.buttons["approve"].winfo_viewable():
                    ns.check("Approve the fixture change" in c.message,
                             "Missing pending approval")
                    if not hasattr(self,"approval_settled"):
                        self.approval_settled=True
                        self.root.after(180,self.drive)
                        return
                    if os.environ.get("CAPY_FIXTURE_PREVIEW")=="1":
                        ns.check(print_fixture_panel(desktop,self,tmp/"approval.png"),"Blank approval")
                    # Reopening a review should put keyboard focus on the proposal.
                    # It must take a distinct user action to approve it.
                    self.panel.focus_force()
                    c.open()
                    ns.check(self.panel.focus_lastfor() == self.output, "Review reopened on the disabled question field")
                    ns.check(self.output.get("1.0","end-1c") == c.message and c.pending,
                             "Reading the proposal changed its pending decision")
                    self.buttons["approve"].invoke()
                    self.stage+=1
                elif self.stage==8 and c.message=="Fixture complete":
                    self.buttons["hide"].invoke()
                    ns.check(c.mode=="hidden" and self.panel is None,"Hide failed")
                    result.append(f"Tk {self.root.tk.call('info','patchlevel')}; {self.probe} probe, light/dark fallback, opaque, high contrast; trusted root, click, lock, Ask, Act, approval, hide")
                    status["enabled"]=False
                    return
                self.root.after(40,self.drive)
            except BaseException:
                (tmp/"failed.txt").write_text(traceback.format_exc(),encoding="utf-8")
                self.quit()
    run_helper=ao.run
    def diagnosed_run(hub,pid):
        try:
            run_helper(hub,pid)
        except Exception as exc:
            raise RuntimeError("Synthetic helper startup failed") from exc
    with ExitStack() as stack:
        stack.enter_context(patch.object(ao,"run",diagnosed_run))
        stack.enter_context(patch.object(ao,"Desktop",ObservedDesktop))
        stack.enter_context(patch.object(ao,"Hub",return_value=fake))
        stack.enter_context(patch.object(ao,"MUTEX_NAME","Local\\"+desktop))
        os.environ["CAPY_OVERLAY_INSTANCE"]="isolated"
        rc=ao.main()
    if (tmp/"failed.txt").exists():
        raise AssertionError((tmp/"failed.txt").read_text(encoding="utf-8"))
    ns.check(rc==0 and result and calls[0]==BASE+"register" and set(calls)<={BASE+"register",BASE+"status",BASE+"ask",BASE+"act",ao.AGENT+"status",ao.AGENT+"decide"},
             f"Helper startup/exit failed (rc={rc}, registered={BASE+'register' in calls}, finished={bool(result)})")
    (tmp/"passed.txt").write_text(result[0])


def native_smoke(preview=None):
    ns=qualification()
    import time
    script=Path(__file__).resolve()
    with ns.fixture_directory() as tmp:
        desktop="CapySmoke-"+uuid.uuid4().hex
        env=dict(ns.fixture_env(tmp),CAPY_DESKTOP=desktop,CAPY_TEST_TEMP=str(tmp),
                 CAPY_FIXTURE_PREVIEW="1" if preview else "0")
        def wait(path,alive):
            until=time.monotonic()+35
            while not path.exists():
                fail=tmp/"failed.txt"
                if fail.exists():
                    raise AssertionError(fail.read_text(encoding="utf-8"))
                ns.check(alive() and time.monotonic()<until, "Fixture worker exited or timed out: "+path.name)
                time.sleep(.05)
        with ns.private_desktop(desktop):
            with ns.component_process([sys.executable,"-I","-B",script,"--target"],env,tmp,desktop) as target:
                wait(tmp/"target.json",target)
                with ns.component_process([sys.executable,"-I","-B",script,"--worker"],env,tmp,desktop) as worker:
                    wait(tmp/"passed.txt",worker)
        print((tmp/"passed.txt").read_text())
        if preview:
            dest=Path(preview)
            for filename,suffix in (("panel",""),("light","-light"),("approval","-approval"),("native","-native")):
                file=tmp/(filename+".png")
                if file.exists():
                    dest.with_name(dest.stem+suffix+dest.suffix).write_bytes(file.read_bytes())
            print("Saved verified fixture-window PrintWindow images")


if __name__=="__main__":
    if sys.argv[1:2]==["--native-smoke"] and len(sys.argv) in (2,3):
        native_smoke(sys.argv[2] if len(sys.argv)==3 else None)
    elif sys.argv[1:] in (["--target"],["--worker"]):
        try:
            fixture_child(sys.argv[1][2:])
        except BaseException:
            import traceback
            (Path(os.environ["CAPY_TEST_TEMP"])/"failed.txt").write_text(traceback.format_exc(),encoding="utf-8")
            raise
    else:
        unittest.main()
