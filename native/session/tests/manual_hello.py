"""Interactive acceptance test for the native broker. Requires an explicit user click."""
import argparse
import contextlib
import http.client
import json
import queue
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path


class Profile:
    def __init__(self, folder, hub, broker):
        self.path = Path(folder)
        self.token = secrets.token_urlsafe(32)
        self.proc = None
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        for name in ("bin", "data"):
            (self.path / name).mkdir()
        shutil.copy2(hub, self.path / "bin/capy-hub.exe")
        shutil.copy2(broker, self.path / "bin/capy-session-broker.exe")
        (self.path / "config.json").write_text(json.dumps({
            "web_port": self.port, "lock_minutes": 0, "lock_with_hello": True
        }), encoding="utf-8")
        (self.path / "data/token.txt").write_text(self.token, encoding="ascii")

    def request(self, path, post=False):
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=160 if path=="/api/unlock" else 6)) as conn:
            conn.request("POST" if post else "GET", path, b"{}" if post else None, {
                "X-MyRecall-Token": self.token, "X-MyRecall": "1", "Content-Type": "application/json"
            })
            response=conn.getresponse()
            body=json.loads(response.read())
            if response.status!=200:
                raise RuntimeError(f"HTTP {response.status}")
            return body

    def start(self):
        self.proc=subprocess.Popen([str(self.path / "bin/capy-hub.exe"), "--installed"], cwd=self.path,
            creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("The fixture host could not start.")
            try:
                if self.request("/api/native/status")["mode"]=="installed":
                    return
            except OSError:
                pass
            time.sleep(0.05)
        raise RuntimeError("The fixture host did not answer.")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.request("/api/shutdown", True)
                self.proc.wait(timeout=8)
            finally:
                if self.proc.poll() is None:
                    self.proc.kill()
                    self.proc.wait(timeout=8)

    def run_check(self):
        result=self.request("/api/unlock", True)
        if not result.get("unlocked") or result.get("result")!="Verified":
            raise RuntimeError("Windows Hello returned "+str(result.get("result","unverified")))
        if self.request("/api/lock/status")["locked"]:
            raise RuntimeError("The verified grant was not accepted.")
        self.stop()
        self.start()
        if self.request("/api/lock/status")["locked"]:
            raise RuntimeError("The grant did not survive the hub restart.")
        if not self.request("/api/lock", True)["locked"] or not self.request("/api/lock/status")["locked"]:
            raise RuntimeError("The test profile did not lock again.")


def test(hub,broker):
    import tkinter as tk
    from tkinter import ttk
    with tempfile.TemporaryDirectory(prefix="capy-hello-acceptance-") as tmp:
        profile=Profile(tmp,hub,broker)
        window=None
        try:
            profile.start()
            deadline=time.monotonic()+35
            while True:
                policy=profile.request("/api/status")["lock"]
                if policy["hello"] is not None or time.monotonic()>deadline:
                    break
                time.sleep(0.1)
            if not (policy["locked"] and policy["required"] and policy["hello"]=="Available"):
                raise RuntimeError("Windows Hello is unavailable for this test profile.")
            window=tk.Tk()
            window.title("Capy Space · Windows Hello test")
            window.resizable(False,False)
            frame=ttk.Frame(window,padding=22)
            frame.pack(fill="both",expand=True)
            ttk.Label(frame,text="Unlock the Capy test profile",font=("Segoe UI",16,"bold")).pack(anchor="w")
            note=tk.StringVar(value="Use your normal Windows Hello gesture. Your live Capy profile stays open.")
            label=ttk.Label(frame,textvariable=note,wraplength=360)
            label.pack(anchor="w",pady=(10,16))
            done=queue.SimpleQueue()
            passed=False
            def worker():
                try:
                    profile.run_check()
                    done.put((True,"Verification, hub restart and test-profile lock passed."))
                except Exception as exc:
                    done.put((False,str(exc)))
            def result():
                nonlocal passed
                try:
                    passed,message=done.get_nowait()
                except queue.Empty:
                    window.after(125,result)
                    return
                note.set(message)
                print(("PASS " if passed else "FAIL ")+message,flush=True)
                window.after(2500,window.quit)
            def begin():
                button.state(["disabled"])
                note.set("Complete Windows Hello. Capy will then restart the test hub and check the lock.")
                window.protocol("WM_DELETE_WINDOW",lambda:None)
                threading.Thread(target=worker,daemon=True).start()
                window.after(100,result)
            button=ttk.Button(frame,text="Unlock test profile",command=begin)
            button.pack(anchor="w")
            window.update_idletasks()
            window.geometry(f"+{max(0,(window.winfo_screenwidth()-window.winfo_width())//2)}+{max(0,(window.winfo_screenheight()-window.winfo_height())//2)}")
            window.attributes("-topmost",True)
            window.after(700,lambda:window.attributes("-topmost",False))
            window.after(50,button.focus_set)
            window.protocol("WM_DELETE_WINDOW", window.quit)
            print("READY Capy Space · Windows Hello test",flush=True)
            window.mainloop()
            return passed
        finally:
            if window is not None:
                window.destroy()
            try:
                if profile.proc and profile.proc.poll() is None:
                    profile.request("/api/lock",True)
            finally:
                profile.stop()
            # The broker exits after it sees the cleared grant.
            deadline=time.monotonic()+8
            broker_file=profile.path / "bin/capy-session-broker.exe"
            while time.monotonic()<deadline:
                try:
                    broker_file.unlink(missing_ok=True)
                    break
                except PermissionError:
                    time.sleep(0.1)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hub",type=Path)
    parser.add_argument("broker",type=Path)
    args=parser.parse_args()
    raise SystemExit(0 if test(args.hub.resolve(strict=True),args.broker.resolve(strict=True)) else 1)
