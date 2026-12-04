"""Capy Space Live Captions - on-device live captions with translation.

Ctrl+Alt+L (config "captions_hotkey") toggles a floating caption bar.
  * audio: what your PC is playing (WASAPI loopback) or your microphone
  * speech-to-text: NVIDIA Nemotron 3.5 ASR streaming (~40 languages, auto-detected) via Foundry Local, on the CPU
  * translation: the local Gemma model on the NPU (GenieX), one finished sentence at a time
Nothing leaves this PC. Transcripts are not saved unless "captions_save_transcript" is true.
"""
from __future__ import annotations

import shieldlocal
import shieldpolicy

import ctypes
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import urllib.request
import warnings
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import myrecall as mr  # noqa: E402  (config, DPI awareness, LLM autostart)
from voiceinput import run_caption_capture  # noqa: E402

if sys.platform == "win32":  # the caption bar window; on a Mac the menu-bar app draws it (captions_mac.py)
    import tkinter as tk

    import nativeglass
    from clicktodo import hotkey_thread


warnings.filterwarnings("ignore", category=DeprecationWarning)
log = logging.getLogger("captions")

LANG_NAMES = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
    "nl": "Dutch", "pl": "Polish", "ru": "Russian", "uk": "Ukrainian", "tr": "Turkish", "ar": "Arabic",
    "hi": "Hindi", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "vi": "Vietnamese", "th": "Thai",
    "id": "Indonesian", "sv": "Swedish", "da": "Danish", "fi": "Finnish", "no": "Norwegian", "nb": "Norwegian",
    "cs": "Czech", "el": "Greek", "he": "Hebrew", "hu": "Hungarian", "ro": "Romanian",
}
TARGETS = ["Off", "English", "Spanish", "French", "German", "Italian", "Portuguese", "Japanese", "Chinese", "Korean"]
TAG = re.compile(r"\s*<([a-z]{2,3})(?:-[A-Za-z0-9]{2,4})?>\s*")
ASR_ALIAS = "nemotron-3.5-asr-streaming-0.6b"


# --------------------------------------------------------------------------- engine (audio -> ASR -> translation)


class Engine:
    def __init__(self, cfg, ui_q: queue.Queue):
        self.cfg, self.ui_q = cfg, ui_q
        self.running = threading.Event()
        self.lifecycle = threading.Lock()
        self.session = None
        self.model = None
        self.tr_q: queue.Queue = queue.Queue()
        self.seq = 0
        self.history: list[str] = []
        threading.Thread(target=self.translator, daemon=True, name="translate").start()

    # ---- lifecycle
    def start(self):
        if self.running.is_set():
            return
        try:
            revision = shieldpolicy.require_unprotected()
        except PermissionError as exc:
            self.ui_q.put(("status", str(exc)))
            return
        owner = self.running = threading.Event()
        owner.set()
        source = self.cfg.get("captions_source", "system")
        threading.Thread(target=self.run, args=(owner, revision, source), daemon=True, name="asr").start()

    def stop(self):
        self.running.clear()

    def run(self, owner, revision, source):
        # A new Start can queue while the previous Foundry session is draining.
        with self.lifecycle:
            if owner.is_set():
                self._run(owner, revision, source)

    def _run(self, owner, revision, source):
        def check():
            if not owner.is_set():
                raise InterruptedError("Captions stopped.")
            shieldpolicy.require_unprotected(revision)

        feeder = None
        self.history = []
        try:
            check()
            self.ui_q.put(("status", "Loading speech model…"))
            if sys.platform == "darwin":  # Apple's on-device recognizer, the same session calls
                import speech_mac
                self.model = speech_mac.LiveModel()
            else:
                from foundry_local_sdk import Configuration, FoundryLocalManager
                try:
                    FoundryLocalManager.initialize(Configuration(app_name="MyRecall"))
                except Exception:
                    pass  # already initialised in this process
                mgr = FoundryLocalManager.instance
                check()
                self.model = mgr.catalog.get_model(ASR_ALIAS)
                if not self.model.is_cached:
                    self.ui_q.put(("status", "Speech model not downloaded - run get_asr_model.py"))
                    owner.clear()
                    return
                check()
                self.model.load()
            client = self.model.get_audio_client()
            s = self.session = client.create_live_transcription_session()
            s.settings.sample_rate, s.settings.channels = 16000, 1
            lang = self.cfg.get("captions_language")
            s.settings.language = lang or None
            check()
            s.start()
            feeder = threading.Thread(target=self.feed, args=(s, owner, revision, source),
                                      daemon=True, name="audio")
            feeder.start()
            self.ui_q.put(("status", "live"))
            self.buf, self.last_tok, self.last_lang = "", time.time(), None
            self.buf_lock = threading.Lock()
            threading.Thread(target=self.silence_watch, args=(owner, revision), daemon=True, name="silence").start()
            for r in s.get_stream():
                if self.running is not owner:
                    break
                shieldpolicy.require_unprotected(revision)
                if r.is_final:  # end-of-stream aggregate; tokens already handled
                    continue
                with self.buf_lock:
                    self.buf += r.content[0].text
                    self.last_tok = time.time()
                    # sentence boundaries: the model emits a <lang-REGION> tag after each utterance
                    while True:
                        m = TAG.search(self.buf)
                        if not m:
                            break
                        self.last_lang = m.group(1)
                        self.finish(self.buf[:m.start()], m.group(1), owner, revision)
                        self.buf = self.buf[m.end():]
                    # long run-on sentence: cut at the last strong punctuation so translation keeps up
                    if len(self.buf) > 240:
                        cut = max(self.buf.rfind(". "), self.buf.rfind("? "), self.buf.rfind("! "))
                        if cut > 40:
                            self.finish(self.buf[:cut + 1], self.last_lang, owner, revision)
                            self.buf = self.buf[cut + 2:]
                    self.ui_q.put(("partial", self.buf.strip()))
            with self.buf_lock:
                if self.running is owner and self.buf.strip():
                    shieldpolicy.require_unprotected(revision)
                    self.finish(self.buf, self.last_lang, owner, revision)
                self.buf = ""
        except InterruptedError:
            pass
        except Exception as e:
            log.exception("asr")
            self.ui_q.put(("status", f"Error: {e}"))
        finally:
            owner.clear()
            if feeder is not None:
                feeder.join()
            try:
                if self.model:
                    self.model.unload()  # free ~1 GB of RAM while captions are off
            except Exception:
                pass
            self.model = self.session = None
            if self.running is owner:
                self.ui_q.put(("status", "off"))

    def silence_watch(self, owner, revision):
        """The model only closes a sentence when the next one starts; close it after 1.5 s of silence instead."""
        while owner.is_set():
            time.sleep(0.3)
            if not owner.is_set() or self.running is not owner:
                return
            try:
                shieldpolicy.require_unprotected(revision)
            except PermissionError:
                return
            with self.buf_lock:
                if self.buf.strip() and time.time() - self.last_tok > 1.5:
                    self.finish(self.buf, self.last_lang, owner, revision)
                    self.buf = ""
                    self.ui_q.put(("partial", ""))

    def finish(self, text: str, lang: str | None, owner, revision):
        if self.running is not owner:
            return
        shieldpolicy.require_unprotected(revision)
        text = " ".join(text.split())
        if not re.search(r"[^\W\d_]", text):  # stray punctuation / no letters: nothing to caption
            return
        self.seq += 1
        self.ui_q.put(("final", self.seq, text, lang))
        target = self.cfg.get("captions_translate_to") or "Off"
        src_name = LANG_NAMES.get(lang or "", None)
        if target != "Off" and src_name != target:
            # The translator may still be handling an earlier sentence.
            context = " ".join(self.history)[-400:]
            self.tr_q.put((self.seq, text, context, target, owner, revision))
        self.history = (self.history + [text])[-2:]
        if self.cfg.get("captions_save_transcript"):
            d = mr.DATA / "captions"
            d.mkdir(exist_ok=True)
            with open(d / f"{datetime.now():%Y-%m-%d}.txt", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%H:%M:%S}] {text}\n")

    # ---- audio sources
    def feed(self, session, owner, revision, source):
        try:
            run_caption_capture(source, permitted=owner.is_set, revision=revision,
                                on_chunk=lambda pcm, gap: session.append(pcm))
        except Exception as exc:
            log.exception("caption audio")
            self.ui_q.put(("status", f"Audio error: {exc}"))
        finally:
            try:
                if self.running is owner:
                    shieldpolicy.require_unprotected(revision)
                    session.append(bytes(32000))  # Flush the final caption after an ordinary stop.
                    time.sleep(0.3)
            except Exception:
                pass
            finally:
                session.stop()

    # ---- translation (NPU)
    def translator(self):
        while True:
            seq, text, context, target, owner, revision = self.tr_q.get()
            # skip a backlog: if 3+ sentences are waiting, only translate the newest ones
            while self.tr_q.qsize() > 2:
                seq, text, context, target, owner, revision = self.tr_q.get()
            def allowed():
                if self.running is not owner or not owner.is_set():
                    return False
                shieldpolicy.require_unprotected(revision)
                return True

            try:
                if not allowed():
                    continue
                if mr.ensure_llm(self.cfg):
                    self.ui_q.put(("status", "Translation model not available"))
                    continue
                system = (f"You are a live subtitle translator. Translate the user's sentence into {target}. "
                          "Output only the translation, nothing else. Keep it natural and concise. "
                          f"If the sentence is already in {target}, reply with only the word SAME.")
                user = (f"(Previous context, do not translate: {context})\n\n" if context else "") + f"Sentence: {text}"
                body = json.dumps({"model": self.cfg["llm_model"], "max_tokens": 160, "temperature": 0.1,
                                   "messages": [{"role": "system", "content": system},
                                                {"role": "user", "content": user}]}).encode()
                req = urllib.request.Request(self.cfg["llm_url"].rstrip("/") + "/chat/completions", body,
                                             {"Content-Type": "application/json"})
                if not allowed():
                    continue
                with shieldlocal.open_model(req, timeout=60) as r:
                    out = json.loads(r.read())["choices"][0]["message"]["content"].strip()
                if not allowed():
                    continue
                out = re.sub(r"^(translation|sentence)\s*:\s*", "", out, flags=re.I).strip().strip('"')
                if out.strip(" .!\"'").upper() == "SAME" or out.strip(" .") == text.strip(" ."):
                    self.ui_q.put(("same", seq))  # already in the target language: show the original only
                else:
                    self.ui_q.put(("translated", seq, out))
            except Exception as e:
                log.warning("translate failed: %s", e)


# --------------------------------------------------------------------------- caption bar UI


class CaptionBar:
    def __init__(self):
        self.cfg = mr.load_config()
        self.root = tk.Tk()
        self.root.title("Capy Space Live Captions")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        # Keep the transcript fully opaque; only its header and border carry the material.
        skin = self.skin = nativeglass.Surface(self.root, lambda: nativeglass.saved_theme(mr.CONFIG_PATH), floating=False)
        self.ui_q: queue.Queue = queue.Queue()
        self.engine = Engine(self.cfg, self.ui_q)
        self.lines: dict[int, dict] = {}
        self.order: list[int] = []
        self.partial = ""
        self.status = "off"

        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.W = int(sw * 0.62)
        top = skin.paint(tk.Frame(self.root), bg="surface")
        top.pack(fill="x", padx=14, pady=(6, 4))
        self.dot = skin.paint(tk.Label(top, text="●", font=("Segoe UI", 9)), bg="surface", fg="muted")
        self.dot.pack(side="left")
        self.info = skin.paint(tk.Label(top, text="", font=("Segoe UI", 9)), bg="surface", fg="muted")
        self.info.pack(side="left", padx=(4, 0))
        skin.button(top, "✕", self.hide, font=("Segoe UI", 11)).pack(side="right", padx=(8, 0))
        self.settings = skin.button(top, "⚙", self.menu, font=("Segoe UI", 11))
        self.settings.pack(side="right", padx=(8, 0))
        self.text = tk.Text(self.root, bd=0, highlightthickness=0, wrap="word", height=5,
                            font=("Segoe UI", 17), cursor="fleur", padx=14, pady=6)
        skin.paint(self.text, bg="inset", fg="text", selectbackground="accent", selectforeground="accent_text")
        self.text.pack(fill="both", expand=True, padx=2, pady=(0, 2))
        self.text.tag_configure("orig", font=("Segoe UI", 11), spacing1=0, spacing3=6)
        self.text.tag_configure("main", font=("Segoe UI Semibold", 17), spacing3=2)
        self.text.tag_configure("partial", font=("Segoe UI", 17))
        for tag, color in (("main", "text"), ("orig", "muted"), ("partial", "text")):
            skin.paint(self.text, tag, foreground=color)
        self.text.configure(state="disabled")
        for w in (self.root, self.text, top, self.info):
            w.bind("<ButtonPress-1>", self.drag_start)
            w.bind("<B1-Motion>", self.drag_move)
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        y = (sh - h - 120) if self.cfg.get("captions_position", "bottom") == "bottom" else 60
        self.root.geometry(f"{self.W}x{h}+{(sw - self.W) // 2}+{y}")
        self.root.withdraw()

        threading.Thread(target=hotkey_thread, args=(self.cfg.get("captions_hotkey", "ctrl+alt+l"), self.ui_q),
                         daemon=True).start()
        self.root.after(80, self.poll)
        self.render()

    # ---- window behaviour
    def drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def drag_move(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def toggle(self):
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.engine.start()
        else:
            self.hide()

    def hide(self, e=None):
        self.engine.stop()
        self.root.withdraw()

    def menu(self):
        m = self.skin.menu(self.root, font=("Segoe UI", 10))
        src = self.skin.menu(m, font=("Segoe UI", 10))
        cur_src = self.cfg.get("captions_source", "system")
        for key, label in (("system", "What's playing on this PC"), ("mic", "Microphone")):
            src.add_command(label=("✓ " if key == cur_src else "   ") + label,
                            command=lambda k=key: self.set_opt("captions_source", k, restart=True))
        m.add_cascade(label="Listen to", menu=src)
        tr = self.skin.menu(m, font=("Segoe UI", 10))
        cur = self.cfg.get("captions_translate_to") or "Off"
        for t in TARGETS:
            tr.add_command(label=("✓ " if t == cur else "   ") + t, command=lambda t=t: self.set_opt("captions_translate_to", t))
        m.add_cascade(label="Translate to", menu=tr)
        m.add_command(label=("✓ " if self.cfg.get("captions_show_original", True) else "   ") + "Show original text",
                      command=lambda: self.set_opt("captions_show_original", not self.cfg.get("captions_show_original", True)))
        m.add_command(label=("✓ " if self.cfg.get("captions_save_transcript") else "   ") + "Save transcript to MyRecall\\data\\captions",
                      command=lambda: self.set_opt("captions_save_transcript", not self.cfg.get("captions_save_transcript")))
        m.add_separator()
        m.add_command(label="Clear captions", command=self.clear)
        m.add_command(label="Hide (Ctrl+Alt+L)", command=self.hide)
        m.tk_popup(self.settings.winfo_rootx(), self.settings.winfo_rooty() + self.settings.winfo_height())

    def set_opt(self, key, value, restart=False):
        self.cfg[key] = value
        try:  # persist the user's choice
            disk = json.loads(mr.CONFIG_PATH.read_text(encoding="utf-8"))
            disk[key] = value
            mr.CONFIG_PATH.write_text(json.dumps(disk, indent=2), encoding="utf-8")
        except Exception:
            log.exception("save config")
        if restart and self.engine.running.is_set():
            self.engine.stop()
            self.engine.start()
        self.render()

    def clear(self):
        self.lines.clear(); self.order.clear(); self.partial = ""
        self.render()

    # ---- updates
    def poll(self):
        changed = False
        try:
            while True:
                ev = self.ui_q.get_nowait()
                kind = ev[0]
                if kind == "hotkey":
                    self.toggle()
                elif kind == "status":
                    self.status = ev[1]; changed = True
                elif kind == "partial":
                    if ev[1] != self.partial:
                        self.partial = ev[1]; changed = True
                elif kind == "final":
                    _, seq, text, lang = ev
                    self.lines[seq] = {"orig": text, "lang": lang, "trans": None}
                    self.order = (self.order + [seq])[-12:]
                    self.partial = ""; changed = True
                elif kind == "translated":
                    _, seq, text = ev
                    if seq in self.lines:
                        self.lines[seq]["trans"] = text; changed = True
                elif kind == "same":
                    if ev[1] in self.lines:
                        self.lines[ev[1]]["same"] = True; changed = True
                elif kind == "error":
                    log.error(ev[1])
        except queue.Empty:
            pass
        if changed:
            self.render()
        self.root.after(60, self.poll)

    def render(self):
        target = self.cfg.get("captions_translate_to") or "Off"
        src = "PC audio" if self.cfg.get("captions_source", "system") == "system" else "Microphone"
        st = self.status
        live = st == "live"
        self.skin.paint(self.dot, fg="live" if live else "muted")
        label = f"{'Live' if live else st}  ·  {src}" + (f"  →  {target}" if target != "Off" else "") + "  ·  on-device"
        self.info.configure(text=label)
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        show_orig = self.cfg.get("captions_show_original", True)
        for seq in self.order[-2:]:
            ln = self.lines[seq]
            translating = target != "Off" and LANG_NAMES.get(ln["lang"] or "") != target and not ln.get("same")
            main = ln["trans"] if (translating and ln["trans"]) else ln["orig"]
            t.insert("end", main + "\n", "main")
            if translating and ln["trans"] and show_orig:
                t.insert("end", ln["orig"] + "\n", "orig")
            elif translating and not ln["trans"]:
                t.insert("end", "translating…\n", "orig")
        if self.partial:
            t.insert("end", self.partial, "partial")
        elif not self.order:
            t.insert("end", "Listening… captions appear when someone speaks." if live else "", "orig")
        t.see("end")
        t.configure(state="disabled")


def main():
    shieldpolicy.install()
    mr.DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=mr.DATA / "captions.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    import socket
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 18202))  # single instance
    except OSError:
        return
    bar = CaptionBar()
    if "--show" in sys.argv:
        bar.root.after(200, bar.toggle)
    lock.listen(4)

    def control():  # local command channel: the hub sends "toggle"
        while True:
            conn, _ = lock.accept()
            with conn:
                if conn.recv(64).decode(errors="ignore").strip() == "toggle":
                    bar.ui_q.put(("hotkey", None))

    threading.Thread(target=control, daemon=True).start()
    log.info("Live Captions ready (hotkey %s)", bar.cfg.get("captions_hotkey", "ctrl+alt+l"))
    bar.root.mainloop()


if __name__ == "__main__":
    main()
