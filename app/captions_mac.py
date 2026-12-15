"""Live Captions on macOS: the same caption engine as Windows (livecaptions.Engine), run inside the server.

On Windows a Tk helper draws the caption bar. On a Mac the menu-bar app draws a native floating panel and asks the
server for what to show: POST /api/captions/start and /api/captions/stop as the panel opens and closes, and
GET /api/captions/state while it's open. Speech-to-text is Apple's on-device recognizer (speech_mac) and translation
is the local chat model, so nothing leaves the Mac. Transcripts are kept in memory only, as on Windows, unless
captions_save_transcript is on.
"""
from __future__ import annotations

import queue
import sys
import threading

KEEP = 12  # finished lines kept for the panel


def _livecaptions():
    # livecaptions imports "myrecall": inside the server that's the running __main__ module, not a second copy
    # with its own model processes.
    main = sys.modules.get("__main__")
    if main is not None and str(getattr(main, "__file__", "")).endswith("myrecall.py"):
        sys.modules.setdefault("myrecall", main)
    import livecaptions
    return livecaptions


def render(cfg: dict, status: str, lines: list[dict], partial: str) -> dict:
    """The caption bar's text, as the Windows bar draws it: the last two lines (translated when that's on, with the
    original underneath), then the words still being heard."""
    lang_names = _livecaptions().LANG_NAMES
    target = cfg.get("captions_translate_to") or "Off"
    source = "Mac audio" if cfg.get("captions_source", "system") == "system" else "Microphone"
    live = status == "live"
    label = f"{'Live' if live else status}  ·  {source}" + (f"  →  {target}" if target != "Off" else "") + "  ·  on-device"
    show_orig = cfg.get("captions_show_original", True)
    out = []
    for ln in lines[-2:]:
        translating = target != "Off" and lang_names.get(ln.get("lang") or "") != target and not ln.get("same")
        if translating and ln.get("trans"):
            out.append({"text": ln["trans"], "sub": ln["orig"] if show_orig else ""})
        elif translating:
            out.append({"text": ln["orig"], "sub": "translating…"})
        else:
            out.append({"text": ln["orig"], "sub": ""})
    hint = "Listening… captions appear when someone speaks." if live and not lines and not partial else ""
    return {"label": label, "lines": out, "partial": partial, "hint": hint}


class CaptionService:
    def __init__(self, cfg: dict, engine_factory=None):
        self.cfg = cfg
        self._factory = engine_factory
        self._engine = None
        self._lock = threading.Lock()
        self.ui_q: queue.Queue = queue.Queue()
        self.lines: dict[int, dict] = {}
        self.order: list[int] = []
        self.partial = ""
        self.status = "off"
        self.version = 0
        self._active = False

    def _get_engine(self):
        if self._engine is None:
            if self._factory is not None:
                self._engine = self._factory(self.cfg, self.ui_q)
            else:
                self._engine = _livecaptions().Engine(self.cfg, self.ui_q)
        return self._engine

    def start(self) -> dict:
        with self._lock:
            self._drain(discard=True)
            self._reset("Starting…")
            self._active = True
            self._get_engine().start()
            return self._state()

    def stop(self) -> dict:
        with self._lock:
            if self._engine is not None:
                self._engine.stop()
            self._active = False
            self._reset("off")
            return self._state()

    def _reset(self, status):
        self.lines, self.order, self.partial = {}, [], ""
        self.status = status
        self.version += 1

    def _drain(self, *, discard=False):
        changed = False
        while True:
            try:
                ev = self.ui_q.get_nowait()
            except queue.Empty:
                break
            if discard:
                continue
            kind = ev[0]
            if kind == "status":
                self.status = str(ev[1])
            elif kind == "partial":
                self.partial = str(ev[1])
            elif kind == "final":
                _, seq, text, lang = ev
                self.lines[seq] = {"orig": text, "lang": lang, "trans": None}
                self.order = (self.order + [seq])[-KEEP:]
                self.lines = {k: v for k, v in self.lines.items() if k in self.order}
                self.partial = ""
            elif kind == "translated":
                if ev[1] in self.lines:
                    self.lines[ev[1]]["trans"] = ev[2]
            elif kind == "same":
                if ev[1] in self.lines:
                    self.lines[ev[1]]["same"] = True
            else:
                continue
            changed = True
        if changed:
            self.version += 1

    def _state(self) -> dict:
        self._drain(discard=not self._active)
        return {"version": self.version, "live": self.status == "live", "status": self.status,
                **render(self.cfg, self.status, [self.lines[s] for s in self.order], self.partial)}

    def state(self) -> dict:
        """What the panel shows: a header and the last two lines, already translated where that's on."""
        with self._lock:
            return self._state()
