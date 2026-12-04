"""Capy Space live voice conversation: talk naturally, interrupt any time, hands-free.

Mic -> Nemotron streaming ASR (on device) -> end of your sentence (its sentence tag or 0.9 s of quiet) -> answer
(Gemma on the NPU; your files / history / meetings when unlocked; Inkling 2 deep think on request) -> Kokoro voice,
sentence by sentence. If you start talking while it speaks, it stops (barge-in) - Windows' echo cancellation keeps its
own voice out of the mic. Agent mode: settings are proposed out loud and changed only after you say yes.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time

import foreground

log = logging.getLogger("convo")
TAG = re.compile(r"\s*<[a-z]{2,3}(?:-[A-Za-z0-9]{2,4})?>\s*")
RATE = 16000
VOICE_STYLE = ("You are Capy, the calm, friendly capybara assistant in Capy Space, talking out loud with the user in a live "
               "voice conversation. Be warm and genuinely helpful. Reply in one to three "
               "short spoken sentences, like a person would: no lists, no markdown, no citations, no emojis. "
               "If you need more detail, ask a short follow-up question.")
END_WORDS = re.compile(r"^(stop|stop talking|goodbye|bye|that's all|that is all|end (the )?conversation|thanks,? that's it)\W*$", re.I)
YES = re.compile(r"^(yes|yeah|yep|sure|ok(ay)?|do it|go ahead|please do)\b", re.I)
NO = re.compile(r"^(no|nope|don'?t|cancel|never ?mind)\b", re.I)


class Conversation:
    def __init__(self):
        self.ctx: dict = {}
        self.active = threading.Event()
        self.state = "off"
        self.turns: list[dict] = []
        self.partial = ""
        self.pending = None      # a setting waiting for "yes"
        self.level = 0.0
        self._utt: queue.Queue = queue.Queue()

    def configure(self, ctx: dict):
        self.ctx = ctx

    # ------------------------------------------------------------------ public
    def start(self, greet: bool = True) -> dict:
        if self.active.is_set():
            return self.status()
        self.active.set()
        self.agent_asked = self.previous_turn = None
        self.turns, self.partial, self.pending, self.state = [], "", None, "listening"
        threading.Thread(target=self._listen, daemon=True, name="convo-listen").start()
        threading.Thread(target=self._brain, daemon=True, name="convo-brain").start()
        if greet:
            self._say("I'm listening.")
        return self.status()

    def stop(self) -> dict:
        self.active.clear()
        import tts
        tts.speaker().stop()
        self.state = "off"
        self._utt.put(None)
        return self.status()

    def status(self) -> dict:
        return {"active": self.active.is_set(), "state": self.state, "partial": self.partial,
                "turns": self.turns[-30:], "level": round(min(1.0, self.level), 2), "pending": bool(self.pending)}

    # ------------------------------------------------------------------ ears
    def _listen(self):
        import numpy as np
        import sounddevice as sd
        import tts
        from voice import VOICE
        try:
            model = VOICE._ensure_model()
            q: queue.Queue = queue.Queue()
            with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=1600, callback=lambda d, n, t, s: q.put(bytes(d))):
                while self.active.is_set():
                    s = model.get_audio_client().create_live_transcription_session()
                    s.settings.sample_rate, s.settings.channels = RATE, 1
                    s.start()
                    st = {"buf": "", "last": time.time()}
                    lock = threading.Lock()

                    def reader():
                        for r in s.get_stream():
                            if r.is_final:
                                continue
                            with lock:
                                st["buf"] += r.content[0].text
                                st["last"] = time.time()
                                if tts.speaker().busy() and len(st["buf"].strip()) > 1:
                                    tts.speaker().stop()  # barge-in: you started talking
                                    self.state = "listening"
                                while (m := TAG.search(st["buf"])):
                                    self._heard(st["buf"][:m.start()])
                                    st["buf"] = st["buf"][m.end():]
                                self.partial = st["buf"].strip()
                    rt = threading.Thread(target=reader, daemon=True)
                    rt.start()
                    born = time.time()
                    while self.active.is_set():
                        try:
                            chunk = q.get(timeout=0.3)
                        except queue.Empty:
                            continue
                        s.append(chunk)
                        self.level = float(np.abs(np.frombuffer(chunk, np.int16)).mean() / 3000)
                        VOICE.last_used = time.time()
                        with lock:
                            if st["buf"].strip() and time.time() - st["last"] > 0.9:  # you paused: that's your turn
                                self._heard(st["buf"])
                                st["buf"], self.partial = "", ""
                            if not st["buf"].strip() and time.time() - born > 300:
                                break  # fresh ASR session every few minutes, at a pause
                    s.append(b"\x00" * RATE)
                    time.sleep(0.2)
                    try:
                        s.stop()
                    except Exception:
                        pass
                    rt.join(timeout=5)
        except Exception as e:
            log.exception("conversation mic")
            self.turns.append({"who": "system", "text": f"Microphone or speech model problem: {e}"})
            self.active.clear()
            self.state = "off"

    def _heard(self, text: str):
        text = " ".join(text.split()).strip()
        if len(re.sub(r"\W", "", text)) < 2:
            return
        self.turns.append({"who": "you", "text": text, "t": time.time()})
        self._utt.put((text, getattr(self, "agent_asked", None)))

    # ------------------------------------------------------------------ brain + mouth
    def _say(self, text: str, who="ai"):
        import tts
        self._last_ai = time.time()
        if self.turns and self.turns[-1]["who"] == who and who == "ai" and self.state == "speaking":
            self.turns[-1]["text"] += " " + text
        else:
            self.turns.append({"who": who, "text": text, "t": time.time()})
        self.state = "speaking"
        tts.speaker().say(text)
        self.state = "listening" if self.active.is_set() else "off"

    def _brain(self):
        while self.active.is_set():
            item = self._utt.get()
            if item is None or not self.active.is_set():
                break
            text, observed = item
            time.sleep(0.15)
            while not self._utt.empty():
                more = self._utt.get()
                if more and more[1] == observed:
                    text += " " + more[0]
                elif more:
                    text, observed = more
            try:
                self.state = "thinking"
                self._respond(text, observed)
            except Exception as e:
                log.exception("conversation answer")
                self._say("Sorry, something went wrong there.")
            if self.state == "thinking":
                self.state = "listening"

    @foreground.request()
    def _respond(self, text: str, observed=None):
        c = self.ctx
        cfg = c["cfg"]
        previous, self.previous_turn = getattr(self, "previous_turn", None), None
        if not observed and END_WORDS.match(text.strip()):
            self._say("Okay, talk soon.")
            time.sleep(1.5)
            self.stop()
            return
        if observed:
            ag = c["agent"]()
            run_id, decision_id, kind = observed
            if not ag or ag.run_id != run_id or (ag.pending or {}).get("id") != decision_id:
                self._say("That request is no longer pending.")
                return
            stop = bool(re.fullmatch(r"(?:please )?stop(?: the task)?[.!]?", text.strip(), re.I))
            if stop:
                ag.stop()
                self._say("Stopping that task.")
            elif NO.match(text) or YES.match(text) or kind == "question":
                approve = not NO.match(text)
                if approve and c["locked"]():
                    self._say("Your task is locked. Unlock first.")
                    return
                if not ag.decide(bool(approve), text if approve and kind == "question" else None, decision_id=decision_id):
                    self._say("That request is no longer pending.")
                elif not approve:
                    self._say("Skipped.")
            else:
                self._say("Please say yes or no.")
                return
            if self.agent_asked == observed:
                self.agent_asked = None
            return
        m = re.match(r"^(?:please\s+)?(?:do it for me|can you do this for me|agent)[:,]?\s+(.{4,})$", text, re.I)
        if m:
            if c["locked"]():
                self._say("Capy Space is locked. Say unlock first, then ask me again.")
                return
            run = c["agent_start"](m.group(1))
            self._say("On it. I'll tell you each step before I do it.")
            threading.Thread(target=self._narrate_agent, args=(run,), daemon=True, name="convo-agent").start()
            return
        if self.pending:
            p, self.pending = self.pending, None
            if YES.match(text):
                try:
                    r = c["apply_setting"](p["action"], p["value"])
                    if (r.get("action") == p["action"] and r.get("after") == p["value"]
                            and type(r.get("after")) is type(p["value"]) and not r.get("error")):
                        self._say(f"Verified {p['title']} is {r['after']}.")
                    else:
                        self._say(f"I couldn't verify {p['title']}.")
                except ValueError as e:
                    self._say(str(e))
                return
            if NO.match(text):
                self._say("Okay, I'll leave it.")
                return
        if re.search(r"\bunlock\b", text, re.I):
            r = c["unlock"]()
            self._say("Unlocked." if r.get("unlocked") else "I couldn't unlock it.")
            return
        mine = [t for t in self.turns if t["who"] == "you"]
        fresh = len(mine) <= 1 or time.time() - getattr(self, "_last_ai", 0) > 60
        if c.get("screen") and c["screen"](text, fresh):  # "what's this error?" -> the window you're using
            sc = c["screen_context"](text)
            if sc.get("none") or sc.get("private"):
                self._say(sc.get("none") or "That window is one you keep private from me, so I didn't look at it.")
                return
            import screenctx
            parts = [{"type": "text", "text": text}] + ([{"type": "image_url", "image_url": {"url": sc["image"]}}] if sc.get("image") else [])
            self._speak_stream(VOICE_STYLE + screenctx.system_prompt(sc) + (c["memory_block"](text) if c.get("memory_block") else ""),
                               [{"role": "user", "content": parts}], False)
            return
        import briefing
        if c.get("briefing") and briefing.is_request(text):  # "Hey Capy, good morning": a short spoken briefing
            b = c["briefing"]()
            if not b["text"] or all(x.startswith("General news") for x in b["text"].splitlines()):
                self._say(b["intro"])
                return
            self._speak_stream(VOICE_STYLE + " Give the user their morning briefing out loud: start with a warm \"" + b["hello"] +
                               "\", then the weather, their teams and the one or two most important headlines or reminders, in at "
                               "most five short sentences. Use only these facts:\n" + b["text"],
                               [{"role": "user", "content": text}], False)
            return
        if c.get("memory_command"):  # "remember that…", "forget…", "what do you remember about me?"
            mc = c["memory_command"](text)
            if mc:
                self._say(mc["reply"].replace("\n- ", ". ").replace(":\n", ": "))
                return
        kind = c["route"](text, previous) if c.get("grounded_web") else c["route"](text)
        deep = bool(re.search(r"\b(think (hard|carefully|deeply)|deep think|take your time)\b", text, re.I))
        if kind == "settings":
            top = (c["settings_search"](text) or [{}])[0]
            if top.get("action") and top.get("suggest") is not None:
                self.pending = {"action": top["action"], "value": top["suggest"], "title": top["title"]}
                self._say(f"Should I set {top['title']} to {top['suggest']}?")
            else:
                self._say(f"That's the {top.get('title', 'matching')} setting. I'll open it for you.")
                if top.get("uri"):
                    c["open_settings"](top["uri"])
            return
        if kind == "web" and c.get("grounded_web"):
            import websearch
            info = c["grounded_web"](text, previous, deep)
            if info:
                self.previous_turn = info.get("turn")
                direct = info.get("need") or info.get("answer")
                if direct:
                    self._say(direct.split("(Tip")[0].strip().replace("–", " to "))
                else:
                    self._speak_stream(websearch.system_prompt(text, info, voice=True) + "\n\n" + VOICE_STYLE,
                                       [{"role": "user", "content": text}], deep)
                if self.turns and self.turns[-1]["who"] == "ai":
                    self.turns[-1]["grounding"] = {k: info.get(k) for k in ("outcome", "work", "ms")}
                return
        if kind in ("files", "recall", "meeting"):
            if c["locked"]():
                self._say("Your history and files are locked. Say unlock, or use Windows Hello in Capy Space.")
                return
            if kind == "files" and c.get("file_answer"):
                result = c["file_answer"](text, deep)
                self._say(result["answer"])
                if self.turns and self.turns[-1]["who"] == "ai":
                    self.turns[-1]["grounding"] = {k: result[k] for k in ("outcome", "work")}
                return
            src = c["life_sources"](text)
            if not src:
                self._say("I couldn't find evidence for that in your history.")
                return
            system = c["life_prompt"](text, src) + "\n\n" + VOICE_STYLE if src else VOICE_STYLE
        else:
            system = VOICE_STYLE
        if c.get("memory_block"):
            system += c["memory_block"](text)
        history = [{"role": "user" if t["who"] == "you" else "assistant", "content": t["text"]}
                   for t in self.turns[-9:-1] if t["who"] in ("you", "ai")]
        if c["locked"]():
            history = []
        self._speak_stream(system, history + [{"role": "user", "content": text}], deep)

    def _narrate_agent(self, run=None):
        """Read the agent's next step out loud and wait for the answer (handled in _respond)."""
        import tts
        ag = run or self.ctx["agent"]()
        if not ag:
            return
        seen = None
        while self.active.is_set() and ag is self.ctx["agent"]():
            status = ag.public()
            if status.get("outcome"):
                self.agent_asked = False
                self._say(status["summary"])
                return
            p = status.get("pending")
            if p and p["id"] != seen and not tts.speaker().busy():
                seen = p["id"]
                self.agent_asked = (ag.run_id, seen, p.get("kind"))
                self._say(p["question"] if p.get("kind") == "question" else f"Next: {p['describe']}. Should I?")
            time.sleep(0.4)
        if not self.active.is_set():
            ag.stop()

    def _speak_stream(self, system, messages, deep):
        """Stream the answer and speak each finished sentence right away."""
        import tts
        self._last_ai = time.time()
        buf, said = [""], []
        sentq: queue.Queue = queue.Queue()
        gen = tts.speaker()._gen
        self.turns.append({"who": "ai", "text": "", "t": time.time()})
        turn = self.turns[-1]

        def mouth():
            while True:
                s = sentq.get()
                if s is None or gen != tts.speaker()._gen:
                    break
                self.state = "speaking"
                tts.speaker().say(s, gen)

        mt = threading.Thread(target=mouth, daemon=True)
        mt.start()

        def write(tok):
            if gen != tts.speaker()._gen:  # interrupted: stop speaking (the text still finishes quietly)
                return
            buf[0] += tok
            turn["text"] += tok
            m = re.search(r"^(.*?[.!?])\s+(.*)$", buf[0], re.S)
            if m and len(m.group(1)) > 25:
                sentq.put(m.group(1))
                buf[0] = m.group(2)
        work = self.ctx["chat"](messages, write, system, deep)
        if work:
            turn["model_work"] = work
        if buf[0].strip() and gen == tts.speaker()._gen:
            sentq.put(buf[0])
        sentq.put(None)
        mt.join(timeout=120)
        while tts.speaker().busy() and gen == tts.speaker()._gen and self.active.is_set():
            time.sleep(0.1)
        self.state = "listening" if self.active.is_set() else "off"


CONVO = Conversation()
