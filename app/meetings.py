"""Capy Space Meeting notes - record a call or meeting, transcribe it live and write notes, all on this PC.

Audio: the microphone ("You") and what the PC plays ("Others", WASAPI loopback) are transcribed as two
separate live Nemotron 3.5 ASR sessions, so speaker turns come for free on calls. Within a track, speakers.py tells
voices apart ("Speaker 1", "Speaker 2"...) and the notes model puts names on them when the meeting makes them clear.
No audio is ever saved: only the text, encrypted with DPAPI like the screen history.
Notes: Gemma 4 on the NPU writes a title, summary, decisions, action items and open questions. Long meetings
are summarised in parts first (map-reduce) because the NPU model has an 8k context.
"""
from __future__ import annotations

import meetingcalendar
import shieldlocal
import shieldpolicy
import speakers
from voiceinput import run_caption_capture

import difflib
import json
import logging
import os
import queue
import re
import secrets
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np

log = logging.getLogger("meetings")
TAG = re.compile(r"\s*<([a-z]{2,3})(?:-[A-Za-z0-9]{2,4})?>\s*")
RATE = 16000
ROTATE_AFTER = 600  # start a fresh ASR session at the next pause after 10 minutes (keeps long meetings stable)
SINGLE_PASS_WORDS = 3600  # fits Gemma's 8k context with room for the notes
CHUNK_WORDS = 2800

_cfg: dict = {}
_enc = _dec = _ensure_llm = _prompt = _quiet = _notify = None
DIR: Path | None = None


def configure(cfg: dict, encrypt, decrypt, data_dir: Path, ensure_llm, prompt=None, quiet=None, notify=None):
    """Called once by myrecall.main(); cfg is the live config dict (preference changes show up here).
    prompt(app) shows the "Take meeting notes?" offer (Click to Do's helper on Windows, the menu-bar app on a Mac);
    quiet() returns a reason not to pop anything up (Do not disturb, presenting, full screen) or None.
    notify(event, app) tells the user notes started or stopped by themselves ("started" / "ended"). Windows leaves
    it out: the tray reads the same events from /api/status."""
    global _cfg, _enc, _dec, _ensure_llm, _prompt, _quiet, _notify, DIR
    _cfg, _enc, _dec, _ensure_llm, _prompt, _quiet, _notify = cfg, encrypt, decrypt, ensure_llm, prompt, quiet, notify
    DIR = data_dir / "meetings"
    DIR.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- storage (encrypted JSON per meeting)


def _path(mid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", mid):
        raise ValueError("bad meeting id")
    return DIR / f"{mid}.mtg"


def save(m: dict):
    p = _path(m["id"])
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(_enc(json.dumps(m).encode()))
    tmp.replace(p)


def load(mid: str) -> dict:
    return json.loads(_dec(_path(mid).read_bytes()))


def all_meetings() -> list[dict]:
    out = []
    for p in DIR.glob("*.mtg"):
        try:
            out.append(json.loads(_dec(p.read_bytes())))
        except Exception as e:
            log.warning("unreadable meeting %s: %s", p.name, e)
    return sorted(out, key=lambda m: m["started"], reverse=True)


def delete(mid: str) -> bool:
    p = _path(mid)
    if REC.current and REC.current["id"] == mid:
        raise ValueError("stop the recording first")
    if p.exists():
        p.unlink()
        return True
    return False


def summary_row(m: dict) -> dict:
    n = m.get("notes") or {}
    return {"id": m["id"], "title": m.get("title") or n.get("title") or "Untitled meeting", "started": m["started"],
            "duration": m.get("duration", 0), "status": m.get("status"), "summary": n.get("summary", ""),
            "actions": len(n.get("action_items") or []), "words": sum(len(s["text"].split()) for s in m["segments"]),
            "people": [a.get("name") for a in (m.get("calendar") or {}).get("attendees") or [] if a.get("name") and not a.get("me")][:6]}


def speaker_name(m: dict, who: str) -> str:
    """The name shown for a transcript label: one the user or the notes gave it ("Speaker 2" -> "Dana"), or the label."""
    return ((m.get("speakers") or {}).get(who) or {}).get("name") or who


def transcript_text(m: dict, stamps=True) -> str:
    lines = []
    for s in m["segments"]:
        t = int(s["t"])
        lines.append((f"[{t // 60:02d}:{t % 60:02d}] " if stamps else "") + f"{speaker_name(m, s['who'])}: {s['text']}")
    return "\n".join(lines)


def attendees_line(m: dict) -> str:
    """"Dana Lee (organizer), Sam Ortiz, you" from the calendar event, or ""."""
    cal = m.get("calendar") or {}
    out = []
    for a in cal.get("attendees") or []:
        name = "you" if a.get("me") else a.get("name") or a.get("email")
        out.append(f"{name} (organizer)" if cal.get("organizer") and name == cal["organizer"] else name)
    return ", ".join(x for x in out if x)


def voice_labels(m: dict) -> list[str]:
    """Transcript labels in the order they first speak."""
    seen = []
    for s in m["segments"]:
        if s["who"] not in seen:
            seen.append(s["who"])
    return seen


def search(q: str, limit=20) -> list[dict]:
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
    rows = []
    for m in all_meetings():
        n = m.get("notes") or {}
        head = " ".join([m.get("title") or "", attendees_line(m), n.get("summary", ""), " ".join(n.get("key_points") or []),
                         " ".join(n.get("decisions") or []),
                         " ".join(a.get("task", "") for a in n.get("action_items") or [])]).lower()
        body = transcript_text(m, stamps=False).lower()
        score = sum(3 * head.count(w) + body.count(w) for w in words) if words else 1
        if score:
            r = summary_row(m)
            r["score"] = score
            hit = next((s["text"] for s in m["segments"] if any(w in s["text"].lower() for w in words)), "")
            r["snippet"] = hit[:220]
            rows.append(r)
    rows.sort(key=lambda r: (r["score"], r["started"]), reverse=True)
    return rows[:limit]


def best_moment(m: dict, q: str) -> float | None:
    """Seconds into the meeting where the transcript best matches the question, so a source card opens that line."""
    words = [w for w in re.findall(r"\w+", (q or "").lower()) if len(w) > 2]
    best, at = 0, None
    for s in m.get("segments") or []:
        text = str(s.get("text") or "").lower()
        score = sum(text.count(w) for w in words)
        if score > best:
            best, at = score, float(s.get("t") or 0)
    return at


def to_markdown(m: dict, transcript: bool = True) -> str:
    n = m.get("notes") or {}
    when = datetime.fromtimestamp(m["started"])
    md = [f"# {m.get('title') or n.get('title') or 'Meeting'}",
          f"{when:%A %B %d, %Y %H:%M} · {round(m.get('duration', 0) / 60)} min", ""]
    if attendees_line(m):
        md[-1:] = [f"Attendees: {attendees_line(m)}", ""]
    if n.get("summary"):
        md += ["## Summary", n["summary"], ""]
    for key, head in (("key_points", "Key points"), ("decisions", "Decisions"), ("open_questions", "Open questions")):
        if n.get(key):
            md += [f"## {head}"] + [f"- {x}" for x in n[key]] + [""]
    if n.get("action_items"):
        md += ["## Action items"]
        for a in n["action_items"]:
            extra = " ".join(x for x in (f"({a['owner']})" if a.get("owner") else "", f"due {a['due']}" if a.get("due") else "") if x)
            md.append(f"- [ ] {a.get('task', '')} {extra}".rstrip())
        md.append("")
    if transcript:
        md += ["## Transcript", "", transcript_text(m)]
    return "\n".join(md).rstrip() + "\n"


# --------------------------------------------------------------------------- live transcription of one audio source


def mac_audio_readiness():
    import sys
    if sys.platform != "darwin":
        return {}
    import capyplatform
    readiness = {}
    try:
        if not capyplatform.current().capture.permitted():
            readiness["system"] = "Allow Screen Recording to capture system audio."
    except Exception:
        pass
    try:
        import AVFoundation as AV
        mic = AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio)
        if mic in (AV.AVAuthorizationStatusRestricted, AV.AVAuthorizationStatusDenied):
            readiness["mic"] = "Allow Capy Space under System Settings → Privacy & Security → Microphone."
    except Exception:
        pass
    return readiness


def input_devices():
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        return []
    try:
        return [{"id": index, "name": device["name"]} for index, device in enumerate(sd.query_devices())
                if device["max_input_channels"] > 0]
    except (sd.PortAudioError, OSError, RuntimeError):
        return []


class Track:
    def __init__(self, rec: "Recorder", source: str, who: str):
        self.rec, self.source, self.who = rec, source, who
        self.partial = ""
        self.level = 0.0
        self.error = ""
        self.fed = 0.0  # seconds of audio given to the speech model: the clock for timestamps
        self.owner = rec.current
        self.revision = rec.revision
        self.microphone = getattr(rec, "microphone", None) if source == "mic" else None
        # Several people can share a track: the call's audio, or the one microphone in an in-person meeting.
        shared = source == "system" or (rec.current or {}).get("sources") == "mic"
        self.voices = speakers.Voices(source) if shared and _cfg.get("meetings_speakers", True) and speakers.available() else None
        self.audio = bytearray()  # the last AUDIO_KEEP seconds, RAM only, for the voice print of the current line
        self.audio_t0 = 0.0       # where self.audio starts, in seconds of fed audio
        self.closed = threading.Event()
        self.capture_done = threading.Event()
        self.q: queue.Queue = queue.Queue(maxsize=600)  # Up to one minute while ASR starts.
        self.thread = threading.Thread(target=self.run, daemon=True, name=f"meeting-{source}")

    def _capture(self):
        """Record from the moment Start is pressed; audio waits in a queue while the speech model loads."""
        def permitted():
            return self.rec.current is self.owner and self.rec.recording.is_set() and not self.closed.is_set()

        def enqueue(chunk, discontinuity):
            if not permitted():
                return False
            try:
                self.q.put_nowait(chunk)
            except queue.Full:
                raise RuntimeError("Speech recognition could not keep up with meeting audio.") from None
            return True

        try:
            for attempt in range(2):
                try:
                    options = {"microphone": self.microphone} if self.microphone is not None else {}
                    run_caption_capture(self.source, permitted=permitted, on_chunk=enqueue, revision=self.revision, **options)
                    break
                except OSError as exc:
                    if isinstance(exc, PermissionError) or attempt or not permitted():
                        raise
                    self.error = "Audio interrupted. Reconnecting…"
                    if self.closed.wait(0.25) or not permitted():
                        return
                    self.error = ""
        except Exception as exc:
            log.exception("meeting audio %s", self.source)
            self.error = f"audio: {exc}"
        finally:
            self.capture_done.set()

    def _queued(self):
        while self.rec.current is self.owner and not self.closed.is_set():
            shieldpolicy.require_unprotected(self.revision)
            try:
                yield self.q.get(timeout=0.1)
            except queue.Empty:
                if self.capture_done.is_set() and self.q.empty():
                    return

    def run(self):
        from voice import VOICE
        capture = threading.Thread(target=self._capture, daemon=True, name=f"meeting-audio-{self.source}")
        capture.start()
        try:
            model = VOICE._ensure_model(self.revision)  # shared with push-to-talk, already loaded if voice was used
            audio = self._queued()
            while self.rec.recording.is_set() or not self.q.empty():
                if not self._session(model, audio):
                    break
        except Exception as e:
            log.exception("meeting track %s", self.source)
            self.error = str(e)
        finally:
            self.closed.set()
            capture.join()
            while not self.q.empty():
                self.q.get_nowait()
            self.level = 0.0

    def _session(self, model, audio):
        from voice import VOICE
        shieldpolicy.require_unprotected(self.revision)
        s = model.get_audio_client().create_live_transcription_session()
        s.settings.sample_rate, s.settings.channels = RATE, 1
        lang = _cfg.get("meetings_language")
        if lang:
            s.settings.language = lang
        s.start()
        born = time.time()
        st = {"buf": "", "t0": None, "last": time.time()}
        lock = threading.Lock()

        def close(text):
            if st["t0"] is not None:
                who, voice = self.who, None
                if self.voices is not None:
                    try:
                        voice = speakers.voice_print(self.audio_between(st["t0"], self.fed - 1.0))
                        who = self.voices.label(self.voices.assign(voice))
                    except Exception as e:
                        log.warning("voice label: %s", e)
                segment = self.rec.add(who, st["t0"], text, owner=self.owner, revision=self.revision, src=self.source)
                if segment is not None and self.voices is not None:
                    self.voices.remember(segment, voice)
            st["buf"], st["t0"] = "", None

        def reader():
            for r in s.get_stream():
                if self.rec.current is not self.owner or self.closed.is_set():
                    break
                if r.is_final:
                    continue
                with lock:
                    if st["t0"] is None:  # first word of a sentence; the model lags the audio by ~1 s
                        st["t0"] = max(0.0, self.fed - 1.0)
                    st["buf"] += r.content[0].text
                    st["last"] = time.time()
                    while (m := TAG.search(st["buf"])):
                        rest = st["buf"][m.end():]
                        close(st["buf"][:m.start()])
                        st["buf"] = rest
                        if rest.strip():
                            st["t0"] = max(0.0, self.fed - 1.0)
                    self.partial = st["buf"].strip()

        rt = threading.Thread(target=reader, daemon=True)
        rt.start()
        rotated = False
        try:
            for chunk in audio:  # ends when the meeting stops and the queued audio is used up
                shieldpolicy.require_unprotected(self.revision)
                s.append(chunk)
                if self.voices is not None:
                    with lock:
                        self.keep_audio(chunk)
                self.fed += len(chunk) / 2 / RATE
                self.level = float(np.abs(np.frombuffer(chunk, np.int16)).mean() / 3000) if self.q.qsize() < 5 else 0.0
                VOICE.last_used = time.time()  # keep the speech model loaded while the meeting runs
                with lock:
                    quiet = time.time() - st["last"] > 1.5
                    if quiet and st["buf"].strip():  # 1.5 s pause closes the sentence
                        close(st["buf"])
                        self.partial = ""
                    if quiet and not st["buf"].strip() and time.time() - born > ROTATE_AFTER:
                        rotated = True
                        break  # fresh session at a pause
        finally:
            try:
                shieldpolicy.require_unprotected(self.revision)
                if self.rec.current is self.owner:
                    s.append(bytes(RATE * 2))  # Flush while the original grant still holds.
                    time.sleep(0.3)
            except Exception:
                pass  # A failed final append still needs to release the session.
            try:
                s.stop()
            except Exception:
                pass
            rt.join(timeout=10)
            with lock:
                if st["buf"].strip():
                    close(st["buf"])
                self.partial = ""
        return rotated

    AUDIO_KEEP = 30  # seconds of recent audio held in memory for voice prints

    def keep_audio(self, chunk: bytes):
        self.audio += chunk
        extra = len(self.audio) - self.AUDIO_KEEP * RATE * 2
        if extra > 0:
            extra += extra % 2
            del self.audio[:extra]
            self.audio_t0 += extra / 2 / RATE

    def audio_between(self, t0: float, t1: float) -> bytes:
        a = max(0, int((t0 - self.audio_t0) * RATE)) * 2
        b = max(0, int((t1 - self.audio_t0) * RATE)) * 2
        return bytes(self.audio[a:b])


# --------------------------------------------------------------------------- recorder (one meeting at a time)


class Recorder:
    def __init__(self):
        self.lock = threading.Lock()
        self.recording = threading.Event()
        self.current: dict | None = None
        self.tracks: list[Track] = []
        self.t_start = 0.0
        self.processing: dict[str, str] = {}  # id -> phase

    def start(self, sources: str = "both", title: str = "", auto_app: str | None = None, *, microphone=None) -> dict:
        with self.lock:
            if self.current:
                return self.status()
            self.revision = shieldpolicy.require_unprotected()
            readiness = mac_audio_readiness()
            blocked = next((message for source, message in readiness.items() if sources in (source, "both")), None)
            if blocked:
                raise ValueError(blocked)
            self.microphone = None
            if microphone is not None and sources in ("both", "mic"):
                if microphone not in input_devices():
                    raise ValueError("Choose a microphone from the current device list.")
                self.microphone = (microphone["id"], microphone["name"])
            mid = secrets.token_hex(6)
            self.t_start = time.time()
            self.current = {"id": mid, "started": self.t_start, "title": title.strip()[:120], "sources": sources,
                            "segments": [], "status": "recording", "notes": None, "duration": 0}
            if auto_app:  # started for a detected call: stops by itself when that app lets go of the mic
                self.current["auto_app"] = auto_app
                self.current["title_auto"] = True  # "Zoom call": the calendar event's name or the notes' title wins
            self.recording.set()
            self.tracks = []
            if sources in ("both", "mic"):
                self.tracks.append(Track(self, "mic", "You" if sources == "both" else "Speaker"))
            if sources in ("both", "system"):
                self.tracks.append(Track(self, "system", "Others"))
            for t in self.tracks:
                t.thread.start()
            save(self.current)
            threading.Thread(target=self._autosave, args=(mid,), daemon=True).start()
            if _cfg.get("meetings_calendar", True):
                meetingcalendar.lookup_async(self.t_start, auto_app or "", lambda event: self._calendar(mid, event))
            log.info("meeting %s started (%s)", mid, sources)
            return self.status()

    def add(self, who: str, t: float, text: str, *, owner=None, revision=None, src=None) -> dict | None:
        """Add one transcript line; returns it, or None when it was dropped (empty, an echo, or a stale track)."""
        text = " ".join(text.split())
        if not re.search(r"[^\W\d_]", text):
            return None
        with self.lock:
            m = self.current
            if not m or (owner is not None and m is not owner):
                return None
            if revision is not None:
                try:
                    shieldpolicy.require_unprotected(revision)
                except PermissionError:
                    return None
            # speakers + laptop mic: the mic can pick up what the PC plays. Keep the system audio copy only.
            mine = _source_of(src, who)
            low = text.lower()
            for s in reversed(m["segments"][-12:]):
                other = {_source_of(s.get("src"), s["who"]), mine} == {"mic", "system"}
                if other and abs(s["t"] - t) < 12 and difflib.SequenceMatcher(None, low, s["text"].lower()).ratio() > 0.6:
                    if mine == "mic":
                        return None
                    m["segments"].remove(s)  # the echo arrived first
                    break
            segment = {"t": round(t, 1), "who": who, "text": text}
            if src:
                segment["src"] = src
            m["segments"].append(segment)
            m["segments"].sort(key=lambda s: s["t"])
            return segment

    def _calendar(self, mid: str, event: dict | None):
        with self.lock:
            if event and self.current and self.current["id"] == mid:
                apply_calendar(self.current, event)

    def _autosave(self, mid):
        while self.recording.is_set() and self.current and self.current["id"] == mid:
            time.sleep(20)
            with self.lock:
                if self.current and self.current["id"] == mid:
                    self.current["duration"] = round(time.time() - self.t_start)
                    save(self.current)

    def stop(self, summarize: bool = True) -> dict:
        with self.lock:
            m = self.current
            if not m:
                return {"recording": False}
            self.recording.clear()
            tracks = tuple(self.tracks)
        for t in tracks:
            t.thread.join(timeout=15)
        with self.lock:
            if self.current is not m:
                return {"recording": False, "id": m["id"]}
            for t in tracks:  # settle voice labels with the whole meeting in view, then forget the voice prints
                if t.voices is not None:
                    try:
                        t.voices.settle(m["segments"], t.who)
                    except Exception as e:
                        log.warning("voice labels for %s: %s", t.source, e)
                    t.voices = None
                t.audio = bytearray()
            m["duration"] = round(time.time() - self.t_start)
            m["status"] = "processing" if summarize else "interrupted"
            save(m)
            self.current, self.tracks = None, []
        log.info("meeting %s stopped: %d segments, %d s", m["id"], len(m["segments"]), m["duration"])
        if summarize:
            self.queue_notes(m["id"])
        return {"recording": False, "id": m["id"]}

    def queue_notes(self, mid, field="all"):
        with self.lock:
            if mid in self.processing or (self.current and self.current["id"] == mid) or not _path(mid).is_file():
                return False
            self.processing[mid] = "queued"
        args = (mid,) if field == "all" else (mid, field)
        threading.Thread(target=self.process, args=args, daemon=True, name="meeting-notes").start()
        return True

    def process(self, mid: str, field="all"):
        self.processing[mid] = "writing notes"
        m = None
        try:
            m = load(mid)
            m["status"] = "processing"
            if "calendar" not in m and _cfg.get("meetings_calendar", True):  # e.g. Calendar access came later
                apply_calendar(m, meetingcalendar.event_at(m["started"], m.get("auto_app", "")))
            if not m["segments"]:
                m["notes"] = {"title": m.get("title") or "Empty recording", "summary": "No speech was heard.",
                              "key_points": [], "decisions": [], "action_items": [], "open_questions": []}
            else:
                progress = lambda p: self.processing.__setitem__(mid, p)
                if field == "all":
                    try:
                        name_speakers(m, progress)
                    except Exception as e:  # names are a nicety: the notes still get written
                        log.warning("naming speakers in %s: %s", mid, e)
                    m["notes"] = write_notes(m, progress)
                else:
                    rewritten = write_notes(m, progress, field=field)
                    notes = m.get("notes") or {}
                    if field == "action_items":
                        completed = {(a.get("task"), a.get("owner"), a.get("due"))
                                     for a in notes.get(field, []) if a.get("done")}
                        for item in rewritten[field]:
                            item["done"] = (item.get("task"), item.get("owner"), item.get("due")) in completed
                    m["notes"] = {**notes, field: rewritten[field]}
            if not m.get("title") or (m.get("title_auto") and m["notes"].get("title")):
                m["title"] = m["notes"].get("title") or m.get("title") or f"Meeting {datetime.fromtimestamp(m['started']):%b %d %H:%M}"
                m.pop("title_auto", None)
            m["status"] = "done"
            m.pop("error", None)
            if field == "all":
                _promises(m)
        except Exception as e:
            log.exception("meeting notes %s", mid)
            if m is not None:
                m["status"], m["error"] = "error", str(e)
        finally:
            with self.lock:
                try:
                    if m is not None and _path(mid).is_file():
                        save(m)
                finally:
                    self.processing.pop(mid, None)

    def status(self) -> dict:
        m = self.current
        out = {"recording": bool(m), "processing": dict(self.processing), "call": WATCH.public()}
        if m:
            out.update(id=m["id"], elapsed=round(time.time() - self.t_start), sources=m["sources"], auto_app=m.get("auto_app"),
                       tracks=[{"who": t.who, "level": round(min(1.0, t.level), 2), "partial": t.partial,
                                "error": t.error} for t in self.tracks],
                       segments=len(m["segments"]))
        else:
            out["audio_readiness"] = mac_audio_readiness()
        return out

    def live(self, since: int = 0) -> dict:
        m = self.current
        if not m:
            return {"recording": False, "segments": []}
        with self.lock:
            segs = m["segments"][since:]
        return {**self.status(), "recording": True, "from": since, "segments": segs, "count": len(m["segments"])}

    def resume_unfinished(self):
        """After a crash or restart: write notes for meetings that never got them."""
        for m in all_meetings():
            if m.get("status") in ("recording", "processing", "interrupted"):
                log.info("finishing meeting %s left %s", m["id"], m["status"])
                self.process(m["id"])

    def shutdown(self):
        if self.current:
            self.stop(summarize=False)


REC = Recorder()


def _promises(m: dict):
    """Offer what you committed to in this meeting ("I'll send the deck Friday") as reminders (promises.py)."""
    try:
        import promises
        me = ()
        if _cfg.get("capy_memory", True):
            import capymem
            me = (str(capymem.profile().get("name") or ""),)
        promises.from_meeting(m, _cfg, me)
    except Exception as e:  # a nicety: the notes are what matters
        log.warning("promises from meeting %s: %s", m.get("id"), e)


def apply_calendar(m: dict, event: dict | None):
    """Attach the calendar event to a meeting: its name becomes the title unless the user typed one."""
    m["calendar"] = event or {}
    if event and event.get("title") and (not m.get("title") or m.get("title_auto")):
        m["title"] = event["title"]
        m.pop("title_auto", None)


def _source_of(src, who) -> str | None:
    """Which track a line came from. Lines saved before voice labels only carry their label."""
    return src or {"You": "mic", "Others": "system"}.get(who)


# --------------------------------------------------------------------------- call detection ("Take meeting notes?")


def mic_source():
    """The module that answers "which apps use the microphone?": WASAPI sessions on Windows, Core Audio on a Mac."""
    import sys
    if sys.platform == "darwin":
        import calls_mac
        return calls_mac
    import calls
    return calls


def _on_battery() -> bool:
    try:
        import power
        return not power.status()["ac"]
    except Exception:
        return False


class CallWatcher:
    """Every 2 s: which call apps hold an active microphone session? Offer (or start) notes once per call, and
    stop notes that it started when the app lets go of the mic."""
    POLL = 2           # seconds between checks while a call app has the mic, or on AC power
    BATTERY_POLL = 5   # on battery with no call app on the mic: the offer comes at most 3 s later
    IDLE_POLL = 10     # call detection is off and nothing is being recorded
    HOLD = 8       # seconds the mic must be in use before asking (skips short probes and voice typing blips)
    GRACE = 20     # seconds without the mic before a call counts as over (rejoins, device switches)

    def __init__(self):
        self.first_seen: dict[str, float] = {}
        self.handled: set[str] = set()   # asked/started/snoozed during the current call
        self.gone_since: float | None = None
        self.prompt: dict | None = None  # {"app", "t"} while a "Take notes?" offer is open
        self.last_error = ""
        self.ended: dict | None = None   # {"app", "id", "t"} after an auto-stop, for the tray notification

    def public(self) -> dict:
        return {"active": sorted(self.first_seen), "prompt": self.prompt, "ended": self.ended,
                "mode": _cfg.get("meetings_detect", "ask") if _cfg else "ask"}

    def run(self, stop: threading.Event):
        calls = mic_source()
        own = {os.getpid()}
        interval = self.POLL
        while not stop.wait(interval):
            interval = self.POLL
            if shieldpolicy.enabled():
                self.prompt = None
                if REC.current:
                    REC.stop(summarize=False)
                continue
            mode = _cfg.get("meetings_detect", "ask")
            if mode == "off" and not REC.current:  # nothing to offer or auto-stop: don't ask the OS who has the mic
                self.first_seen.clear()
                self.handled.clear()
                self.prompt = None
                interval = self.IDLE_POLL
                continue
            try:
                users = calls.mic_users()
                self.last_error = ""
            except Exception as e:
                if str(e) != self.last_error:
                    log.warning("call detection: %s", e)
                self.last_error = str(e)
                continue
            ignore = {a.lower() for a in _cfg.get("meetings_detect_ignore") or []}
            browsers_ok = _cfg.get("meetings_detect_browsers", False)  # browsers also use the mic for dictation
            apps = {u["app"] for u in users if u["app"] and u["pid"] not in own and u["app"].lower() not in ignore
                    and (browsers_ok or u["app"] not in calls.BROWSERS)}
            if not apps and not REC.current and _on_battery():
                interval = self.BATTERY_POLL  # no call on the mic: look less often to save battery
            now = time.time()
            for a in list(self.first_seen):
                if a not in apps:  # call over (or never was one): forget it, so the next call asks again
                    self.first_seen.pop(a)
                    self.handled.discard(a)
                    if self.prompt and self.prompt["app"] == a:
                        self.prompt = None
            for a in apps:
                self.first_seen.setdefault(a, now)
            if self.prompt and now - self.prompt["t"] > 90:
                self.prompt = None
            cur = REC.current
            if cur:
                app = cur.get("auto_app")
                if app and _cfg.get("meetings_autostop", True):
                    if app in apps:
                        self.gone_since = None
                    else:
                        self.gone_since = self.gone_since or now
                        if now - self.gone_since >= self.GRACE:
                            log.info("%s released the microphone: stopping meeting notes", app)
                            self.gone_since = None
                            r = REC.stop()
                            self.ended = {"app": app, "id": r.get("id"), "t": now}
                            self._tell("ended", app)
                continue
            self.gone_since = None
            if mode == "off":
                continue
            ready = sorted((a for a in apps if a not in self.handled and now - self.first_seen[a] >= self.HOLD),
                           key=lambda a: (a in calls.BROWSERS, self.first_seen[a]))  # real call apps before browsers
            if not ready:
                continue
            app = ready[0]
            if mode == "ask" and _quiet and _quiet():
                continue  # Do not disturb / presenting: don't pop up; ask once that ends if the call is still on
            self.handled.add(app)
            if mode == "auto":
                log.info("call detected in %s: starting meeting notes", app)
                try:
                    REC.start("both", f"{app} call", auto_app=app)
                except (PermissionError, ValueError) as e:  # ValueError: a Mac audio permission is missing
                    log.info("could not start notes for %s: %s", app, e)
                    continue
                self._tell("started", app)
            else:
                log.info("call detected in %s: offering meeting notes", app)
                self.prompt = {"app": app, "t": now, "shown": False}
                if _prompt:
                    try:
                        self.prompt["shown"] = bool(_prompt(app))  # False: Click to Do is off; the tray notifies instead
                    except Exception as e:
                        log.warning("could not show the meeting prompt: %s", e)

    def _tell(self, event: str, app: str):
        if _notify and not (_quiet and _quiet()):
            try:
                _notify(event, app)
            except Exception as e:
                log.warning("could not show the %s notice: %s", event, e)

    def answer(self, app: str, choice: str) -> dict:
        """The prompt's buttons: take (start notes), later (not for this call), never (never for this app)."""
        if self.prompt and self.prompt["app"] == app:
            self.prompt = None
        self.handled.add(app)
        if choice == "take":
            return REC.start("both", f"{app} call", auto_app=app)
        if choice == "never":
            return {"ignore": app}
        return {"ok": True}


WATCH = CallWatcher()


# --------------------------------------------------------------------------- notes (Gemma on the NPU)


def _llm(messages: list, max_tokens: int, temperature=0.2) -> str:
    body = json.dumps({"model": _cfg["llm_model"], "messages": messages, "max_tokens": max_tokens,
                       "temperature": temperature}).encode()
    req = urllib.request.Request(_cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
    with shieldlocal.open_model(req, timeout=600) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"].strip()


SYSTEM = ("You write accurate meeting notes from a transcript. Use only what is said in the transcript; never invent "
          "names, dates, numbers or decisions. 'You' is the person who recorded the meeting; 'Others' is everyone "
          "heard through the computer (it can be several people). 'Speaker 1', 'Speaker 2'… are different voices, "
          "and a line may start with a person's name instead of a label. Speech recognition may have small errors. "
          "The owner of an action item is whoever committed to it: a name if one is known, otherwise the label of the "
          "line where someone says 'I will…'. Never assign a task to 'You' that someone else took on.")

JSON_SPEC = ('Reply with only a JSON object with these keys: "title" (at most 8 words), "summary" (2-4 sentences), '
             '"key_points" (list of short strings), "decisions" (list of strings), "action_items" (list of objects '
             'with "task", "owner" and "due"; use "" when the owner or due date was not said), "open_questions" '
             '(list of strings). Use empty lists when there is nothing.')


def _parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in model reply")
    raw = m.group(0)
    try:
        d = json.loads(raw)
    except json.JSONDecodeError:
        d = json.loads(re.sub(r",\s*([}\]])", r"\1", raw))  # trailing commas
    out = {"title": str(d.get("title", ""))[:100], "summary": str(d.get("summary", ""))}
    for k in ("key_points", "decisions", "open_questions"):
        out[k] = [str(x) for x in (d.get(k) or []) if str(x).strip()]
    items = []
    for a in d.get("action_items") or []:
        if isinstance(a, str):
            a = {"task": a}
        if isinstance(a, dict) and str(a.get("task", "")).strip():
            items.append({"task": str(a.get("task")), "owner": str(a.get("owner") or ""), "due": str(a.get("due") or "")})
    out["action_items"] = items
    return out


def _chunks(m: dict, words: int) -> list[str]:
    parts, cur, n = [], [], 0
    for line in transcript_text(m).split("\n"):
        k = len(line.split())
        if cur and n + k > words:
            parts.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line)
        n += k
    if cur:
        parts.append("\n".join(cur))
    return parts


def write_notes(m: dict, progress=lambda p: None, *, field="all") -> dict:
    err = _ensure_llm(_cfg)
    if err:
        raise RuntimeError(err)
    when = datetime.fromtimestamp(m["started"])
    ctx = f"Meeting recorded {when:%A %B %d, %Y at %H:%M}, {round(m.get('duration', 0) / 60)} minutes."
    if (m.get("calendar") or {}).get("title"):
        ctx += f" Calendar event: {m['calendar']['title']}."
    if attendees_line(m):
        ctx += f" Invited: {attendees_line(m)}. Use these spellings for names."
    text = transcript_text(m)
    spec = {"summary": 'Return only a JSON object with "summary" (2–4 sentences).',
            "action_items": 'Return only a JSON object with "action_items", a list of {"task", "owner", "due"} objects. Use empty strings for unstated owners or dates.'}.get(field, JSON_SPEC)
    if len(text.split()) <= SINGLE_PASS_WORDS:
        progress("writing notes")
        reply = _llm([{"role": "system", "content": SYSTEM},
                      {"role": "user", "content": f"{ctx}\n\nTranscript:\n{text}\n\n{spec}"}], 1100)
    else:
        parts = _chunks(m, CHUNK_WORDS)
        partial = []
        for i, p in enumerate(parts, 1):
            progress(f"reading part {i} of {len(parts)}")
            partial.append(_llm([{"role": "system", "content": SYSTEM},
                                 {"role": "user", "content": f"{ctx} This is part {i} of {len(parts)} of the transcript:\n{p}\n\n"
                                  "Write compact notes for this part: the main points, any decisions, any action items "
                                  "(who does what, by when) and open questions. Keep timestamps like [12:30]. "
                                  "Plain bullet points, at most 250 words."}], 450))
        progress("combining notes")
        joined = "\n\n".join(f"Notes for part {i}:\n{p}" for i, p in enumerate(partial, 1))
        reply = _llm([{"role": "system", "content": SYSTEM},
                      {"role": "user", "content": f"{ctx}\n\nThese are notes from each part of one meeting, in order:\n\n"
                       f"{joined}\n\nCombine them into notes for the whole meeting. {spec}"}], 1100)
    try:
        return _parse(reply)
    except Exception:
        log.warning("notes were not JSON, retrying: %s", reply[:200])
        reply = _llm([{"role": "system", "content": SYSTEM},
                      {"role": "user", "content": f"Turn these notes into the required format.\n\n{reply}\n\n{spec}"}], 1100)
        return _parse(reply)


GENERIC_LABEL = re.compile(r"(Others|Speaker(?: \d{1,2})?)")


def name_speakers(m: dict, progress=lambda p: None) -> dict:
    """Put names on voice labels when the meeting makes them clear ("Thanks, Dana", "Hi, I'm Sam from finance").
    Names the user chose are kept. A name is only accepted if it is said in the transcript or is a calendar
    attendee, so the model can't invent one. Updates m["speakers"] and returns it."""
    names = dict(m.get("speakers") or {})
    open_labels = [w for w in voice_labels(m) if GENERIC_LABEL.fullmatch(w) and (names.get(w) or {}).get("by") != "user"]
    if not open_labels:
        return names
    err = _ensure_llm(_cfg)
    if err:
        raise RuntimeError(err)
    progress("naming speakers")
    attendees = [a.get("name") for a in (m.get("calendar") or {}).get("attendees") or [] if a.get("name")]
    text = transcript_text(m)
    words = text.split()
    if len(words) > SINGLE_PASS_WORDS:
        text = " ".join(words[:SINGLE_PASS_WORDS])  # people usually introduce and greet each other early on
    labels = ", ".join(f'"{w}"' for w in open_labels)
    hint = f"Invited to this meeting: {', '.join(attendees)}.\n" if attendees else ""
    reply = _llm([{"role": "system", "content": "You work out who is speaking in a meeting transcript. Each line starts "
                   "with a voice label. Only name a label when the transcript makes it clear: the person says their own "
                   "name, or is greeted, thanked or answered by name right before or after their line. Never guess."},
                  {"role": "user", "content": f"{hint}Transcript:\n{text}\n\nFor each of these labels: {labels}, give "
                   "the speaker's name, or \"\" when the transcript doesn't make it clear. Reply with only a JSON object "
                   "mapping each label to a name."}], 200, temperature=0)
    found = re.search(r"\{.*\}", reply, re.S)
    guesses = json.loads(found.group(0)) if found else {}
    said = " ".join(s["text"] for s in m["segments"]).lower()
    known = {a.lower() for a in attendees}
    taken = {(v or {}).get("name", "").lower() for v in names.values()}
    for label in open_labels:
        name = " ".join(str(guesses.get(label) or "").split())[:40]
        first = name.split(" ")[0].lower() if name else ""
        if (not name or GENERIC_LABEL.fullmatch(name) or name.lower() in taken
                or not (re.search(rf"\b{re.escape(first)}\b", said) or name.lower() in known)):
            continue
        names[label] = {"name": name, "by": "capy"}
        taken.add(name.lower())
    m["speakers"] = names
    return names


def ask_context(m: dict, q: str, budget_words=3000) -> str:
    """Notes plus the transcript, or the parts of it that best match the question when it's too long."""
    n = m.get("notes") or {}
    head = json.dumps({k: n.get(k) for k in ("summary", "key_points", "decisions", "action_items", "open_questions")},
                      ensure_ascii=False)
    text = transcript_text(m)
    if len(text.split()) > budget_words:
        lines = text.split("\n")
        words = set(w for w in re.findall(r"\w+", q.lower()) if len(w) > 2)
        windows = []
        for i in range(0, len(lines), 8):
            win = lines[max(0, i - 4):i + 12]
            score = sum(1 for w in words for line in win if w in line.lower())
            windows.append((score, i, win))
        keep, used = [], 0
        for score, i, win in sorted(windows, key=lambda w: (-w[0], w[1])):
            k = sum(len(x.split()) for x in win)
            if used + k > budget_words:
                break
            keep.append((i, win))
            used += k
        text = "\n...\n".join("\n".join(w) for _, w in sorted(keep))
    when = datetime.fromtimestamp(m["started"])
    people = f"Attendees: {attendees_line(m)}\n" if attendees_line(m) else ""
    return (f"Meeting: {m.get('title') or 'untitled'} ({when:%A %B %d, %Y %H:%M}, {round(m.get('duration', 0) / 60)} min)\n{people}"
            f"Notes: {head}\n\nTranscript:\n{text}")
