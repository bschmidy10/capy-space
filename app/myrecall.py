"""Capy Space - a private, on-device Recall-style screen memory for Windows on Snapdragon.

Captures the screen when it changes, reads text with Windows OCR, indexes it for keyword
and semantic search, and answers questions with a local LLM. Everything stays on this PC:
  * screenshots are encrypted with Windows DPAPI (only this Windows user can decrypt them)
  * the web UI listens on 127.0.0.1 only and requires a random access token
  * embeddings come from a local llama-server; answers from the local GenieX NPU server
"""
from __future__ import annotations

import collections
import ctypes
import hashlib
import http.client
import http.server
import io
import json
import logging
import math
import os
import re
import secrets
import socket
import stat
import sqlite3
import capydb
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path

import osenv  # noqa: F401  (sets LOCALAPPDATA on macOS/Linux before the modules below read it)
from osenv import EXE, IS_WINDOWS, bin_dir, profile_root
import numpy as np
from PIL import Image, ImageChops, ImageOps, UnidentifiedImageError

from branding import DISPLAY_NAMES, HUB_TITLES
import attachments
import capyutilities
import clipprivacy
import clipstore
from activemode import COMPANION
from activeoverlay import windows_appearance
import moment
import history as historydb
import foreground
import meetings
import workspaces
import trustedlocal
import shieldlocal
import shieldpolicy
import power
import capyplatform

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # sibling modules (upscale.py)

ROOT = profile_root()
DATA = ROOT / "data"
FRAMES = DATA / "frames"
DB_PATH = DATA / "myrecall.db"
CONFIG_PATH = ROOT / "config.json"
STATE_PATH = DATA / "state.json"
TOKEN_PATH = DATA / "token.txt"
WEB_DIR = Path(__file__).with_name("web")
MAX_JSON_REQUEST = 32 * 1024 * 1024

def source_fingerprint(directory):
    """Hash the names and exact bytes of the top-level runtime Python modules once at startup."""
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(directory.glob("*.py"), key=lambda p: p.name)}
    manifest = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"version": 1, "sha256": hashlib.sha256(manifest).hexdigest(), "files": files}


STARTUP_FINGERPRINT = source_fingerprint(Path(__file__).resolve().parent)
# Installed native assets are measured separately so existing source-release IDs
# remain comparable. A hash here describes the file at startup, not a loaded DLL.
def native_fingerprint(directory):
    names = ("capy_pixels.dll", "capy_runtime.dll", "capy_storage.dll", "capy_platform.dll",
             "capy_model.dll", "capy_shield.dll", "capy_clipboard.dll", "capy_send.dll",
             "capy_find.dll", "capy_session.dll", "capy-find.exe", "capy_vision.dll", "capy-faces.exe",
             "capy_history.dll", "capy-speech.exe", "capy-session-broker.exe", "capy-hub.exe")
    hashes = {}
    for name in names:
        try:
            with (directory / name).open("rb") as source:
                hashes[name] = hashlib.file_digest(source, "sha256").hexdigest()
        except FileNotFoundError:
            continue
        except OSError:
            hashes[name] = None
    return hashes


STARTUP_NATIVE_FILES = native_fingerprint(bin_dir(ROOT))
# Only execution settings are fingerprinted. Personal preferences and credentials stay outside the release record.
POLICY_KEYS = ("llm_model", "llm_spec", "sim_auto", "sim_mode", "sim_proposer", "grounding_profiles",
               "grounding_ambiguity_profiles", "lock_with_hello", "lock_minutes", "web_auto")


def policy_fingerprint(cfg):
    values = {key: cfg.get(key) for key in POLICY_KEYS}
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {"schema": 1, "sha256": hashlib.sha256(encoded).hexdigest()}



DEFAULT_CONFIG = {
    "interval_seconds": 3,
    "min_change": 2.5,                 # mean pixel difference (0-255) on a 64x40 thumbnail
    "min_text_change": 0.08,           # fraction of words that must differ from the last frame
    "idle_pause_seconds": 300,         # stop capturing after this long without keyboard/mouse input
    "input_free_recheck_seconds": 60,  # with no input since the last check, skip screenshots for up to this long
    "llm_unload_on_battery_minutes": 15,  # on battery, free the chat model after this long unused (0 = keep it loaded)
    "llm_unload_idle_minutes": 60,     # plugged in, free the chat model after this long unused (0 = keep it loaded)
    "memory_limit_mb": 0,              # restart the Capy service above this footprint (0 = automatic, see memguard.py)
    "retention_days": 30,
    "app_history_rules": [],
    "image_max_width": 1920,
    "image_quality": 60,
    "web_port": 18200,
    "embed_port": 18190,
    "embed_model": "models/embeddinggemma-300M-Q8_0.gguf",  # A/B 2026-11-27: memory recall 0.60 -> 0.90, ~40% faster than nomic
    "llm_url": "http://127.0.0.1:18181/v1",
    "llm_model": "local/capy-chat-vl:Q4_0",  # same Gemma + Google's vision projector (images too)
    "llm_autostart": True,
    "clicktodo": True,
    "clicktodo_hotkey": "ctrl+alt+q",
    "livecaptions": True,
    "captions_hotkey": "ctrl+alt+l",
    "captions_source": "system",          # "system" (what's playing) or "mic"
    "meetings_detect": "ask",             # when a call app uses the mic: "ask" (offer notes), "auto" (just start), "off"
    "meetings_detect_ignore": [],         # apps never to offer notes for, e.g. ["Chrome"]
    "meetings_autostop": True,            # stop + write notes when the call app releases the mic
    "meetings_detect_browsers": False,    # also offer notes when a browser uses the mic (Meet, web Teams; also dictation)
    "dnd": False,                         # Do not disturb: no Capy Space prompts or notifications
    "theme": "auto",                      # "auto" (follow Windows light/dark), "dark" or "light"
    "hub_style": "overlay",               # full-screen glass, active cursor companion, or classic window
    "web_auto": True,                     # go online by itself for live questions (scores, news, weather, markets...)
    "web_home_city": "",                  # weather when no city is named
    "web_units": "us",                    # "us" (°F, mph) or "metric"
    "web_teams": [],                      # followed teams: kept fresh in the background for instant answers
    "web_topics": [],                     # followed news topics
    "web_brave_key": "",                  # optional Brave Search API key (better general web results)
    "sim_auto": True,                     # self-improvement rounds (SIM) by themselves: plugged in, idle, at most daily
    "sim_proposer": "hybrid",             # who proposes harness fixes: "hybrid" (Gemma drafts on the NPU, Inkling reviews),
                                          # "gemma" (fastest) or "inkling" (Inkling alone, slowest)
    "grounding_ambiguity_profiles": [],     # experimental sports interpretation requires an exact observed runtime match
    "sim_mode": "suggest",                   # "auto" keeps proven fixes; "suggest" waits for your approval
    "capy_memory": True,                  # Capy remembers what you tell it ("remember that…", "my team is…") - encrypted, on this PC
    "capy_learn": True,                   # …and notes durable things you mention in chats (always shown, with Undo)
    "briefing_auto": True,                # first time you open Capy Space in the morning: show the briefing
    "briefing_time": "07:30",             # a "your briefing is ready" toast at this time (when you're at the PC); "" = off
    "activity_images": False,
    "activity_quiet_hours": True,
    "activity_games": [],
    "nudges": True,                       # toasts: your team's game starting / final score, rain coming at home
    "engine_watch": True,                 # once a day: tell me when GenieX ships the faster NPU engine (ggml-hexagon 2.0)
    "screen_aware": True,                 # "what's this error?" -> Capy reads the window you were using (not private ones)
    "backup_folder": "",                  # where backups go (empty: Documents\MyRecall Backups)
    "model_updates": True,                # weekly: look for newer models (searches only; never downloads)
    "clipboard_media": False,             # retain copied formatting and file lists
    "clipboard_images": False,            # retain copied images and screenshots
    "clipboard_history": True,            # remember text you copy (not secrets, password managers or private windows)
    "wake_word": True,                    # say "Hey Capy" to start a voice conversation (offline Windows recognizer)
    "voice_name": "af_heart",             # Kokoro voice for spoken answers
    "deep_draft": True,                   # speed up deep think with the DSpark draft model when it works
    "exclude_private": True,              # never record InPrivate / Incognito / Private Browsing windows
    "exclude_sites": [],                  # websites never recorded, e.g. ["mybank.com", "mail.google.com"]
    "redact_secrets": True,               # cover card numbers, IBANs, ID numbers, API keys, passwords before saving
    "lock_with_hello": True,              # device authentication before showing protected history and files
    "lock_minutes": 0,                    # zero uses the platform session
    "power_save": True,                   # battery-aware: on battery, pause indexing and check the screen less often
    "power_pause_history_on_saver": True, # energy saver on (or battery low): pause screen history, like Windows Recall
    "power_low_percent": 20,              # battery % treated like energy saver
    "captions_language": None,            # None = auto-detect, or e.g. "es"
    "captions_translate_to": "English",   # or "Off", "Spanish", ...
    "captions_show_original": True,
    "captions_save_transcript": False,
    "captions_position": "bottom",
    "fileindex": True,
    "files_roots": None,                  # None = Documents, Desktop, Downloads, Pictures, OneDrive
    "files_max_mb": 200,
    "files_rescan_minutes": 10,
    "files_hotkey": "ctrl+alt+f",
    "clipboard_hotkey": "ctrl+shift+c",
    "clipboard_auto_paste": False,
    "minibar_hotkey": "ctrl+alt+a",       # the floating mini ask bar
    "hub_hotkey": "copilot",              # the Copilot key (Win+Shift+F23), or e.g. "ctrl+alt+space"
    "geniex_exe": str(Path(os.environ["LOCALAPPDATA"]) / "GenieX CLI" / "geniex.exe"),
    "exclude_processes": [
        "ProtonPass.exe", "Proton Pass.exe", "KeePass.exe", "KeePassXC.exe", "1Password.exe",
        "Bitwarden.exe", "LockApp.exe", "CredentialUIBroker.exe", "consent.exe", "LogonUI.exe",
    ],
    "exclude_title_keywords": [
        "InPrivate", "Incognito", "Private Browsing", "Private window", "Proton Pass",
        "Bitwarden", "1Password", "KeePass", "MyRecall", *DISPLAY_NAMES,
    ],
}
if sys.platform == "darwin":
    DEFAULT_CONFIG["wake_word"] = False  # opt-in on a Mac: it keeps the microphone (and its menu-bar light) on
    DEFAULT_CONFIG.update(clipboard_history=False, fileindex=False, files_roots=[])
    # On a Mac, exclude_processes also matches bundle ids (and app names). Password managers, the system's own
    # password and login windows, and Capy Space itself are never recorded.
    DEFAULT_CONFIG["exclude_processes"] = [
        "com.1password.1password", "com.agilebits.onepassword7", "com.bitwarden.desktop", "me.proton.pass.electron",
        "org.keepassxc.keepassxc", "com.apple.keychainaccess", "com.apple.Passwords", "com.apple.loginwindow",
        "com.apple.SecurityAgent", "com.apple.ScreenSaver.Engine", "io.github.bschmidy10.capyspace",
        "1Password", "Bitwarden", "Proton Pass", "KeePassXC", "Keychain Access", "Passwords",
    ]

log = logging.getLogger("myrecall")

# --------------------------------------------------------------------------- config / state


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.is_symlink():
            raise ValueError("Settings must be a local file")
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            with CONFIG_PATH.open("x", encoding="utf-8") as handle:
                json.dump(cfg, handle, indent=2)
            return cfg
        if not isinstance(saved, dict):
            raise ValueError("Settings must be an object")
        for key in ("exclude_private", "redact_secrets", "screen_aware", "fileindex", "clipboard_history",
                    "wake_word", "activity_images", "activity_quiet_hours", "lock_with_hello"):
            if key in saved and type(saved[key]) is not bool:
                raise ValueError(f"Invalid privacy setting: {key}")
        for key in ("exclude_processes", "exclude_title_keywords", "exclude_sites", "files_roots", "activity_games"):
            if key in saved and not (key == "files_roots" and saved[key] is None):
                value = saved[key]
                if not isinstance(value, list) or any(not isinstance(entry, str) for entry in value):
                    raise ValueError(f"Invalid privacy setting: {key}")
        cfg.update(saved)
        if "clipboard_images" not in saved:
            # Older installations had one opt-in for all non-text formats.
            cfg["clipboard_images"] = saved.get("clipboard_media", False) is True
    except (OSError, ValueError, RecursionError) as error:
        log.error("config.json unavailable, collection paused: %s", error)
        cfg.update(clipboard_history=False, screen_aware=False, fileindex=False, wake_word=False,
                   meetings_detect="off", activity_images=False, activity_games=[], config_recovery_required=True)
    return cfg


class State:
    """Small persisted flags shared between threads (paused, etc.)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"paused": sys.platform == "darwin"}
        if STATE_PATH.exists():
            try:
                self.data.update(json.loads(STATE_PATH.read_text()))
                if type(self.data["paused"]) is not bool:
                    self.data["paused"] = True
            except Exception:
                self.data["paused"] = True
        self.last_capture = 0.0
        self.last_skip_reason = ""
        self.frames_today = 0
        self._skip_clip_after = None
        self._ignored_clip_sequence = None

    def skip_next_clip(self):
        with self.lock:
            self._skip_clip_after = _clipboard_sequence()

    def ignore_clipboard_notification(self):
        with self.lock:
            sequence = _clipboard_sequence()
            if self._skip_clip_after is not None:
                if sequence != self._skip_clip_after:
                    self._skip_clip_after = None
                    self._ignored_clip_sequence = sequence
                return True
            return sequence == self._ignored_clip_sequence

    def get(self, k):
        with self.lock:
            return self.data.get(k)

    def set(self, k, v):
        with self.lock:
            self.data[k] = v
            STATE_PATH.write_text(json.dumps(self.data))


# --------------------------------------------------------------------------- encryption at rest (platform layer)


def _dpapi(data: bytes, protect: bool) -> bytes:
    # Name kept for callers; on Windows this is still DPAPI with entropy b"MyRecall-v1" (see platform_windows.py).
    crypto = capyplatform.current().crypto
    return crypto.protect(data, capyplatform.HISTORY) if protect else crypto.unprotect(data, capyplatform.HISTORY)


def encrypt(b: bytes) -> bytes:
    return _dpapi(b, True)


def decrypt(b: bytes) -> bytes:
    return _dpapi(b, False)


# --------------------------------------------------------------------------- foreground window and idle time

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # physical pixels, before any window exists
    except Exception:
        pass


def idle_seconds() -> float:
    return capyplatform.current().capture.idle_seconds()


def foreground_window() -> dict | None:
    """{"hwnd", "title", "exe", "app", "cx", "cy"} of the frontmost window (see capyplatform.ScreenCapture)."""
    return capyplatform.current().capture.foreground_window()


def _clipboard_sequence() -> int:
    if IS_WINDOWS:
        return ctypes.windll.user32.GetClipboardSequenceNumber()
    if sys.platform == "darwin":
        import clipboard_mac
        return clipboard_mac.sequence()
    return 0


# --------------------------------------------------------------------------- OCR (Windows.Media.Ocr / Vision)

def ocr_lines(img: Image.Image) -> list[dict]:
    """[{"text", "words": [{"text", "x", "y", "w", "h"}]}] in image pixels."""
    return capyplatform.current().ocr.lines(img)


def ocr(img: Image.Image) -> str:
    return "\n".join(line["text"] for line in ocr_lines(img))


# --------------------------------------------------------------------------- database

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS frames(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, app TEXT, title TEXT, path TEXT,
  width INTEGER, height INTEGER, text TEXT, emb BLOB);
CREATE INDEX IF NOT EXISTS frames_ts ON frames(ts);
CREATE INDEX IF NOT EXISTS frames_pending ON frames(id) WHERE emb IS NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(
  text, title, app, content='frames', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS frames_ai AFTER INSERT ON frames BEGIN
  INSERT INTO frames_fts(rowid, text, title, app) VALUES (new.id, new.text, new.title, new.app); END;
CREATE TRIGGER IF NOT EXISTS frames_ad AFTER DELETE ON frames BEGIN
  INSERT INTO frames_fts(frames_fts, rowid, text, title, app) VALUES ('delete', old.id, old.text, old.title, old.app); END;
"""


def db() -> sqlite3.Connection:
    return capydb.connect(DB_PATH, rows=True, timeout=30, check_same_thread=False, factory=historydb.Connection)


def init_db():
    with closing(db()) as c:
        c.executescript(SCHEMA)
        clipstore.initialize(c)


_frame_usage_lock = threading.Lock()
_frame_usage = None


def invalidate_frame_usage():
    global _frame_usage
    with _frame_usage_lock:
        _frame_usage = None


def directory_bytes(root, suffix=""):
    total = 0
    directories = [root]
    while directories:
        try:
            with os.scandir(directories.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # retention can remove files during a poll
                    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        directories.append(entry.path)
                    elif stat.S_ISREG(info.st_mode) and entry.name.lower().endswith(suffix):
                        total += info.st_size
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
    return total


def frame_storage_bytes(root):
    """Cache only the approximate storage counter. Lock and recording state stay live."""
    global _frame_usage
    with _frame_usage_lock:
        if _frame_usage and _frame_usage[0] == root and time.monotonic() < _frame_usage[1]:
            return _frame_usage[2]
        total = directory_bytes(root, suffix=".bin")
        _frame_usage = (root, time.monotonic() + 300, total)  # a walk over every snapshot file: not every few seconds
        return total


def delete_frames(c: sqlite3.Connection, where: str, args=()) -> int:
    rows = c.execute(f"SELECT id, path FROM frames WHERE {where}", args).fetchall()
    removed = []
    failures = 0
    for row in rows:
        try:
            for suffix in ("", "_t"):
                (FRAMES / (row["path"] + suffix + ".bin")).unlink(missing_ok=True)
        except OSError:
            # Retain the row so a later attempt can remove the remaining payload.
            failures += 1
        else:
            removed.append((row["id"], row["path"]))
    deleted = 0
    if removed:
        # A capture can arrive during deletion. Only publish the deletions just performed.
        with c:
            deleted = c.executemany("DELETE FROM frames WHERE id=? AND path=?", removed).rowcount
        VEC.invalidate()
    if rows:
        invalidate_frame_usage()
    if failures:
        raise OSError(f"Deleted {deleted} snapshots. Close any app using the remaining {failures} and retry.")
    return deleted


# --------------------------------------------------------------------------- embeddings


class Embedder:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = f"http://127.0.0.1:{cfg['embed_port']}"
        self.proc = None
        self._start_lock = threading.Lock()

    def start(self):
        with self._start_lock:
            self._start()

    def _start(self):
        if self.cfg["embed_port"] != shieldlocal.EMBED:
            raise PermissionError("Embeddings require the installed embedding endpoint.")
        if self.proc and self.proc.poll() is None or _port_open(self.cfg["embed_port"]):
            return
        exe = bin_dir(ROOT) / f"llama-server{EXE}"
        model = ROOT / self.cfg["embed_model"]
        shieldlocal.engine(exe, shieldlocal.EMBED)
        shieldlocal.model_file(model)
        self.proc = subprocess.Popen(
            [str(exe), "-m", str(model), "--embedding", "--pooling", "mean", "--host", "127.0.0.1",
             "--port", str(self.cfg["embed_port"]), "-c", "2048", "-b", "2048", "-ub", "2048", "--threads", "3"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000 | 0x00004000,  # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
        )

    def stop(self):
        if self.proc:
            self.proc.terminate()

    def embed(self, texts: list[str]) -> np.ndarray:
        import embedfmt
        if sys.platform == "darwin" and not _port_open(self.cfg["embed_port"]):
            self.start()
        body = json.dumps({"input": embedfmt.adapt(texts, self.cfg.get("embed_model", ""))}).encode()
        req = urllib.request.Request(self.url + "/v1/embeddings", body, {"Content-Type": "application/json"})
        with shieldlocal.open_model(req, timeout=120) as r:
            data = json.loads(r.read())["data"]
        v = np.array([d["embedding"] for d in sorted(data, key=lambda d: d["index"])], dtype=np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)


class VectorCache:
    """Keep one matrix for the active database and the actual query embedding width."""
    def __init__(self):
        self.lock = threading.Lock()
        self.path = self.present = self.width = self.matrix = None

    def invalidate(self):
        with self.lock:
            self.path = self.present = self.width = self.matrix = None

    @staticmethod
    def _file(c):
        if isinstance(c, historydb.Connection) and not c.in_transaction and not c.history_authorizer:
            return c.history_path
        return None

    def _select(self, path):
        if self.path != path:
            self.present = self.width = self.matrix = None
            self.path = path

    def available(self, c):
        path = self._file(c)
        if path is None:
            return bool(historydb.rows(c, "has_vectors")[0][0])
        with self.lock:
            self._select(path)
            if self.present is None:
                self.present = bool(historydb.rows(c, "has_vectors")[0][0])
            return self.present

    @staticmethod
    def _load(c, width):
        ids, packed = historydb.vectors(c, width)
        matrix = np.frombuffer(packed, dtype=np.float32).reshape(-1, width)
        # The writer produces unit vectors. Restore cosine scaling for oversized legacy
        # vectors without rounding the usual rows. Non-finite rows provide no match.
        batch = max(1, 262144 // width)
        for start in range(0, len(matrix), batch):
            block = matrix[start:start + batch]
            norm2 = np.einsum("ij,ij->i", block, block, dtype=np.float64)
            finite = np.isfinite(norm2)
            block[~finite] = 0
            oversized = finite & (norm2 > 1.00001)
            if oversized.any():
                block[oversized] = block[oversized] / np.sqrt(norm2[oversized, None])
        matrix.setflags(write=False)
        return np.array(ids, dtype=np.int64), matrix

    def get(self, c, width):
        path = self._file(c)
        if path is None:
            return self._load(c, width)
        with self.lock:
            self._select(path)
            if self.width != width:
                self.matrix = self._load(c, width)
                self.width = width
            return self.matrix


VEC = VectorCache()


def reembed_if_model_changed(cfg, embedder: "Embedder", stop: threading.Event):
    """A new search model can't compare against the old one's vectors: clear them all at once, then rebuild in the
    background (screen history + clipboard via embed_worker, files and Capy's memory here). Resumes after a restart."""
    mark = DATA / "embed_model.txt"
    model = cfg.get("embed_model", "")
    try:
        old = mark.read_text(encoding="utf-8").strip()
    except OSError:
        old = "models/nomic-embed-text-v1.5.Q4_K_M.gguf"  # what every earlier install used
    fdb = DATA / "files.db"
    if old != model:
        log.info("search model changed (%s -> %s): rebuilding the meaning index", old, model)
        with closing(db()) as c, clipprivacy.writer(c, truncate=True, compact=False):
            c.execute("UPDATE frames SET emb=NULL")
            c.execute("UPDATE clips SET emb=NULL")
        VEC.invalidate()
        if fdb.exists():
            with closing(capydb.connect(fdb)) as f, f:
                f.execute("UPDATE chunks SET emb=NULL WHERE space='text'")
        import capymem
        with capymem._lock:
            v = capymem.load()
            for it in v["items"]:
                it["vec"] = None
            capymem.save(v)
        mark.write_text(model, encoding="utf-8")
    # rebuild what's missing (also finishes an interrupted rebuild); wait until the model has loaded (503 until then)
    for _ in range(0 if sys.platform == "darwin" else 90):
        if stop.is_set():
            return
        try:
            embedder.embed(["search_query: ready"])
            break
        except Exception:
            stop.wait(2)
    try:
        import capymem
        with capymem._lock:
            v = capymem.load()
            todo = [it for it in v["items"] if not it.get("vec")]
            if todo:
                vecs = embedder.embed([f"search_document: {it['text']}" for it in todo])
                for it, vec in zip(todo, vecs):
                    it["vec"] = [round(float(x), 5) for x in vec]
                capymem.save(v)
    except Exception as e:
        log.info("memory re-embed: %s", e)
    if not fdb.exists():
        return
    f = capydb.connect(fdb, rows=True)
    try:
        while not stop.is_set():
            if power.mode(cfg) == "saver":
                stop.wait(60)
                continue
            rows = f.execute("SELECT ch.id, ch.text, fl.path FROM chunks ch JOIN files fl ON fl.id=ch.file_id "
                             "WHERE ch.space='text' AND ch.emb IS NULL LIMIT 32").fetchall()
            if not rows:
                break
            try:
                vecs = embedder.embed([f"search_document: {Path(r['path']).stem}: {(r['text'] or '')[:3000]}" for r in rows])
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:  # server busy or restarting: try again soon
                log.info("file re-embed waiting: %s", e)
                stop.wait(10)
                continue
            for r, vec in zip(rows, vecs):
                f.execute("UPDATE chunks SET emb=? WHERE id=?", (vec.tobytes(), r["id"]))
            f.commit()
            if power.mode(cfg) == "battery":
                stop.wait(5)
    except Exception as e:
        log.info("file re-embed: %s", e)
    finally:
        f.close()


EMBED_WAKE = threading.Event()  # set when a snapshot or clip is saved: the embedding worker has something to do
EMBED_IDLE_RECHECK = 120         # seconds: also look now and then for rows added some other way (restore, re-embed)


def embed_worker(cfg, embedder: Embedder, stop: threading.Event):
    failures = 0
    with closing(db()) as c:
        while not stop.is_set():
            try:
                pm = power.mode(cfg)
                if pm == "saver":  # catch up when the PC isn't saving energy
                    stop.wait(30)
                    continue
                rows = c.execute("SELECT id, title, text FROM frames WHERE emb IS NULL ORDER BY id DESC LIMIT 8").fetchall()
                clips = c.execute("SELECT id, app, text FROM clips WHERE kind='text' AND emb IS NULL ORDER BY id DESC LIMIT 16").fetchall()
                if not rows and not clips:
                    # Nothing to embed: sleep until something is saved instead of querying the database every 5 s.
                    EMBED_WAKE.wait(EMBED_IDLE_RECHECK)
                    EMBED_WAKE.clear()
                    continue
                if pm == "battery":
                    stop.wait(20)  # on battery: small batches, spaced out, instead of a burst
                if rows:
                    texts = [f"search_document: {r['title']}\n{(r['text'] or '')[:3500]}" for r in rows]
                    vecs = embedder.embed(texts)
                    for r, v in zip(rows, vecs):
                        c.execute("UPDATE frames SET emb=? WHERE id=?", (v.tobytes(), r["id"]))
                    c.commit()
                    VEC.invalidate()
                if clips:
                    vecs = embedder.embed([f"search_document: copied from {r['app']}: {(r['text'] or '')[:3000]}" for r in clips])
                    with clipprivacy.writer(c):
                        for r, v in zip(clips, vecs):
                            c.execute("UPDATE clips SET emb=? WHERE id=? AND app IS ? AND kind='text'",
                                      (v.tobytes(), r["id"], r["app"]))
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                stop.wait(5)  # embedding server still starting
            except Exception as e:
                # Back off (10 s doubling to 5 min) and log a repeating failure once, not every 10 s.
                failures += 1
                if failures == 1:
                    log.exception("embedding worker")
                elif failures in (10, 100) or failures % 1000 == 0:
                    log.warning("embedding worker still failing (%d times): %s", failures, e)
                stop.wait(min(10 * 2 ** min(failures - 1, 5), 300))
            else:
                failures = 0


# --------------------------------------------------------------------------- capture loop


def _words(t: str) -> set[str]:
    return set(re.findall(r"\w{3,}", t.lower()))


def excluded(cfg, fg: dict, *, capture=False) -> str | None:
    if cfg.get("config_recovery_required"):
        return "privacy settings are unavailable"
    if capture and (not fg.get("hwnd") or not fg.get("app") or not fg.get("title")):
        return "couldn't identify the window"
    names = {fg["app"].lower(), (fg.get("bundle") or "").lower()} - {""}
    if any(p.lower() in names for p in cfg["exclude_processes"]):
        return f"excluded app {fg['app']}"
    title = fg["title"].lower()
    # Saved keyword lists can predate either branding; never capture our own branded windows.
    for k in (*cfg["exclude_title_keywords"], *DISPLAY_NAMES):
        if k.lower() in title:
            return f"excluded title keyword '{k}'"
    sites = cfg.get("exclude_sites") or []
    want_private = cfg.get("exclude_private", True)
    if fg.get("hwnd") and (sites or want_private or capture):
        import browser
        if capture:
            b = browser.inspect(fg["hwnd"], fg["app"], fg["title"], need_url=True,
                                need_private=want_private, fresh=True)
        else:
            b = browser.inspect(fg["hwnd"], fg["app"], fg["title"], need_url=bool(sites), need_private=want_private)
        fg["url"] = b["url"]
        if b["browser"] and want_private and b["private"]:
            return "private browsing window"
        if b["browser"] and want_private and b.get("private_unknown"):  # macOS: fail closed
            return f"can't confirm {fg['app']} isn't a private window"
        if b["browser"] and (sites or capture) and b.get("url_unknown"):
            return "couldn't read the website address"
        hit = browser.site_matches(b["host"], b["url"], sites)
        if hit:
            return f"excluded website {hit}"
    return None


CAPTURE_OS = IS_WINDOWS or sys.platform == "darwin"  # screen history, clipboard history, "what's on my screen"


def capture_available() -> bool:
    if not CAPTURE_OS:
        return False
    try:
        return capyplatform.current().capture.permitted()
    except Exception:
        return False


def screen_history_status(cfg, state: State, newest: float | None) -> dict:
    available = capture_available()
    paused = bool(state.get("paused"))
    reason = state.last_skip_reason
    if not CAPTURE_OS:
        mode = "viewer"
    elif sys.platform == "darwin" and (not available or reason == "needs Screen Recording permission"):
        mode = "permission"
    elif not available or reason == "needs macOS 14 or later":
        mode = "unavailable"
    elif cfg.get("config_recovery_required"):
        mode = "settings"
    elif paused:
        mode = "paused"
    elif reason == "energy saver":
        mode = "low_power"
    elif reason == "idle":
        mode = "idle"
    elif reason in ("no visual change", "no text change"):
        mode = "unchanged"
    elif reason in ("no foreground window", "window capture unavailable", "app capture interval",
                    "source changed", "paused"):
        mode = "waiting"
    elif reason == "capture failed":
        mode = "retrying"
    elif reason:
        mode = "skipped"
    else:
        mode = "on" if state.last_capture else "waiting"
    return {"paused": paused, "capture_available": available, "capture_state": mode, "last_saved": newest}


def _request_mac_permissions():
    """First run on a Mac: macOS shows its Screen Recording and Accessibility prompts once. Capy keeps running
    without them (no screen history / OCR instead of app text) and picks them up after a restart."""
    try:
        if not capyplatform.current().capture.request_permission():
            log.info("Screen Recording permission not granted yet: screen history is off until it is")
    except Exception as e:
        log.info("screen permission: %s", e)
    if _CFG.get("screen_aware", True):
        try:
            import platform_macos
            platform_macos.accessibility_trusted(prompt=True)
        except Exception as e:
            log.info("accessibility permission: %s", e)


def nothing_new(idle: float, since_check: float, since_grab: float, cfg) -> bool:
    """No keyboard, mouse or trackpad input since the last check: the screen almost never changes then, so skip the
    screenshot (and its OCR). Still look every input_free_recheck_seconds for things that change on their own."""
    return idle >= since_check and since_grab < cfg.get("input_free_recheck_seconds", 60)


def capture_loop(cfg, state: State, stop: threading.Event):
    import screenctx
    last_small = None
    last_words: set[str] = set()
    last_title = None
    last_window = None
    last_check = last_grab = 0.0
    unchanged = 0
    app_grabs = {}
    mac = sys.platform == "darwin"
    with closing(db()) as c:
        while not stop.is_set():
            pm = power.mode(cfg)
            # battery-aware: half as many checks on battery (each one is a screenshot + compare, sometimes OCR)
            rules = app_history_rules(cfg)
            power_factor = 2 if pm != "full" else 1
            interval = min([cfg["interval_seconds"], *(rule[0] for rule in rules.values())]) * power_factor
            if stop.wait(interval):
                break
            try:
                if state.get("paused") or cfg.get("config_recovery_required"):
                    state.last_skip_reason = "paused"
                    continue
                if pm == "saver" and cfg.get("power_pause_history_on_saver", True):
                    state.last_skip_reason = "energy saver"
                    continue
                idle = idle_seconds()
                if idle > cfg["idle_pause_seconds"]:
                    state.last_skip_reason = "idle"
                    continue
                now = time.monotonic()
                since_check, last_check = now - last_check, now
                if nothing_new(idle, since_check, now - last_grab, cfg):
                    state.last_skip_reason = "no input since the last check"
                    continue
                fg = foreground_window()
                if not fg:
                    state.last_skip_reason = "no foreground window"
                    continue
                reason = excluded(cfg, fg, capture=True)
                if reason:
                    state.last_skip_reason = reason
                    continue
                window = (fg.get("app"), fg.get("hwnd"), fg.get("title"), fg.get("cx"), fg.get("cy"))
                if window != last_window:
                    unchanged = 0
                # On battery, avoid every other screenshot of a stable Mac window
                # during brief inactivity. A window change or new input resumes normal cadence.
                now = time.monotonic()
                app = fg["app"].lower()
                app_interval = rules.get(app, (cfg["interval_seconds"], 0))[0] * power_factor
                if rules and now - app_grabs.get(app, float("-inf")) < app_interval * 0.95:
                    state.last_skip_reason = "app capture interval"
                    continue
                if mac and pm != "full" and idle >= app_interval and unchanged >= 3 and now - last_grab < 2 * app_interval:
                    state.last_skip_reason = "no visual change"
                    continue
                img = screenctx.window_image(fg["hwnd"], max_width=cfg["image_max_width"])
                if img is None:
                    state.last_skip_reason = "window capture unavailable"
                    continue
                if rules:
                    if len(app_grabs) >= 200 and app not in app_grabs:
                        app_grabs.pop(next(iter(app_grabs)))
                    app_grabs[app] = now
                last_window, last_grab = window, time.monotonic()
                small = np.asarray(img.convert("L").resize((64, 40)), dtype=np.float32)
                if (last_small is not None and fg["title"] == last_title
                        and float(np.abs(small - last_small).mean()) < cfg["min_change"]):
                    unchanged += 1
                    state.last_skip_reason = "no visual change"
                    continue
                lines = ocr_lines(img)
                text = "\n".join(line["text"] for line in lines)
                if cfg.get("redact_secrets", True):  # cover card numbers, keys, passwords before anything is saved
                    import redact
                    img, text, n_secrets = redact.redact(img, lines)
                    if n_secrets:
                        log.info("covered %d secret(s) in a snapshot of %s", n_secrets, fg["app"])
                words = _words(text)
                union = words | last_words
                if union and fg["title"] == last_title and len(words ^ last_words) / len(union) < cfg["min_text_change"]:
                    unchanged += 1
                    last_small = small
                    state.last_skip_reason = "no text change"
                    continue
                current = foreground_window()
                if (state.get("paused") or not current or excluded(cfg, current, capture=True)
                        or screenctx.source_identity(current) != screenctx.source_identity(fg)):
                    state.last_skip_reason = "source changed"
                    continue
                save_frame(c, cfg, img, fg, text)
                unchanged = 0
                last_small, last_words, last_title = small, words, fg["title"]
                state.last_capture = time.time()
                state.last_skip_reason = ""
            except PermissionError as e:  # macOS: Screen Recording not granted (yet), or macOS 13
                state.last_skip_reason = ("needs macOS 14 or later" if "macOS 14" in str(e)
                                          else "needs Screen Recording permission")
                log.info("capture: %s", e)
                stop.wait(30)
            except Exception:
                state.last_skip_reason = "capture failed"
                log.exception("capture")
                stop.wait(5)


def save_frame(c, cfg, img: Image.Image, fg: dict, text: str):
    now = time.time()
    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    (FRAMES / day).mkdir(parents=True, exist_ok=True)
    rel = f"{day}/{int(now * 1000)}"
    full = img
    if full.width > cfg["image_max_width"]:
        full = full.resize((cfg["image_max_width"], round(full.height * cfg["image_max_width"] / full.width)), Image.LANCZOS)
    for suffix, im, q in (("", full, cfg["image_quality"]), ("_t", img.resize((360, round(img.height * 360 / img.width)), Image.LANCZOS), 55)):
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=q, method=4)
        (FRAMES / (rel + suffix + ".bin")).write_bytes(encrypt(buf.getvalue()))
    c.execute("INSERT INTO frames(ts, app, title, path, width, height, text) VALUES (?,?,?,?,?,?,?)",
              (now, fg["app"], fg["title"], rel, full.width, full.height, text))
    c.commit()
    EMBED_WAKE.set()


def app_history_rules(cfg):
    rules = {}
    for entry in cfg.get("app_history_rules") or []:
        match = re.fullmatch(r"([^|\r\n]{1,120})\|\s*([0-9]{1,2})\s*\|\s*([0-9]{1,4})", entry) if isinstance(entry, str) else None
        if match and match[1].strip() and 1 <= int(match[2]) <= 60 and 1 <= int(match[3]) <= 3650:
            rules[match[1].strip().lower()] = (int(match[2]), int(match[3]))
    return rules


def retention_loop(cfg, stop: threading.Event):
    with closing(db()) as c:
        while not stop.is_set():
            try:
                now = time.time()
                default = now - cfg["retention_days"] * 86400
                rules = app_history_rules(cfg)
                if rules:
                    switches = "WHEN ? THEN ? " * len(rules)
                    args = tuple(value for app, (_, days) in rules.items() for value in (app, now - days * 86400))
                    n = delete_frames(c, f"ts < CASE lower(app) {switches} ELSE ? END", (*args, default))
                else:
                    n = delete_frames(c, "ts < ?", (default,))
                if n:
                    log.info("retention: deleted %d frames", n)
                clipstore.expire(c, time.time() - cfg["retention_days"] * 86400)
                for d in FRAMES.iterdir() if FRAMES.exists() else []:
                    if d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
            except Exception:
                log.exception("retention")
            stop.wait(1800)


# --------------------------------------------------------------------------- search / ask


def _fts_query(q: str, mode: str) -> str:
    toks = re.findall(r"\w+", q)
    return f" {mode} ".join(f'"{t}"' for t in toks) if toks else ""


def search(c, embedder: Embedder, q: str, limit=40, since: float | None = None) -> list[dict]:
    historydb.check()
    fts_ids: list[int] = []
    snippets: dict[int, str] = {}
    for mode in ("AND", "OR"):
        fq = _fts_query(q, mode)
        if not fq:
            break
        for fid, snippet in historydb.rows(c, "matches", fq, since or None):
            if fid not in snippets:
                fts_ids.append(fid)
                snippets[fid] = snippet
        if len(fts_ids) >= 10:
            break
    vec_ids: list[int] = []
    try:
        cfg = getattr(embedder, "cfg", {})
        model = cfg.get("embed_model") if isinstance(cfg, dict) else None
        if VEC.available(c) and historydb.model_current(c, model):
            historydb.check()
            qv = np.asarray(embedder.embed([f"search_query: {q}"])[0], dtype=np.float32)
            historydb.check()
            if qv.ndim != 1 or qv.size == 0 or not np.isfinite(qv).all():
                raise ValueError("Invalid query embedding.")
            ids, mat = VEC.get(c, qv.size)
            sims = mat @ qv
            order = np.argsort(-sims)[:150]
            if since:
                ts = historydb.by_ids(c, "timestamps", ids[order])
                order = [i for i in order if int(ids[i]) in ts and ts[int(ids[i])]["ts"] >= since]
            if (not isinstance(cfg, dict) or cfg.get("embed_model") == model) and historydb.model_current(c, model):
                vec_ids = [int(ids[i]) for i in order[:100] if np.isfinite(sims[i]) and sims[i] > 0.45]
    except historydb.Locked:
        raise
    except Exception as e:
        log.warning("semantic search unavailable: %s", e)
    scores: dict[int, float] = {}
    for rank, i in enumerate(fts_ids):
        scores[i] = scores.get(i, 0) + 1 / (60 + rank)
    for rank, i in enumerate(vec_ids):
        scores[i] = scores.get(i, 0) + 1 / (60 + rank)
    top = sorted(scores, key=lambda i: -scores[i])[:limit]
    if not top:
        return []
    rows = historydb.by_ids(c, "search_meta", top)
    out = []
    for i in top:
        r = rows.get(i)
        if r:
            out.append({"id": i, "ts": r["ts"], "app": r["app"], "title": r["title"],
                        "snippet": snippets.get(i) or (r["t"] or "")[:220], "score": round(scores[i], 5),
                        "match": "both" if i in snippets and i in vec_ids else ("keyword" if i in snippets else "meaning")})
    return out


_llm_proc = None
_llm_start_lock = threading.Lock()
_llm_power = [None]   # the NPU clock mode the running model server was started with
_llm_last = [0.0]     # when the model was last asked something (so a power-mode restart never cuts an answer off)


def npu_power_mode() -> str:
    try:
        import powermodes
        return powermodes.npu_mode()
    except Exception:
        return "burst"


_llm_engine = [None]  # which engine the running model server is: "geniex" (NPU) or "llamacpp" (CPU/GPU)


def restart_llm_for_power(cfg) -> bool:
    """The engine (plugged in: CPU, battery: NPU) or the NPU clock mode should change: restart the model server once
    it's idle (it comes back on the next question)."""
    import llmbackend
    if _llm_engine[0] is None:
        return False
    try:
        shieldlocal.chat_config(cfg)
        shieldlocal.launch_inputs(cfg)
    except PermissionError:
        return False
    engine = llmbackend.choose(cfg)
    want = npu_power_mode()
    engine_changed = _llm_engine[0] is not None and _llm_engine[0] != engine
    mode_changed = (engine == "geniex" and _llm_engine[0] == "geniex" and _llm_power[0] is not None
                    and _llm_power[0].rstrip("?") != want)
    if not (engine_changed or mode_changed) or time.time() - _llm_last[0] < 45:
        return False
    port = urllib.parse.urlparse(cfg["llm_url"]).port or 80
    if _llm_proc and _llm_proc.poll() is None:
        _llm_proc.kill()
    else:  # started before this server: find it by its port
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'geniex.exe','llama-server.exe' -and "
                        f"$_.CommandLine -match '127\\.0\\.0\\.1[: ]+(--port )?{port}\\b' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}"],
                       capture_output=True, timeout=20, creationflags=0x08000000)
    log.info("model engine %s/%s -> %s/%s: restarts on the next question", _llm_engine[0], _llm_power[0], engine, want)
    _llm_power[0] = _llm_engine[0] = None
    time.sleep(2)
    return True


def ensure_llm(cfg) -> str | None:
    # Warm-up, private clients and the overlay can all arrive during a cold start.
    # Publish one owned process so private requests can verify the listener.
    with _llm_start_lock:
        try:
            return _ensure_llm_locked(cfg)
        except PermissionError as exc:
            return str(exc)


def _ensure_llm_locked(cfg) -> str | None:
    global _llm_proc
    _llm_last[0] = time.time()
    port = shieldlocal.chat_config(cfg)
    if _port_open(port):
        # A surviving engine has no launch record here. Authenticate each request socket.
        return None
    shieldlocal.launch_inputs(cfg)
    mode = npu_power_mode()
    _llm_power[0] = mode
    import llmbackend
    _llm_engine[0] = llmbackend.choose(cfg)
    if not cfg.get("llm_autostart"):
        return f"The local LLM at {cfg['llm_url']} is not running."
    import llmbackend  # GenieX on the Snapdragon NPU here; llama.cpp (GPU/CPU) on other PCs
    try:
        cmd, env = llmbackend.command(cfg, port, mode)  # NPU clock mode follows Capy's power mode
    except FileNotFoundError as e:
        return str(e)
    shieldlocal.engine(cmd[0], port)
    for flag in ("-m", "--mmproj"):
        if flag in cmd:
            shieldlocal.model_file(cmd[cmd.index(flag) + 1])
    if not Path(cmd[0]).exists():
        return f"The local LLM at {cfg['llm_url']} is not running ({Path(cmd[0]).name} is not installed)."
    files = llmbackend.launch_files(cmd)
    _llm_proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
    _llm_proc.launch_files = files
    wait = 30 if llmbackend.choose(cfg) == "geniex" else 120  # llama.cpp loads the whole GGUF first
    for _ in range(wait):
        time.sleep(1)
        if _port_open(port):
            return None
        if _llm_proc.poll() is not None and llmbackend.choose(cfg) == "llamacpp" and cfg.get("llama_gpu_dirs") != []:
            log.info("GPU build of llama.cpp exited while starting: falling back to the CPU build")
            return _ensure_llm_locked(dict(cfg, llama_gpu_dirs=[]))
    return f"Started the model server but it did not come up in {wait} s."


def ask(c, cfg, embedder: Embedder, question: str) -> dict:
    hits = search(c, embedder, question, limit=6)
    if not hits:
        return {"answer": "I couldn't find anything on your screen history related to that.", "sources": []}
    rows = historydb.by_ids(c, "evidence", (h["id"] for h in hits))
    ctx = []
    for h in hits:
        r = rows.get(h["id"])
        if not r:
            continue
        when = datetime.fromtimestamp(r["ts"]).strftime("%a %b %d %Y, %I:%M %p")
        ctx.append(f"[#{r['id']}] {when} - {r['app']} - \"{r['title']}\"\n{(r['text'] or '')[:1100]}")
    historydb.check()
    err = ensure_llm(cfg)
    historydb.check()
    if err:
        return {"answer": err, "sources": hits, "error": True}
    now = datetime.now().strftime("%A %B %d %Y, %I:%M %p")
    messages = [
        {"role": "system", "content": (
            "You answer questions about what the user saw on their own computer screen. You are given OCR text "
            "from screenshots, each labelled [#id] with time, app and window title. Answer only from these "
            "screenshots. Cite the screenshots you used like [#123]. If they don't contain the answer, say so. "
            f"Current time: {now}.")},
        {"role": "user", "content": "Screenshots:\n\n" + "\n\n---\n\n".join(ctx) + f"\n\nQuestion: {question}"},
    ]
    body = json.dumps({"model": cfg["llm_model"], "messages": messages, "max_tokens": 600, "temperature": 0.2}).encode()
    req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
    t = time.time()
    historydb.check()
    with shieldlocal.open_model(req, timeout=300) as r:
        out = json.loads(r.read())
    historydb.check()
    return {"answer": out["choices"][0]["message"]["content"], "sources": hits, "seconds": round(time.time() - t, 1)}


# --------------------------------------------------------------------------- file search (index built by fileindex.py)


class FileVectors:
    """Cached matrices of file-chunk embeddings, kept current as the index grows.

    Memory: this is the largest thing the service holds (768 floats per chunk), so it is loaded in batches rather
    than as one list of every blob plus a joined copy, new chunks are appended instead of reloading everything on
    each search while the indexer runs, and release() lets the memory guard drop it (the next search reloads)."""

    WIDTH = 768
    BATCH = 4096

    def __init__(self):
        self.lock = threading.Lock()
        self.release()

    def release(self):
        with self.lock:
            self.sig = None
            self.text = self.image = (np.zeros(0, np.int64), np.zeros((0, self.WIDTH), np.float32))
            self.text_cids = np.zeros(0, np.int64)  # chunk id of each row in self.text (for Ask my files)

    def _rows(self, fc, space, after):
        cur = fc.execute("SELECT file_id, emb, id FROM chunks WHERE space=? AND emb IS NOT NULL AND id>? ORDER BY id",
                         (space, after))
        fids, mats, cids = [], [], []
        width = self.WIDTH * 4
        while True:
            batch = cur.fetchmany(self.BATCH)
            if not batch:
                break
            batch = [r for r in batch if r[1] is not None and len(r[1]) == width]
            if not batch:
                continue
            fids.append(np.fromiter((r[0] for r in batch), np.int64, len(batch)))
            cids.append(np.fromiter((r[2] for r in batch), np.int64, len(batch)))
            mats.append(np.frombuffer(b"".join(r[1] for r in batch), np.float32).reshape(-1, self.WIDTH).copy())
        if not mats:
            return np.zeros(0, np.int64), np.zeros((0, self.WIDTH), np.float32), np.zeros(0, np.int64)
        return np.concatenate(fids), np.concatenate(mats), np.concatenate(cids)

    def get(self, fc):
        count, top = fc.execute("SELECT count(*), max(id) FROM chunks").fetchone()
        sig = (count, top)
        with self.lock:
            if sig == self.sig:
                return self.text, self.image
            after = 0
            if self.sig is not None and self.sig[1] is not None and top is not None and top >= self.sig[1]:
                added = fc.execute("SELECT count(*) FROM chunks WHERE id>?", (self.sig[1],)).fetchone()[0]
                if count - self.sig[0] == added:  # only new chunks since the last load: append them
                    after = self.sig[1]
            for space in ("text", "image"):
                ids, mat, cids = self._rows(fc, space, after)
                if after:
                    old_ids, old_mat = getattr(self, space)
                    ids, mat = np.concatenate([old_ids, ids]), np.concatenate([old_mat, mat])
                    if space == "text":
                        cids = np.concatenate([self.text_cids, cids])
                setattr(self, space, (ids, mat))
                if space == "text":
                    self.text_cids = cids
            self.sig = sig
            return self.text, self.image


FILEVEC = FileVectors()


def files_db():
    return capydb.connect(DATA / "files.db", rows=True, timeout=30, check_same_thread=False)


def _highlight(text: str, q: str) -> str:
    terms = [t for t in re.findall(r"\w{3,}", q.lower())]
    low = text.lower()
    pos = min([low.find(t) for t in terms if low.find(t) >= 0] or [0])
    snip = text[max(0, pos - 60): pos + 220].replace("\n", " ")
    for t in sorted(set(terms), key=len, reverse=True):
        snip = re.sub(rf"(?i)\b({re.escape(t)}\w*)", r"[[\1]]", snip)
    return ("… " if pos > 60 else "") + snip


STOPWORDS = set("""a an the of or and for to in on at with from by my me i is are was were be been it its this that
these those some any all find show search look looking file files document documents about like""".split())


def files_search(embedder: Embedder, q: str, limit=40) -> dict:
    if not (DATA / "files.db").exists():
        return {"files": [], "images": []}
    fc = files_db()
    try:
        terms = [t for t in re.findall(r"\w+", q.lower()) if len(t) >= 2 and t not in STOPWORDS]
        fts_rank: dict[int, int] = {}
        best_chunk: dict[int, int] = {}
        loose: set[int] = set()  # matched only some of the words
        for mode, cap in (("AND", 200), ("OR", 30)):
            if not terms or (mode == "OR" and (len(terms) < 2 or len(fts_rank) >= 5)):
                break
            # all words: allow prefixes (invoice -> invoices); some words: exact only (photo must not hit Photoshop)
            fq = " AND ".join(f'"{t}"*' for t in terms) if mode == "AND" else " OR ".join(f'"{t}"' for t in terms)
            rows = fc.execute("SELECT ch.id, ch.file_id FROM chunks_fts JOIN chunks ch ON ch.id = chunks_fts.rowid "
                              "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 3.0) LIMIT ?", (fq, cap)).fetchall()
            for r in rows:
                if r["file_id"] not in fts_rank:
                    fts_rank[r["file_id"]] = len(fts_rank)
                    best_chunk[r["file_id"]] = r["id"]
                    if mode == "OR":
                        loose.add(r["file_id"])
        (tids, tmat), (iids, imat) = FILEVEC.get(fc)
        vec_rank: dict[int, int] = {}
        img_rank: dict[int, int] = {}
        img_score: dict[int, float] = {}
        try:
            qv = embedder.embed([f"search_query: {q}"])[0]
            if len(tids):
                sims = tmat @ qv
                per_file: dict[int, float] = {}
                for fid, s in zip(tids.tolist(), sims.tolist()):
                    if s > per_file.get(fid, -1):
                        per_file[fid] = s
                if per_file:
                    # keep only matches close to the best one; unrelated text still scores ~0.55-0.62 with nomic
                    floor = max(0.62, max(per_file.values()) - 0.07)
                    ranked = sorted((f for f in per_file if per_file[f] >= floor), key=lambda f: -per_file[f])[:60]
                    vec_rank = {f: i for i, f in enumerate(ranked)}
            import imagesearch
            qi = imagesearch.query_vector(q) if len(iids) else None  # the photo model's own words (one shared space)
            if qi is not None:
                isims = imat @ qi
                order = np.argsort(-isims)
                # keep the clear leaders of this query among all photos
                cutoff = float(np.median(isims) + 1.5 * isims.std())
                for i in order[:16]:
                    if isims[i] >= cutoff:
                        img_rank[int(iids[i])] = len(img_rank)
                        img_score[int(iids[i])] = float(isims[i])
        except Exception as e:
            log.warning("file semantic search unavailable: %s", e)
        # a partial keyword hit only counts when the meaning also matches
        fts_rank = {f: r for f, r in fts_rank.items() if f not in loose or f in vec_rank or f in img_rank}
        cand = set(fts_rank) | set(vec_rank) | set(img_rank)
        meta = {r["id"]: r for r in fc.execute(
            f"SELECT id, path, name, kind, size, mtime FROM files WHERE id IN ({','.join(map(str, cand)) or '0'})")}
        scores: dict[int, float] = {}
        for f in cand:
            s = 1 / (60 + fts_rank[f]) if f in fts_rank else 0
            s += 1 / (60 + vec_rank[f]) if f in vec_rank else 0
            if f in img_rank:  # how an image looks counts more than stray words found inside it
                s += 1.5 / (60 + img_rank[f])
            scores[f] = s
        top = sorted((f for f in cand if f in meta), key=lambda f: -scores[f])

        def snippet(fid):
            cid = best_chunk.get(fid)
            row = (fc.execute("SELECT text FROM chunks WHERE id=?", (cid,)).fetchone() if cid else
                   fc.execute("SELECT text FROM chunks WHERE file_id=? AND space='text' ORDER BY idx DESC LIMIT 1", (fid,)).fetchone())
            return _highlight(row["text"], q) if row and row["text"] else ""

        def item(fid, how):
            m = meta[fid]
            return {"id": fid, "name": m["name"], "path": m["path"], "folder": str(Path(m["path"]).parent),
                    "kind": m["kind"], "size": m["size"], "mtime": m["mtime"], "match": how}

        docs, images = [], []
        for f in top:
            if meta[f]["kind"] == "image":
                if len(images) < 16:
                    how = "looks like" if f in img_rank else "text in image"
                    images.append({**item(f, how), "score": round(img_score.get(f, 0), 3)})
            elif len(docs) < limit:
                how = "both" if f in fts_rank and f in vec_rank else ("keyword" if f in fts_rank else "meaning")
                docs.append({**item(f, how), "snippet": snippet(f)})
        return {"files": docs, "images": images}
    finally:
        fc.close()


# --------------------------------------------------------------------------- Ask my files (answers from your documents)

# --------------------------------------------------------------------------- device lock (Windows Hello / Touch ID)

class HelloLock:
    """A local device check (Windows Hello, Touch ID) protects local data until the OS session ends or an optional
    timer expires. The OS part lives in the platform layer (capyplatform.Unlocker)."""

    def __init__(self):
        self.until = 0.0
        # "Available" or why not; None = not checked yet.
        self.available: str | None = None
        self._verify = threading.Lock()
        self._cancelled = threading.Event()

    @staticmethod
    def _unlocker():
        return capyplatform.current().unlock

    def check(self):
        name = "Device unlock"
        try:
            unlocker = self._unlocker()
            name = unlocker.name
            self.available = unlocker.check()
        except Exception as e:
            self.available = f"error: {e}"
        log.info("%s: %s", name, self.available)

    def required(self, cfg) -> bool:
        # Keep configured protections closed while availability is being checked.
        return bool(cfg.get("lock_with_hello", True)) and self.available not in capyplatform.UNPROTECTABLE

    def locked(self, cfg) -> bool:
        if not self.required(cfg):
            return False
        if self._cancelled.is_set() or (int(cfg.get("lock_minutes", 0)) > 0 and time.monotonic() >= self.until):
            return True
        return not self._unlocker().session_active()

    def grant_id(self, cfg):
        if self.locked(cfg):
            return None
        if not self.required(cfg):
            return b"protection-disabled"
        return self._unlocker().session_grant()

    def unlock(self, cfg) -> dict:
        if not self.required(cfg):
            return {"unlocked": True}
        if not self._verify.acquire(blocking=False):
            return {"unlocked": False, "result": "already asking"}
        try:
            self._cancelled.clear()
            unlocker = self._unlocker()
            if not self.locked(cfg):
                return {"unlocked": True, "result": "Verified"}
            minutes = int(cfg.get("lock_minutes", 0))
            if minutes > 0 and time.monotonic() >= self.until:
                unlocker.session_revoke()
            result = unlocker.session_unlock()
            if self._cancelled.is_set():
                unlocker.session_revoke()
                return {"unlocked": False, "result": "Locked"}
            if result == "Verified" and minutes > 0:
                self.until = time.monotonic() + minutes * 60
            unlocked = result == "Verified" and not self.locked(cfg)
            return {"unlocked": unlocked, "result": result if unlocked or result != "Verified" else "Locked"}
        except Exception:
            log.exception("Device unlock verification failed")
            return {"unlocked": False, "result": "Verification unavailable"}
        finally:
            self._verify.release()

    def confirm(self) -> bool:
        # Disabling protection requires a fresh device check even during a valid session.
        unlocker = self._unlocker()
        try:
            return unlocker.verify(f"Confirm with {unlocker.name} to turn off Capy Space protection") == "Verified"
        except Exception:
            log.exception("%s confirmation failed", unlocker.name)
            return False

    def lock(self):
        self._cancelled.set()
        self.until = 0.0
        self._unlocker().session_revoke()

    def status(self, cfg):
        minutes = int(cfg.get("lock_minutes", 0))
        locked = self.locked(cfg)
        remaining = max(0, round((self.until - time.monotonic()) / 60)) if minutes and not locked else None
        method = self._unlocker().name
        session = "macos_session" if method == "Touch ID" else "windows_session"
        return {"required": self.required(cfg), "locked": locked, "hello": self.available,
                "method": method, "duration": "timed" if minutes else session, "minutes_left": remaining}


def quiet(cfg) -> str | None:
    """Why Capy Space should not pop anything up right now (None = fine): Do not disturb, presenting, full screen."""
    if cfg.get("dnd"):
        return "do not disturb"
    try:
        st = ctypes.c_int(0)
        ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st))
        # 2 ("busy") also fires for borderless maximized windows such as video calls, so it doesn't count
        return {3: "full-screen game", 4: "presenting", 6: "quiet hours"}.get(st.value)
    except Exception:
        return None


LOCK = HelloLock()
# also behind the lock: anything that erases or rewrites your data, and the live meeting transcript
LOCKED_EXTRA = re.compile(r"^/api/(history/delete_all|delete|clips/clear|clips/\d+/delete|meetings/[0-9a-f]{12}/(delete|rename|renotes|segment|action)|"
                          r"memory/(add|delete)|sim/(approve|reject|revert|feedback|feedback/remove|run)|meetings/live)$")
# preferences that weaken privacy: changing them needs Capy Space unlocked (and turning the lock off needs Hello again)
SENSITIVE_PREFS = ("lock_with_hello", "lock_minutes", "exclude_processes", "exclude_title_keywords", "exclude_sites", "app_history_rules",
                   "exclude_private", "redact_secrets", "retention_days", "web_brave_key", "screen_aware", "clipboard_history", "clipboard_media", "clipboard_images", "hub_style", "fileindex", "files_roots")
MASK = "••••••••"
LOCKED_PATHS = re.compile(r"^/(api/(timeline|history/apps|search|frame/\d+(?:/question)?|ask|files|files/passages|files/answer|files/thumb/\d+|files/raw/\d+|"
                          r"backup/create|backup/restore|files/similar|clips|clips/(manager|clear)|clips/\d+/(action|delete|copy|copy-result|pin|image)|life/sources|life/answer|rewind|agent/start|sim/status|memory|memory/clear|"
                          r"meetings(/[0-9a-f]{12}(\.md|/ask)?)?)|img/\d+(_t)?)$")


# --------------------------------------------------------------------------- backup & restore helpers

def backup_ctx(cfg, grant_id=None) -> dict:
    def done():
        invalidate_frame_usage()
        VEC.invalidate()           # restored snapshots become searchable straight away
        cfg.update(load_config())  # restored settings (if chosen) apply live
    return {"DATA": DATA, "FRAMES": FRAMES, "DB_PATH": DB_PATH, "CONFIG_PATH": CONFIG_PATH, "encrypt": encrypt,
            "decrypt": decrypt, "meetings_dir": DATA / "meetings", "on_done": done, "grant_id": grant_id,
            "check_path": shieldpolicy.require_local_path}


def pick_path(mode: str) -> str | None:
    """Show the platform's native file or folder picker."""
    if sys.platform == "darwin":
        dialogs = {
            "folder": 'chooseFolder({withPrompt: "Where should Capy Space save backups?"})',
            "send-file": 'chooseFile({withPrompt: "Choose a file for Capy Send"})',
            "file": 'chooseFile({withPrompt: "Choose a Capy Space backup", ofType: ["mrbak"]})',
        }
        script = "const app = Application.currentApplication(); app.includeStandardAdditions = true; "
        script += f"app.{dialogs[mode]}.toString();"
        try:
            result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
                                    capture_output=True, text=True, encoding="utf-8", timeout=600)
        except subprocess.TimeoutExpired:
            return None
        if result.returncode == 0:
            return result.stdout.removesuffix("\n") or None
        if "(-128)" in result.stderr:
            return None
        raise ValueError("macOS could not open the Capy Space file picker.")

    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if mode == "folder":
        dlg = ("$d = New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description = 'Where should Capy Space save backups?'; "
               "$d.UseDescriptionForTitle = $true")
        val = "$d.SelectedPath"
    elif mode == "send-file":
        dlg = ("$d = New-Object System.Windows.Forms.OpenFileDialog; $d.Title = 'Choose a file for Capy Send'; "
               "$d.Filter = 'All files (*.*)|*.*'; $d.CheckFileExists = $true")
        val = "$d.FileName"
    else:
        dlg = ("$d = New-Object System.Windows.Forms.OpenFileDialog; $d.Title = 'Choose a Capy Space backup'; "
               "$d.Filter = 'Capy Space backup (*.mrbak)|*.mrbak'; $d.InitialDirectory = [Environment]::GetFolderPath('MyDocuments') + '\\MyRecall Backups'")
        val = "$d.FileName"
    script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); Add-Type -AssemblyName System.Windows.Forms; $o = New-Object System.Windows.Forms.Form; $o.TopMost = $true; "
              f"{dlg}; if ($d.ShowDialog($o) -eq 'OK') {{ {val} }}")
    r = subprocess.run([str(ps), "-NoProfile", "-STA", "-Command", script], capture_output=True, text=True, encoding="utf-8", timeout=600,
                       creationflags=0x08000000)
    out = r.stdout.strip()
    return out or None


# --------------------------------------------------------------------------- self-check

import selfcheck  # noqa: E402

SELFCHECK = selfcheck.SelfCheck(DATA)


def selfcheck_ctx() -> dict:
    return {"ensure_llm": ensure_llm, "ocr": ocr, "ROOT": ROOT, "DATA": DATA, "DB_PATH": DB_PATH, "FRAMES": FRAMES,
            "decrypt": decrypt, "hotkey_report": hotkey_report, "helper_alive": helper_alive,
            "hello": lambda: LOCK.available, "idle_seconds": idle_seconds}


def selfcheck_summary() -> dict:
    last, models = SELFCHECK.last or {}, SELFCHECK.models or {}
    return {"time": last.get("time"), "summary": last.get("summary"), "running": SELFCHECK.running,
            "updates": sum(1 for s in models.get("suggestions", []) if s.get("kind") in ("update", "new"))}


# --------------------------------------------------------------------------- quick answers (mini bar, right-click)

_Q = r"(\?\s*$|^(what|what's|whats|when|where|which|who|how|does|do|did|is|are|can|should|according|summari[sz]e|explain|list)\b)"
_DOCS = (r"\b(files?|documents?|docs?|pdfs?|notes|lease|contract|polic(y|ies)|manual|invoices?|receipts?|statements?|resume|cv|"
         r"warrant(y|ies)|agreement|reports?|letters?|bills?|insurance|tax(es)?|pay ?stubs?|handbook|spreadsheets?|slides|"
         r"itinerar(y|ies)|bookings?|reservations?|quotes?|estimates?|paperwork|release notes)\b")


def quick_private_route(q):
    if re.search(_Q, q, re.I) and re.search(_DOCS, q, re.I):
        return "files"
    if re.search(r"\b(my (?:screen|history|clipboard|meetings?|inbox|emails?|messages?)|what did i|when did i|i saw)\b", q, re.I):
        return "recall"
    import websearch
    if websearch.historical_weather_route(q) == "recall":
        return "recall"
    return None


def quick_route(q: str, previous=None, allow_web=True) -> str:
    """Same idea as the hub's Auto mode (hub.js route()), for the mini bar."""
    s = q.lower().strip()
    if re.search(r"\b(meeting|meetings|call|standup|sync)\b", s) and re.search(r"\b(what|who|when|decide\w*|agree\w*|action items?|summar\w*|said|recap)\b", s):
        return "meeting"
    if re.search(_Q, s) and re.search(_DOCS, s):
        return "files"
    # Settings answers name a Windows Settings page; elsewhere the question goes on to the other routes.
    if IS_WINDOWS and re.search(r"\b(turn (on|off)|brightness|volume|mute|dark mode|light mode|bluetooth|wi-?fi|night light|too (bright|dim|loud|quiet)|"
                 r"power (mode|saving|saver)|battery saver|performance mode|max(imum)? performance|save (power|battery)|"
                 r"make the battery last)\b", s):
        return "settings"
    if re.match(r"(draw|paint|imagine|illustrate)\b", s) or re.search(r"\b(create|make|generate)\b.*\b(image|picture|drawing|painting|logo|wallpaper)\b", s):
        return "create"
    import websearch
    weather = websearch.historical_weather_route(q)
    if weather:
        return "web" if weather == "weather" else "recall"
    import scoreanswers
    if not quick_private_route(q) and scoreanswers.matches(q, previous):
        return "web"
    if (websearch._REFERRED_RECORD.match(q) or (previous and websearch.public_followup(q)) or
            (websearch.SPORTY.search(s) and not websearch.PERSONAL_RE.search(s) and re.search(r"\b(game|score|record|win|won)\b", s))):
        return "web"
    if re.search(r"\b(what was|what did i|when did i|did i see|i saw|earlier today|yesterday|last week|on my screen|remind me what)\b", s):
        return "recall"
    try:
        import websearch
        if allow_web and websearch.classify(q):  # scores, weather, news, markets, anything live: answered from the web
            return "web"
    except Exception:
        log.exception("web route")
    return "chat"


def file_context(path: str, limit: int = 14000) -> tuple[str, str | None]:
    """(text, image data URL) for a file the user right-clicked: documents as text (scans OCR'd), images for vision."""
    import base64
    import fileindex
    p = Path(path)
    if not p.is_file():
        raise ValueError("file not found")
    if p.suffix.lower() in fileindex.IMG_EXT:
        with Image.open(p) as im:
            from PIL import ImageOps
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1280, 1280))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=88)
        return "", "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    text = PAGE_MARK.sub(lambda m: f"(page {m.group(1)})", fileindex.extract_text(p) or "")
    if len(text) > limit:  # long file: beginning and end, which usually carry the gist and the conclusions
        text = text[: int(limit * 0.75)] + "\n\n[… middle of the document skipped …]\n\n" + text[-int(limit * 0.25):]
    return text, None


def files_similar(embedder: Embedder, path: str, k: int = 12) -> dict:
    """Files most like this one: by look for pictures (image vectors), by meaning for documents (text vectors)."""
    p = Path(path)
    out = {"name": p.name, "path": path, "files": [], "images": []}
    if not (DATA / "files.db").exists():
        return out
    fc = files_db()
    try:
        row = fc.execute("SELECT id, kind FROM files WHERE path=? COLLATE NOCASE", (str(p),)).fetchone()
        (tids, tmat), (iids, imat) = FILEVEC.get(fc)
        me = row["id"] if row else -1
        image = (row["kind"] == "image") if row else p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
        if image and row and len(iids):
            sel = imat[iids == me]
            ids, mat = iids, imat
        else:
            sel = tmat[tids == me] if row and len(tids) else np.zeros((0, 768), np.float32)
            if row:  # skip the name-only stub vector: it would just find files with similar names
                rows = fc.execute("SELECT emb FROM chunks WHERE file_id=? AND space='text' AND idx>0 AND emb IS NOT NULL", (me,)).fetchall()
                if rows:
                    sel = np.frombuffer(b"".join(r[0] for r in rows), np.float32).reshape(-1, 768)
            if not len(sel):  # not indexed (yet): read it now
                import fileindex
                text = (fileindex.extract_text(p) or p.stem)[:3000]
                sel = embedder.embed([f"search_document: {p.stem}: {text}"])
            ids, mat = tids, tmat
        if not len(sel) or not len(ids):
            return out
        q = sel.mean(axis=0)
        q /= (np.linalg.norm(q) or 1)
        sims = mat @ q
        best: dict[int, float] = {}
        for fid, s in zip(ids.tolist(), sims.tolist()):
            if fid != me and s > best.get(fid, -1):
                best[fid] = s
        top = sorted(best, key=lambda f: -best[f])[: k * 2]
        meta = {r["id"]: r for r in fc.execute(
            f"SELECT id, path, name, kind, size, mtime FROM files WHERE id IN ({','.join(map(str, top)) or '0'})")}
        for f in top:
            m = meta.get(f)
            if not m or m["path"].lower() == str(p).lower():
                continue
            item = {"id": f, "name": m["name"], "path": m["path"], "folder": str(Path(m["path"]).parent), "kind": m["kind"],
                    "score": round(best[f], 3)}
            (out["images"] if m["kind"] == "image" else out["files"]).append(item)
        out["files"], out["images"] = out["files"][:k], out["images"][:k]
        return out
    finally:
        fc.close()


# --------------------------------------------------------------------------- AI clipboard

CLIP_ACTIONS = {
    "summarize": "Summarize this in a few short bullet points.",
    "rewrite": "Rewrite this to be clearer and more concise, keeping the meaning and tone. Output only the rewritten text.",
    "fix": "Fix spelling, grammar and punctuation. Output only the corrected text.",
    "translate": "Translate this into {lang}. Output only the translation.",
    "table": "Turn this into a clean Markdown table. Output only the table.",
    "explain": "Explain this simply. If it's code or an error message, say what it does or what went wrong and how to fix it.",
    "reply": "Draft a short, friendly reply to this message. Output only the reply.",
}


def clip_images_enabled(cfg):
    return cfg.get("clipboard_images", cfg.get("clipboard_media", False)) is True


# Clipboard diagnostics use only fixed descriptions, never text, paths, app names or window titles.
CLIP_SKIP_FEEDBACK = {
    "ignored copy": "The last copy was skipped by your capture or privacy rules.",
    "sensitive content": "The last copy matched a sensitive-text rule.",
    "app asked not to be recorded": "The source app asked Capy to skip the last copy.",
    "unreadable history permission": "Capy could not verify permission to save the last copy.",
    "busy": "Windows was busy. Copy the item again.",
    "clipboard changed": "The clipboard changed before Capy could save the last copy.",
    "foreground or clipboard changed": "The active window or clipboard changed during the last copy.",
    "foreground unavailable": "Capy could not identify the source window.",
    "clipboard sequence unavailable": "Capy could not verify the last Windows copy.",
    "text too long or incomplete": "The last text copy was incomplete or exceeded the 20,000-character limit.",
    "empty or invalid text": "The last copy contained empty or unreadable text.",
    "unreadable": "Windows could not provide the copied item. Try copying it again.",
    "clipboard format unavailable": "Windows could not provide the requested clipboard format.",
    "invalid or unsupported clipboard format": "The last copy used an unsupported format or exceeded the size limit.",
    "no supported format": "The last copy did not contain a supported, enabled format.",
    "not text": "The last copy did not contain text. Check which formats are enabled.",
    "media capture disabled": "Capture for this type of item was turned off.",
    "capture disabled": "Capture was turned off during the last copy.",
    "listener unavailable": "The Windows clipboard listener is reconnecting.",
    "clipboard unavailable": "Capy could not save the last copy. Try copying it again.",
}


def clip_capture_status(cfg, state):
    watcher = getattr(state, "clipboard_watcher", None)
    listening = getattr(watcher, "listening", False) is True
    history = cfg.get("clipboard_history", True) is True
    paused = IS_WINDOWS and bool(state.get("paused"))
    skipped = getattr(watcher, "skipped", "")
    if not history:
        reason = "Clipboard history is off."
    elif paused:
        reason = "Capture is paused."
    elif not listening:
        reason = "The Windows clipboard listener is unavailable."
    else:
        reason = CLIP_SKIP_FEEDBACK.get(skipped, "")
    return {"history": history, "images": clip_images_enabled(cfg), "media": cfg.get("clipboard_media") is True,
            "paused": paused, "listening": listening, "reason": reason}


def clip_capture_source(cfg, state, kind):
    if not cfg.get("clipboard_history", True) or (IS_WINDOWS and state.get("paused")):
        return None
    if kind == "image" and not clip_images_enabled(cfg):
        return None
    if kind in ("rich", "files") and not cfg.get("clipboard_media", False):
        return None
    fg = foreground_window()
    if not fg or not fg.get("app") or fg.get("title") in HUB_TITLES or excluded(cfg, fg):
        return None
    return fg


def make_clip_handler(cfg, state, source=None):
    source = source or (lambda kind: clip_capture_source(cfg, state, kind))

    def store(text, kind="text", payload=None):
        fg = source(kind)
        if not fg or not isinstance(text, str) or len(text) > clipstore.MAX_TEXT:
            return
        import redact
        if redact.PRIVATE_KEY.search(text) or any(redact.find(line) for line in text.splitlines()):
            return
        with closing(db()) as c:
            clipstore.record(c, kind, text, payload, time.time(), fg["app"], fg.get("title"), encrypt)
        EMBED_WAKE.set()
    return store


def _clipboard_module():
    if sys.platform == "darwin":
        import clipboard_mac
        return clipboard_mac
    import clipboard
    return clipboard


def make_clip_watcher(cfg, state, *, ignore_next=None):
    clipboard = _clipboard_module()
    consume_skip = ignore_next or getattr(state, "ignore_clipboard_notification", None)
    origin = None

    def identity(fg):
        return tuple(fg.get(k) for k in ("hwnd", "app", "exe", "title", "url")) if fg else None

    def begin_copy():
        nonlocal origin
        origin = None
        if consume_skip and consume_skip():
            return True
        origin = identity(clip_capture_source(cfg, state, "text"))
        return origin is None

    def current(kind):
        fg = clip_capture_source(cfg, state, kind)
        return fg if origin and identity(fg) == origin else None

    store = make_clip_handler(cfg, state, current)
    return clipboard.ClipWatcher(store, on_item=lambda kind, text, payload: store(text, kind, payload),
                                 allow_media=lambda: current("rich") is not None,
                                 allow_images=lambda: current("image") is not None, ignore_next=begin_copy)


def clips_search(c, embedder: Embedder, q: str, limit: int = 40) -> list[dict]:
    if not q:
        rows = c.execute("SELECT id, ts, app, title, text FROM clips WHERE kind='text' ORDER BY ts DESC,id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    score: dict[int, float] = {}
    fq = _fts_query(q, "OR")
    if fq:
        for rank, r in enumerate(c.execute("SELECT rowid FROM clips_fts WHERE clips_fts MATCH ? ORDER BY bm25(clips_fts) LIMIT 60", (fq,))):
            score[r[0]] = score.get(r[0], 0) + 1 / (20 + rank)
    rows = c.execute("SELECT id, emb FROM clips WHERE kind='text' AND emb IS NOT NULL").fetchall()
    if rows:
        try:
            ids = np.array([r["id"] for r in rows])
            mat = np.frombuffer(b"".join(r["emb"] for r in rows), np.float32).reshape(-1, 768)
            sims = mat @ embedder.embed([f"search_query: {q}"])[0]
            for rank, i in enumerate(np.argsort(-sims)[:60]):
                if sims[i] > 0.55:
                    score[int(ids[i])] = score.get(int(ids[i]), 0) + 1 / (20 + rank)
        except Exception as e:
            log.warning("clip semantic search: %s", e)
    top = sorted(score, key=lambda i: -score[i])[:limit]
    meta = {r["id"]: dict(r) for r in c.execute(
        f"SELECT id, ts, app, title, text FROM clips WHERE kind='text' AND id IN ({','.join(map(str, top)) or '0'})")}
    return [meta[i] for i in top if i in meta]


# --------------------------------------------------------------------------- Ask my life (everything at once)

def life_sources(c, embedder: Embedder, q: str) -> list[dict]:
    """The best few matches from screen history, files, meetings and clipboard, as numbered sources."""
    out = []
    hits = search(c, embedder, q, limit=4)
    evidence = historydb.by_ids(c, "evidence", (h["id"] for h in hits))
    for h in hits:
        r = evidence.get(h["id"])
        if r:
            out.append({"type": "screen", "id": r["id"], "ts": r["ts"], "label": f"{r['app']} · {r['title']}"[:90],
                        "text": (r["text"] or "")[:900]})
    for p in files_passages(embedder, q, k=3):
        out.append({"type": "file", "id": p["file_id"], "ts": p["mtime"], "page": p.get("page"),
                    "label": p["name"] + (f", page {p['page']}" if p.get("page") else ""), "text": p["text"][:900]})
    for m in [m for m in meetings.search(q, limit=2) if m.get("status") == "done" and m.get("score", 0) > 1]:
        mt = meetings.load(m["id"])
        out.append({"type": "meeting", "id": m["id"], "ts": mt["started"], "label": mt.get("title") or "Meeting",
                    "text": meetings.ask_context(mt, q, budget_words=350)[:2000]})
    for k in clips_search(c, embedder, q, limit=3):
        out.append({"type": "clip", "id": k["id"], "ts": k["ts"], "label": f"copied from {k['app']}", "text": (k["text"] or "")[:700]})
    return out


def life_prompt(q: str, src: list[dict]) -> str:
    kinds = {"screen": "on screen", "file": "file", "meeting": "meeting", "clip": "clipboard"}
    parts = [f"[{i}] ({kinds[s['type']]}, {datetime.fromtimestamp(s['ts']):%a %b %d %Y %H:%M}) {s['label']}\n{s['text']}"
             for i, s in enumerate(src, 1)]
    return ("You answer the user's question about their own life on this PC, using ONLY the numbered sources: things "
            "they saw on screen, their files, their meeting notes and what they copied. Cite every fact like [2]. Lead "
            "with the direct answer in one or two sentences; prefer the most recent source when they disagree, and say "
            "when. If the sources don't answer it, say so in one sentence. "
            f"Now: {datetime.now():%A %B %d, %Y %H:%M}.\n\n" + "\n\n".join(parts))


_LIFE = collections.OrderedDict()
_LIFE_LOCK = threading.Lock()


def cache_life_sources(q, grant, sources):
    # Only retain clip references. A racing deletion cannot put the removed text back in the cache.
    references = [dict(type="clip", id=s["id"]) if s["type"] == "clip" else s for s in sources]
    with _LIFE_LOCK:
        _LIFE[q] = grant, references
        _LIFE.move_to_end(q)
        if len(_LIFE) > 20:
            _LIFE.popitem(last=False)


def cached_life_sources(c, q, grant):
    with _LIFE_LOCK:
        cached = _LIFE.get(q)
    if not cached or cached[0] != grant or grant is None:
        return None
    result = []
    for source in cached[1]:
        if source["type"] == "clip":
            row = c.execute("SELECT id,ts,app,text FROM clips WHERE id=? AND kind='text'", (source["id"],)).fetchone()
            if not row:
                return []  # Preserve source numbering. Re-run the question to get new sources.
            source = {"type": "clip", "id": row["id"], "ts": row["ts"], "label": f"copied from {row['app']}",
                      "text": row["text"][:700]}
        result.append(source)
    return result


# --------------------------------------------------------------------------- deep think (Inkling 2 Mini on the CPU)

DEEP_DIR = ROOT / "models" / "inkling2-mini"
DEEP_PORT = 18192
_deep = {"proc": None, "last": 0.0, "lock": threading.Lock()}


DEEP_MIN_RAM = 48 * 2**30  # the 18 GB model plus a 32K context, beside chat, embeddings and speech


def total_ram() -> int:
    """Physical memory in bytes (0 when unknown)."""
    try:
        if sys.platform == "darwin":
            return int(subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                      timeout=5).stdout.strip() or 0)
        if IS_WINDOWS:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = _MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys)
            return 0
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def deep_ram_ok() -> bool:
    ram = total_ram()
    return ram == 0 or ram >= DEEP_MIN_RAM  # unknown: don't block (Windows PCs that shipped with it already work)


def deep_available() -> bool:
    p = DEEP_DIR / "Inkling-2-Mini-UD-Q4_K_XL.gguf"
    shieldlocal.model_file(p)
    shieldpolicy.require_local_path(DEEP_DIR / "downloading")
    return (deep_ram_ok() and p.exists() and p.stat().st_size > 17_000_000_000
            and not (DEEP_DIR / "downloading").exists())


def review_model_available() -> bool:
    try:
        return deep_available()
    except (OSError, ValueError):
        return False


def ensure_deep() -> str | None:
    """Start the deep-think llama-server on first use (about 18 GB of RAM); it is stopped after 15 idle minutes."""
    with _deep["lock"]:
        _deep["last"] = time.time()
        if _port_open(DEEP_PORT):
            return None
        if not deep_ram_ok():
            return f"Deep think needs {DEEP_MIN_RAM // 2**30} GB of memory; this computer has {total_ram() // 2**30} GB."
        if not deep_available():
            return "Deep think isn't installed yet."
        cmd = [str(bin_dir(ROOT) / f"llama-server{EXE}"), "-m", str(DEEP_DIR / "Inkling-2-Mini-UD-Q4_K_XL.gguf"),
               "--host", "127.0.0.1", "--port", str(DEEP_PORT), "-c", "32768", "-t", "10", "--jinja", "--no-webui",
               "--temp", "1.0", "--top-p", "1.0", "--top-k", "0", "--min-p", "0.0", "--alias", "inkling-2-mini"]
        shieldlocal.engine(cmd[0], DEEP_PORT)
        for name in ("mmproj-F16.gguf", "dspark-Inkling-2-Mini-Q8_0.gguf"):
            shieldlocal.model_file(DEEP_DIR / name)
        if (DEEP_DIR / "mmproj-F16.gguf").exists():
            cmd += ["--mmproj", str(DEEP_DIR / "mmproj-F16.gguf")]
        if (DEEP_DIR / "dspark-Inkling-2-Mini-Q8_0.gguf").exists() and _CFG.get("deep_draft", True):
            cmd += ["--model-draft", str(DEEP_DIR / "dspark-Inkling-2-Mini-Q8_0.gguf"), "--spec-type", "draft-dspark",
                    "--spec-draft-n-max", "2"]
        logf = open(DATA / "deepthink.log", "ab")
        import llmbackend
        files = llmbackend.launch_files(cmd)
        _deep["proc"] = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, creationflags=0x08000000 | 0x00004000)
        _deep["proc"].launch_files = files
        for _ in range(240):
            time.sleep(1)
            if _deep["proc"].poll() is not None:
                return f"Deep think couldn't start (see {DATA / 'deepthink.log'})."
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{DEEP_PORT}/health")
                with shieldlocal.open_model(req, timeout=2) as r:
                    if r.status == 200:
                        return None
            except Exception:
                pass
        return "Deep think is taking too long to load."


def deep_idle_loop(stop: threading.Event):
    while not stop.wait(60):
        p = _deep["proc"]
        if p and p.poll() is None and time.time() - _deep["last"] > 900:
            log.info("deep think idle: unloading Inkling 2 Mini to free memory")
            p.terminate()
            _deep["proc"] = None


def llm_idle_unload(cfg, now: float | None = None) -> bool:
    """On battery, stop the chat model server (llama.cpp) after llm_unload_on_battery_minutes without a question, to
    free its memory and GPU (several GB on a Mac). It starts again on the next question, which then waits a few
    seconds for the model to load. GenieX manages this itself (--keepalive). Only a server Capy started is stopped."""
    global _llm_proc
    plugged_in = power.mode(cfg) == "full"
    # Plugged in, the model still goes after llm_unload_idle_minutes (an hour by default): an idle chat model holds
    # 5-11 GB of unified memory that the rest of the Mac could use.
    minutes = cfg.get("llm_unload_idle_minutes", 0) if plugged_in else cfg.get("llm_unload_on_battery_minutes", 15)
    now = time.time() if now is None else now
    if not minutes or _llm_engine[0] != "llamacpp" or now - _llm_last[0] < minutes * 60:
        return False
    proc = _llm_proc
    if proc is None or proc.poll() is not None:
        return False
    if not _llm_start_lock.acquire(blocking=False):  # a question is starting the server right now
        return False
    try:
        if _llm_proc is not proc or time.time() - _llm_last[0] < minutes * 60:
            return False
        log.info("chat model idle for %d min%s: unloading it (it reloads on the next question)", minutes,
                 "" if plugged_in else " on battery")
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        _llm_proc = None
        _llm_power[0] = _llm_engine[0] = None
        return True
    finally:
        _llm_start_lock.release()


def llm_idle_loop(cfg, stop: threading.Event):
    while not stop.wait(60):
        try:
            llm_idle_unload(cfg)
        except Exception:
            log.exception("chat model idle unload")


DEEP_WORDS = re.compile(r"\b(think (hard|carefully|deeply|it through)|deep think|step by step|take your time|prove|derive|"
                        r"design (a|an|the)|architecture|debug this|why exactly)\b", re.I)


# --------------------------------------------------------------------------- "Hey Capy" wake word

class WakeWord:
    _event = re.compile(r"WAKE (0[.,][89]\d|1[.,]00) (hey (?:cappy|capy)(?: space)?|hi cappy|okay cappy|hey (?:my )?recall|okay recall|hi recall)")

    def __init__(self):
        self.proc = None
        self.last = ""

    def run(self, cfg, stop: threading.Event, on_wake):
        import shieldspeech

        import shieldpolicy

        grant = utility_context(cfg, None, stop)["grant_id"]

        def permission():
            if stop.is_set() or not cfg.get("wake_word", True) or power.mode(cfg) == "saver":
                return None
            revision = shieldpolicy.revision()
            if revision == "invalid":
                return None
            identity = grant()
            return (revision, identity) if identity is not None else None

        original = None
        try:
            while not stop.wait(3):
                current = permission()
                if self.proc is not None and (current != original or self.proc.poll() is not None):
                    self._close()
                if current is not None and self.proc is None:
                    original = current
                    allowed = lambda expected=current: permission() == expected
                    try:
                        proc = shieldspeech.start_wake_listener(permitted=allowed)
                    except (OSError, RuntimeError) as exc:
                        log.warning("wake listener unavailable: %s", type(exc).__name__)
                        continue
                    self.proc = proc
                    threading.Thread(target=self._read, args=(proc, allowed, on_wake),
                                     daemon=True, name="wake-read").start()
        finally:
            self._close()

    def _close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        except OSError:
            log.warning("wake listener stopped during cleanup")

    def _read(self, proc, permitted, on_wake):
        ready = False
        with proc.stdout as lines:
            for line in lines:
                if self.proc is not proc or not permitted():
                    return
                line = line.rstrip("\r\n")
                if line == "READY":
                    ready = True
                elif ready and self._event.fullmatch(line):
                    self.last = line
                    try:
                        on_wake()
                    except Exception:
                        log.exception("wake")


WAKE = WakeWord()


# --------------------------------------------------------------------------- "Do it for me" agent hooks

_agent_start_lock = threading.Lock()


def start_agent(task, cfg, embedder, careful=False, *, overrides=None):
    if not (IS_WINDOWS or sys.platform == "darwin"):  # Windows: UI Automation; Mac: Accessibility (agent_mac.py)
        raise ValueError("\"Do it for me\" is only available on Windows and macOS for now.")
    import agent

    class InteractiveRun(agent.AgentRun):
        @foreground.request()
        def _loop(self):
            return super()._loop()

    with _agent_start_lock:
        if agent.CURRENT and agent.CURRENT.state in ("thinking", "waiting", "acting"):
            if overrides is not None:
                return None
            agent.CURRENT.stop()
        context = agent_ctx(cfg, embedder, careful=careful)
        if overrides is not None:
            context.update(overrides)
        agent.CURRENT = InteractiveRun(task, context)
        return agent.CURRENT


def agent_ctx(cfg, embedder, careful: bool = False) -> dict:
    def think(system, messages):
        # Gemma on the NPU by default: a few seconds per step, even on battery. Careful mode: Inkling 2 Mini
        # (much smarter planning, but ~1 min per step on the CPU - slower still on battery).
        out = []
        if careful and deep_available():
            stream_deep(messages, out.append, system, 6000, effort="low")
        else:
            stream_chat(cfg, messages, out.append, system=system, limit=6000)
        return "".join(out)

    def search_files(q):
        if re.search(r"(?:^|\s)!?(?:name|ext|file|folder|path|size|dm|datemodified|date-modified):|\*|\?[^\s?]", q, re.I):
            import capyfind
            result = capyfind.dispatch("search", {"query": q, "limit": 12},
                                       utility_context(cfg, embedder))
            return [{"path": row["path"], "kind": row.get("kind", "file"), "preview": row["name"]}
                    for row in result["results"]]
        r = files_search(embedder, q, limit=12)
        fc = files_db()
        try:
            out = []
            for f in r["files"] + r["images"]:
                cap = fc.execute("SELECT text FROM chunks WHERE file_id=? AND idx IN (-2, 1) ORDER BY idx LIMIT 1", (f["id"],)).fetchone()
                out.append({"path": f["path"], "kind": f["kind"], "preview": (f.get("snippet") or (cap[0] if cap else "")).replace("[[", "").replace("]]", "")})
            return out
        finally:
            fc.close()

    def search_history(q):
        c = db()
        try:
            out = []
            hits = search(c, embedder, q, limit=8)
            evidence = historydb.by_ids(c, "evidence", (h["id"] for h in hits))
            for h in hits:
                r = evidence.get(h["id"])
                if r:
                    out.append({"when": datetime.fromtimestamp(r["ts"]).strftime("%b %d %H:%M"), "app": r["app"], "text": r["text"] or ""})
            return out
        finally:
            c.close()
    import websearch
    return {"think": think, "search_files": search_files, "search_history": search_history,
            "file_context": file_context, "locked": lambda: LOCK.locked(cfg),
            "web_enabled": cfg.get("web_auto", True),
            "web_search": lambda q: websearch.agent_search(q, cfg), "read_page": websearch.agent_read,
            "memory": lambda task: memory_block(cfg, task)}


_PASSAGES = {}
_passage_lock = threading.Lock()
QUESTION_WORDS = set("""what when where which who whom whose why how does do did can could should would will has have had
say says said tell according please there any much many long need needs my our your their is are was were""".split())
PAGE_MARK = re.compile(r"\[p\. (\d+)\]")


def _page_of(fc, file_id: int, idx: int, text: str) -> int | None:
    """PDF page a chunk starts on: its own first marker, else the last marker in the chunks before it."""
    m = PAGE_MARK.search(text)
    if m and m.start() < 40:
        return int(m.group(1))
    for (t,) in fc.execute("SELECT text FROM chunks WHERE file_id=? AND space='text' AND idx BETWEEN 1 AND ? "
                           "ORDER BY idx DESC LIMIT 40", (file_id, idx - 1)):
        found = PAGE_MARK.findall(t)
        if found:
            return int(found[-1])
    return max(1, int(m.group(1)) - 1) if m else None


def files_passages(embedder: Embedder, q: str, k: int = 8, per_file: int = 3) -> list[dict]:
    """Best-matching passages (not whole files) for a question: keyword (FTS5) + meaning (nomic), fused by rank."""
    if not (DATA / "files.db").exists():
        return []
    try:
        import sim
        k = int(sim.harness().get("budget", {}).get("files_k", k))  # SIM-tunable
    except Exception:
        pass
    fc = files_db()
    try:
        terms = [t for t in re.findall(r"\w+", q.lower()) if len(t) >= 2 and t not in STOPWORDS and t not in QUESTION_WORDS]
        fts: dict[int, int] = {}
        for fq in ((" AND ".join(f'"{t}"*' for t in terms)), (" OR ".join(f'"{t}"' for t in terms))):
            if not terms or len(fts) >= 12:
                break
            for (cid,) in fc.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 3.0) "
                                     "LIMIT 60", (fq,)):
                fts.setdefault(cid, len(fts))
        vec: dict[int, int] = {}
        sim: dict[int, float] = {}
        (tids, tmat), _ = FILEVEC.get(fc)
        cids = FILEVEC.text_cids
        if len(tids):
            qv = embedder.embed([f"search_query: {q}"])[0]
            sims = tmat @ qv
            sim = dict(zip(cids.tolist(), sims.tolist()))  # meaning score of every passage, keyword hits included
            for n, i in enumerate(np.argsort(-sims)[:80]):
                vec[int(cids[i])] = n
        cand = set(fts) | set(vec)
        if not cand:
            return []
        score = {c: (1 / (20 + fts[c]) if c in fts else 0) + (1 / (20 + vec[c]) if c in vec else 0) for c in cand}
        rows = {r["id"]: r for r in fc.execute(
            "SELECT ch.id, ch.file_id, ch.idx, ch.text, f.name, f.path, f.kind, f.mtime FROM chunks ch JOIN files f ON f.id = ch.file_id "
            f"WHERE ch.id IN ({','.join(map(str, cand))}) AND ch.space='text'")}
        # relevance floor: unrelated text still scores ~0.55-0.6 with nomic, so keep only passages near the best one;
        # a keyword hit gets more slack, but not when its meaning is far off (a stray "design" in a screenshot)
        best = max((sim.get(c, 0) for c in cand), default=0)
        floor_meaning, floor_keyword = max(0.6, best - 0.08), best - 0.15
        out, used = [], {}
        for c in sorted(cand, key=lambda c: -score[c]):
            r = rows.get(c)
            if not r or (r["idx"] == 0 and len(r["text"]) < 120):  # the name-only stub of a file says nothing
                continue
            s = sim.get(c, 0)
            if s < (floor_keyword if c in fts else floor_meaning):
                continue
            if used.get(r["file_id"], 0) >= per_file:
                continue
            used[r["file_id"]] = used.get(r["file_id"], 0) + 1
            page = _page_of(fc, r["file_id"], r["idx"], r["text"]) if r["kind"] == "pdf" else None
            text = PAGE_MARK.sub(lambda m: f"(page {m.group(1)})", r["text"]).strip()
            if r["idx"] == -2:
                text = text.replace("Image description:", "Picture shows:")
            out.append({"cid": c, "file_id": r["file_id"], "name": r["name"], "path": r["path"], "folder": str(Path(r["path"]).parent),
                        "kind": r["kind"], "mtime": r["mtime"], "page": page, "text": text,
                        "match": "both" if c in fts and c in vec else ("keyword" if c in fts else "meaning"),
                        "similarity": round(sim.get(c, 0), 3)})
            if len(out) >= k:
                break
        return out
    finally:
        fc.close()


def decision_endpoint(cfg, attempt, deep):
    import llmbackend
    use_deep = deep
    if attempt and not deep and cfg.get("grounding_escalate", False):
        import powermodes
        status = power.status()
        use_deep = (status.get("ac") and not status.get("saver") and
                    powermodes.effective_mode(powermodes.load()) in ("windows", "balanced", "performance"))
    if use_deep and (deep_available() or _port_open(DEEP_PORT)):
        if ensure_deep():
            return None
        proc = _deep["proc"]
        url, model = f"http://127.0.0.1:{DEEP_PORT}/v1", "inkling-2-mini"
    else:
        url, model = cfg["llm_url"], cfg["llm_model"]
        try:
            shieldlocal.chat_config(cfg)
        except PermissionError:
            return None
        if ensure_llm(cfg):
            return None
        proc = _llm_proc
    return {"url": url, "model": model, "instance": proc.pid if proc and proc.poll() is None else None,
            "attribution": llmbackend.runtime_profile(proc, url)}


def local_decider(cfg, deep, *, experimental=False):
    import llmbackend
    allowed = cfg.get("grounding_ambiguity_profiles") or []
    if experimental and not allowed:
        return None  # default to clarification without probing or loading a model

    def endpoint_for(attempt):
        endpoint = decision_endpoint(cfg, attempt, deep)
        if not experimental or not endpoint:
            return endpoint
        identity = endpoint["attribution"]
        fields = ("model", "artifact", "quantization", "backend", "device")
        if all(identity.get(k) and identity[k] != "unknown" for k in fields) and any(
                isinstance(profile, dict) and all(profile.get(k) == identity[k] for k in fields) for profile in allowed):
            return endpoint
        return None

    def decide(q, choices, work):
        return llmbackend.bounded_choice(q, choices, endpoint_for, work,
                                         cfg.get("grounding_profiles"))
    return decide


def public_answer(cfg, q, previous=None, deep=False, force=False):
    import websearch
    if quick_private_route(q):
        return None
    # A recognized sports question sends only fixed ESPN league and date parameters.
    import scoreanswers
    started = time.monotonic()
    local = scoreanswers.live_answer(q, previous)
    if local:
        return {**local, "kind": "scoreboard", "q": q, "research": False,
                "ms": round((time.monotonic() - started) * 1000), "work": []}
    req = websearch.resolve_request(q, previous)
    research = bool(websearch.RESEARCH_RE.search(q)) or (deep and force)
    try:
        info = websearch.grounded_lookup(req, cfg, explicit=force, deep=research, decide=local_decider(cfg, deep, experimental=True))
    except websearch.PrivacyError as e:
        info = {"kind": "web", "need": str(e), "outcome": "privacy_refusal", "ms": 0, "work": []}
    if info:
        info.update(q=req.query, research=research)
    return info


def indexed_answer(cfg, embedder, q, deep=False, passages=None):
    if passages is None and not LOCK.locked(cfg):
        passages = files_passages(embedder, q)
    return file_answer(cfg, q, passages or [], deep)


def file_answer(cfg, q, passages, deep=False):
    """Return whole supporting sentences and their stable passage numbers. No generated file claims reach the UI."""
    import websearch
    req = websearch.resolve_request(q, scope="files")
    work = []
    def result(text, outcome):
        return {"answer": text, "outcome": outcome, "work": work}
    def locked():
        return result("Your files are locked. Unlock with Windows Hello to ask about them.", "locked")
    if LOCK.locked(cfg):
        return locked()
    missing = "I couldn't find a passage that answers that in your files."
    sentences = []
    for n, p in enumerate(passages[:14], 1):
        for sentence in re.split(r"(?<=[.!?])\s+|[\r\n]+", p.get("text", "")[:4000]):
            sentence = sentence.strip()
            if 5 <= len(sentence) <= 600 and not sentence.endswith("?"):
                sentences.append((sentence, n, p.get("name", "")))
    if not sentences:
        return result(missing, "absent_evidence")
    if re.search(r"\bsummari[sz]e\b", req.query, re.I):
        return result("\n".join(f"{s} [{n}]" for s, n, _ in sentences[:3]), "extracts")

    parts = re.split(r"[?;]\s*(?=\w)|\s+(?:and|also)\s+(?=(?:who|when|where|how|what|which|why)\b)",
                     req.query, flags=re.I)
    answers, outcomes = [], []
    decide = local_decider(cfg, deep)
    for part in parts[:3]:
        choices = _file_choices(part, sentences)
        if not choices:
            answers.append(missing)
            outcomes.append("absent_evidence")
            continue
        if choices["conflict"]:
            answers.append("The matching passages disagree or describe different terms. I can't verify a single answer:\n" +
                           "\n".join(f"{s} [{n}]" for s, n in list(choices["quotes"].items())[:3]))
            outcomes.append("conflicting_evidence")
            continue
        decline = "The passages do not answer this question."
        quotes = choices["quotes"]
        chosen = decide(part, [decline, *quotes], work)
        if LOCK.locked(cfg):
            return locked()
        if chosen not in quotes:
            answers.append(missing)
            outcomes.append("absent_evidence" if chosen == decline else "invalid_arguments")
        else:
            answers.append(f"{chosen} [{quotes[chosen]}]")
            outcomes.append("quoted")
    if len(parts) > 3:
        answers.append("I checked the first three questions.")
        outcomes.append("budget_exhausted")
    return result("\n".join(dict.fromkeys(answers)), outcomes[0] if len(set(outcomes)) == 1 else "partial")


_FILE_RELATIONS = (
    ("fee", r"\b(?:fees?|costs?|pric(?:e|ing)|charg(?:e[sd]?|ing)|how much)\b"),
    ("sponsor", r"\b(?:fund(?:s|ed|ing|er)?|financ(?:es|ed|ing)|sponsor(?:s|ed|ing|ship)?|paid for)\b"),
    ("open", r"\b(?:open(?:s|ed|ing)?|start(?:s|ed|ing)?|beg(?:in|ins|an)|launch(?:es|ed)?)\b"),
    ("deadline", r"\b(?:due(?: date)?|deadline|no later than)\b"),
)


def _file_choices(question, sentences):
    """Rank excerpts, preserving file numbers. Match paraphrases and keep contradictory scalar values visible."""
    def words(text):
        text = text.lower()
        for label, pattern in _FILE_RELATIONS:
            text = re.sub(pattern, label, text)
        return set(re.findall(r"\w+", text)) - STOPWORDS - QUESTION_WORDS - {"s", "pdf", "indexed"}
    terms = words(question)
    fields = {key for key, _ in _FILE_RELATIONS} & terms
    names = set(re.findall(r"\b[A-Z][\w-]+", question)) - {"Who", "What", "Where", "When", "Which", "How", "Why", "According", "The"}
    ranked = []
    for sentence, n, name in sentences:
        body = words(sentence)
        combined = body | words(Path(name).stem)
        if fields - body or any(x.lower() not in combined for x in names):
            continue
        if fields and re.search(r"\b(?:unknown|unspecified|not (?:specified|listed|given)|to be determined)\b", sentence, re.I):
            continue
        if "fee" in fields and not re.search(r"[$€£%]|\d|\b(free|waived|no fee)\b", sentence, re.I):
            continue
        overlap = terms & combined
        # A relation alone cannot transfer an unrelated entity's value. Broad questions may use semantic retrieval.
        subject = terms - fields
        if fields and subject and not (subject & combined):
            continue
        ranked.append((len(overlap) + len(terms & body), sentence, n))
    ranked.sort(key=lambda r: -r[0])
    if not ranked:
        return None
    best = ranked[0][0]
    if not best:
        return None
    quotes = {}
    for score, sentence, n in ranked:
        if len(quotes) >= 7 or (best and score == 0):
            break
        quotes.setdefault(sentence, n)
    values = set()
    if fields:
        for score, sentence, _ in ranked:
            if score < best - 1:
                break
            # A different number/name in a competing, equally relevant passage deserves to be shown.
            if "fee" in fields:
                values.add(tuple(re.findall(r"(?:[$€£]\s*)?\d+(?:[.,]\d+)*%?|\bfree\b|\bwaived\b", sentence.lower())))
            else:
                values.add(sentence.casefold())
    return {"quotes": quotes, "conflict": len(values) > 1}


def files_answer_prompt(q: str, passages: list[dict], budget_chars: int = 15000) -> str:
    per = max(600, budget_chars // max(1, len(passages)))
    parts = []
    for n, p in enumerate(passages, 1):
        where = p["name"] + (f", page {p['page']}" if p.get("page") else "")
        when = datetime.fromtimestamp(p["mtime"]).strftime("%b %d, %Y") if p.get("mtime") else ""
        parts.append(f"[{n}] {where} (modified {when}):\n{p['text'][:per]}")
    return ("You answer questions using ONLY the numbered excerpts from the user's own files below. "
            "Cite every fact with the excerpt number in square brackets, like [1] or [2][3]. Quote exact figures, dates, "
            "names and amounts. Start with the direct answer in one or two sentences, then add only the details that "
            "matter (at most about 150 words, unless the user asks for a full list). If excerpts disagree or are from "
            "different versions or dates, prefer the newest and say so briefly. If the excerpts don't contain the answer, "
            "say plainly that you couldn't find it in their files, in one sentence. "
            f"Today is {datetime.now():%A %B %d, %Y}.\n" + _learned_rules("files") + "\n" + "\n\n".join(parts))


def _learned_rules(kind: str) -> str:
    """Rules SIM learned for a part of the harness (data\\sim\\harness.json)."""
    try:
        import sim
        rules = [r for r in (sim.harness().get("prompt_rules") or {}).get(kind, []) if isinstance(r, str)]
    except Exception:
        return ""
    return "".join(f"- {r}\n" for r in rules[:12])


_upscaled: dict[str, bytes] = {}
_upscale_lock = threading.Lock()


def do_upscale(raw: bytes, scale: int, mode: str) -> dict:
    import upscale as up  # loads onnxruntime-qnn only when first used
    try:
        source = Image.open(io.BytesIO(raw))
    except OSError as exc:
        raise ValueError("Choose a readable image to upscale.") from exc
    with source, _upscale_lock:
        out, info = up.upscale(source, scale=scale, mode=mode)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=False, compress_level=3)
    rid = secrets.token_hex(8)
    while len(_upscaled) >= 6:
        _upscaled.pop(next(iter(_upscaled)))
    _upscaled[rid] = buf.getvalue()
    return {"id": rid, **info, "bytes": len(_upscaled[rid])}


# --------------------------------------------------------------------------- photo editor sessions


class EditSession:
    MAX_SIDE = 4096

    def __init__(self, img: Image.Image, name: str):
        if img.getexif().get(274) in range(2, 9):
            img = ImageOps.exif_transpose(img)
        transparent = "A" in img.getbands() or "transparency" in img.info
        img = img.convert("RGBA" if transparent else "RGB")
        if max(img.size) > self.MAX_SIDE:
            img.thumbnail((self.MAX_SIDE, self.MAX_SIDE), Image.LANCZOS)
        self.original = img
        self.history = [img]
        self.history_labels = ["Original"]
        self.version = 1
        self.upscale_progress = None
        self.lock = threading.Lock()
        self.name = name
        self.touched = time.time()

    @property
    def current(self) -> Image.Image:
        return self.history[-1]

    def push(self, img: Image.Image, label="Edit"):
        self.history = (self.history + [img])[-12:]
        self.history_labels = (self.history_labels + [label])[-12:]
        self.version += 1

    def state(self):
        return {"version": self.version, "can_undo": len(self.history) > 1,
                "w": self.current.width, "h": self.current.height, "history": list(self.history_labels)}


EDITS: dict[str, EditSession] = {}
_edit_sessions_lock = threading.Lock()
_edit_lock = threading.Lock()


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=3)
    return buf.getvalue()


def edit_action(sid: str, action: str, body: bytes, qs: dict) -> dict:
    import base64
    import photoedit as pe
    s = EDITS.get(sid)
    if not s:
        raise ValueError("This edit session expired - load the image again.")
    s.touched = time.time()
    t0 = time.time()

    def check_version():
        if EDITS.get(sid) is not s:
            raise ValueError("This edit session expired - load the image again.")
        if "version" in qs and qs["version"] != [str(s.version)]:
            raise ValueError("The photo has changed since this edit was requested.")

    if action == "restyle":  # long GPU job: keep the same snapshot for description and generation
        with s.lock:
            check_version()
            cur = s.current
        import imagegen
        p = json.loads(body or b"{}")
        desc = ""
        try:
            desc = describe_image(cfg_global(), cur, "In one sentence, describe the main subjects and setting of "
                                  "this image for an artist (no style words).", 60)
        except Exception as e:
            log.warning("restyle description failed: %s", e)
        job = imagegen.start_restyle(cur, str(p.get("style", "watercolor")), float(p.get("strength", 0.6)),
                                     desc, bool(p.get("quick")))
        return {"job": job["id"], "description": desc}
    # History changes use this session's lock alone, even while another photo is running inference.
    from contextlib import nullcontext
    model_lock = nullcontext() if action in ("undo", "reset", "restore") else _edit_lock
    with s.lock, model_lock:
        check_version()
        cur = s.current
        if action == "select":
            p = json.loads(body or b"{}")
            mask, score = pe.select_object(cur.convert("RGB"), [(float(p["x"]), float(p["y"]))])
            return {"mask": "data:image/png;base64," + base64.b64encode(_png(mask)).decode(), "score": round(score, 2),
                    "seconds": round(time.time() - t0, 2)}
        if action == "upscale":
            import upscale
            if "version" not in qs:
                raise ValueError("Choose the current photo before upscaling.")
            scale = int(qs.get("scale", ["4"])[0])
            mode = qs.get("mode", ["quality"])[0]

            def progress(fraction):
                s.upscale_progress = (s.version, fraction)

            with _upscale_lock:
                progress(0)
                try:
                    out, info = upscale.upscale(cur, scale=scale, mode=mode, progress=progress)
                    s.push(out, "Upscale")
                finally:
                    s.upscale_progress = None
        elif action == "adopt":
            import imagegen
            name = os.path.basename(json.loads(body or b"{}").get("name", ""))
            path = imagegen.OUT_DIR / name
            if not path.is_file():
                raise ValueError("result not found")
            with Image.open(path) as im:
                s.push(im.convert("RGB").resize(cur.size, Image.LANCZOS), "Restyle")
        elif action == "erase":
            mask = Image.open(io.BytesIO(body)).convert("L")
            out = pe.erase(cur.convert("RGB"), mask)
            if cur.mode == "RGBA":
                out.putalpha(cur.getchannel("A"))
            s.push(out, "Erase selection")
        elif action == "removebg":
            out = pe.remove_background(cur.convert("RGB"))
            if cur.mode == "RGBA":
                out.putalpha(ImageChops.multiply(out.getchannel("A"), cur.getchannel("A")))
            s.push(out, "Remove background")
        elif action == "blur":
            amount = float(qs.get("amount", ["0.6"])[0])
            out = pe.blur_background(cur.convert("RGB"), max(0.0, min(1.0, amount)))
            if cur.mode == "RGBA":
                out.putalpha(cur.getchannel("A"))
            s.push(out, "Blur background")
        elif action == "undo":
            if len(s.history) > 1:
                s.history.pop()
                s.history_labels.pop()
                s.version += 1
        elif action == "restore":
            index = json.loads(body or b"{}").get("index")
            if type(index) is not int or not 0 <= index < len(s.history):
                raise ValueError("Choose an available edit.")
            s.push(s.history[index], "Restore " + s.history_labels[index][:48])
        elif action == "reset":
            s.history = [s.original]
            s.history_labels = ["Original"]
            s.version += 1
        else:
            raise ValueError("unknown action")
        return {"ok": True, **s.state(), "transparent": s.current.mode == "RGBA",
                "seconds": round(time.time() - t0, 2), **({"device": info["device"]} if action == "upscale" else {})}


# --------------------------------------------------------------------------- hub: helpers, triggers, chat

HELPERS: dict[str, subprocess.Popen] = {}
FILE_INDEX_THREAD: threading.Thread | None = None
HELPER_SCRIPTS = {"clicktodo": "clicktodo.py", "livecaptions": "livecaptions.py", "fileindex": "fileindex.py", "clippicker": "clippicker.py"}
HELPER_PORTS = {"clicktodo": 18201, "livecaptions": 18202}
HELPER_LOCKS = {"clicktodo": 18201, "livecaptions": 18202, "fileindex": 18203, "clippicker": 18206}  # single-instance ports


def helper_alive(name: str) -> bool:
    """True if our child is running, or another instance (e.g. left over after a crash) holds the helper's port."""
    if name == "fileindex" and sys.platform == "darwin":
        return FILE_INDEX_THREAD is not None and FILE_INDEX_THREAD.is_alive()
    p = HELPERS.get(name)
    if p and p.poll() is None:
        return True
    port = HELPER_LOCKS.get(name)
    if not port:
        return False
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return False
        except OSError:
            return True
HOTKEY_KEYS = ("hub_hotkey", "clicktodo_hotkey", "captions_hotkey", "files_hotkey", "minibar_hotkey", "clipboard_hotkey")
# The Mac app registers its own shortcuts from these keys (see macos/Sources/CapyCore/HotkeySpec.swift, which holds the
# same defaults). Settings saves them here and then asks the app to register them again. The mini bar has no shortcut
# until one is set: ⌥Space and the overlay are the main way to ask.
MAC_HOTKEY_DEFAULTS = {"mac_hotkey": "option+space", "mac_clipboard_hotkey": "ctrl+option+v",
                       "mac_minibar_hotkey": "off", "mac_captions_hotkey": "ctrl+option+l",
                       "mac_clicktodo_hotkey": "ctrl+option+q"}
_MAC_HOTKEY = re.compile(r"((cmd|ctrl|option|shift)\+){0,4}([a-z0-9]|f\d{1,2}|space|[-=\[\];',./`\\])")


def _mac_hotkey_value(key: str, value) -> str | None:
    """A valid shortcut in the Mac app's own spelling, "off" where a shortcut may be turned off, else None."""
    v = str(value or "").strip().lower()
    if v == "off":
        return v if key != "mac_hotkey" else None
    if not _MAC_HOTKEY.fullmatch(v):
        return None
    parts = v.split("+")
    mods, last = parts[:-1], parts[-1]
    if len(set(mods)) != len(mods) or set(mods) <= {"shift"} and not re.fullmatch(r"f\d{1,2}", last):
        return None  # a plain or Shift-only key would take over typing (F-keys excepted), as would a repeated modifier
    order = ["ctrl", "option", "shift", "cmd"]
    return "+".join(sorted(mods, key=order.index) + [last])


def mac_hotkey_report(cfg: dict) -> dict:
    return {"platform": "macos",
            **{k: _mac_hotkey_value(k, cfg.get(k)) or d for k, d in MAC_HOTKEY_DEFAULTS.items()},
            "defaults": dict(MAC_HOTKEY_DEFAULTS), "failed": []}


def save_mac_prefs(cfg: dict, prefs: dict) -> dict:
    current = mac_hotkey_report(cfg)
    changed = {}
    for k in MAC_HOTKEY_DEFAULTS:
        if k not in prefs:
            continue
        v = _mac_hotkey_value(k, prefs[k])
        if v is None:
            return {**current, "error": "That shortcut can’t be used. Use ⌘, ⌃ or ⌥ with a letter, number, F-key or Space."}
        if v != current[k]:
            changed[k] = v
    taken = [v for k, v in {**current, **changed}.items() if k in MAC_HOTKEY_DEFAULTS and v != "off"]
    if len(taken) != len(set(taken)):
        return {**current, "error": "Two Capy shortcuts use the same keys. Give each its own."}
    if changed:
        _persist_prefs(cfg, changed)
        cfg.update(changed)
    return mac_hotkey_report(cfg)


# Helpers that run on macOS / Linux today. The others are Win32 overlays and hotkeys (PORTING.md).
PORTABLE_HELPERS = {"fileindex"} if sys.platform != "darwin" else set()


def helper_enabled(name: str, cfg: dict) -> bool:
    if not IS_WINDOWS and name not in PORTABLE_HELPERS:
        return False
    if name == "clippicker":
        return cfg.get("clipboard_hotkey", "ctrl+shift+c") not in ("off", "", None)
    return bool(cfg.get(name))


def start_helper(name: str, cfg: dict):
    old = HELPERS.get(name)
    if old and old.poll() is None:
        old.terminate()
        try:
            old.wait(5)
        except Exception:
            old.kill()
    if helper_enabled(name, cfg):
        HELPERS[name] = subprocess.Popen([sys.executable, str(Path(__file__).with_name(HELPER_SCRIPTS[name]))], cwd=str(ROOT))


HEALTH: dict = {"restarts": {}, "last_restart": {}}


def start_embedder(embedder) -> bool:
    """Start the embedding server, or record why it can't start. Search by meaning stays off until it can; the hub,
    chat and screen history keep working, and Preferences > Health shows the reason."""
    try:
        embedder.start()
    except Exception as e:  # noqa: BLE001 - whatever stops the engine, the rest of Capy keeps running
        HEALTH["embeddings_error"] = str(e) or e.__class__.__name__
        log.error("embedding server not started: %s", HEALTH["embeddings_error"])
        return False
    HEALTH.pop("embeddings_error", None)
    return True
HUB_INBOX: list[dict] = []


def watchdog(cfg: dict, embedder, stop: threading.Event):
    """Restart helpers or the embedding server if they die (max 5 restarts per helper per 10 minutes)."""
    recent: dict[str, list[float]] = {}
    while not stop.wait(10):
        now = time.time()
        for name, p in list(HELPERS.items()):
            if helper_enabled(name, cfg) and not helper_alive(name):
                hist = [t for t in recent.get(name, []) if now - t < 600]
                if len(hist) >= 5:
                    continue  # crash loop: leave it stopped; the health view shows it
                log.warning("watchdog: %s exited with %s - restarting", name, p.returncode)
                start_helper(name, cfg)
                recent[name] = hist + [now]
                HEALTH["restarts"][name] = HEALTH["restarts"].get(name, 0) + 1
                HEALTH["last_restart"][name] = now
        if embedder.proc and embedder.proc.poll() is not None:
            log.warning("watchdog: embedding server exited - restarting")
            embedder.proc = None
            start_embedder(embedder)
            HEALTH["restarts"]["embeddings"] = HEALTH["restarts"].get("embeddings", 0) + 1


PREF_KEYS = {  # what the Preferences page may change, and how to validate it
    "interval_seconds": (int, 1, 60), "idle_pause_seconds": (int, 30, 7200), "input_free_recheck_seconds": (int, 0, 600), "llm_unload_on_battery_minutes": (int, 0, 240), "llm_unload_idle_minutes": (int, 0, 1440), "retention_days": (int, 1, 3650),
    "llm_context_tokens": (int, 4096, 32768), "llm_threads": (int, 0, 128),
    "exclude_processes": (list, None, None), "exclude_title_keywords": (list, None, None), "app_history_rules": (list, None, None),
    "clicktodo": (bool, None, None), "livecaptions": (bool, None, None), "fileindex": (bool, None, None),
    "files_roots": (list, None, None), "captions_translate_to": (str, None, None), "captions_source": (str, None, None),
    "meetings_detect": (str, None, None), "meetings_detect_ignore": (list, None, None), "meetings_autostop": (bool, None, None),
    "power_save": (bool, None, None), "power_pause_history_on_saver": (bool, None, None), "power_low_percent": (int, 5, 60),
    "exclude_private": (bool, None, None), "exclude_sites": (list, None, None), "redact_secrets": (bool, None, None),
    "lock_with_hello": (bool, None, None), "lock_minutes": (int, 0, 240),
    "meetings_detect_browsers": (bool, None, None), "dnd": (bool, None, None), "theme": (str, None, None), "hub_style": (str, None, None),
    "web_auto": (bool, None, None), "web_home_city": (str, None, None), "web_units": (str, None, None),
    "web_teams": (list, None, None), "web_topics": (list, None, None), "web_brave_key": (str, None, None),
    "sim_auto": (bool, None, None), "sim_proposer": (str, None, None), "sim_mode": (str, None, None),
    "capy_memory": (bool, None, None), "capy_learn": (bool, None, None),
    "briefing_auto": (bool, None, None), "briefing_time": (str, None, None), "nudges": (bool, None, None), "engine_watch": (bool, None, None),
    "screen_aware": (bool, None, None),
    "activity_images": (bool, None, None), "activity_quiet_hours": (bool, None, None),
    "backup_folder": (str, None, None), "model_updates": (bool, None, None), "clipboard_history": (bool, None, None),
    "clipboard_media": (bool, None, None), "clipboard_images": (bool, None, None),
    "clipboard_auto_paste": (bool, None, None),
    "wake_word": (bool, None, None), "voice_name": (str, None, None), "deep_draft": (bool, None, None),
}
PREF_CHOICES = {"meetings_detect": ("ask", "auto", "off"), "captions_source": ("system", "mic"), "theme": ("auto", "dark", "light"),
                "hub_style": ("overlay", "active", "window"), "web_units": ("us", "metric"), "sim_proposer": ("hybrid", "gemma", "inkling"),
                "sim_mode": ("auto", "suggest")}
if not (IS_WINDOWS or sys.platform == "darwin"):  # the companion is pythonw.exe on Windows, the menu-bar app on a Mac
    PREF_CHOICES["hub_style"] = ("overlay", "window")


def get_prefs(cfg: dict) -> dict:
    import fileindex
    import tts
    out = {k: cfg.get(k) for k in PREF_KEYS}
    if out.get("web_brave_key"):
        out["web_brave_key"] = MASK  # never handed back to the page
    out["files_roots_effective"] = fileindex.configured_roots(cfg)
    out["config_recovery_required"] = cfg.get("config_recovery_required", False)
    out["hub_styles"] = list(PREF_CHOICES["hub_style"])  # what this OS offers (no Active Overlay on Linux)
    out["auth_method"] = LOCK._unlocker().name
    out["platform"] = capyplatform.current().name
    out["voice_pack_available"] = tts.available()
    out["review_model_available"] = review_model_available()
    return out


_PREF_LOCK = threading.RLock()


def _persist_prefs(cfg, changes):
    """Publish a complete config generation for the server and hotkey helpers."""
    with _PREF_LOCK:
        disk = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if "clipboard_media" in changes and "clipboard_images" not in disk:
            disk["clipboard_images"] = clip_images_enabled(cfg)
        disk.update(changes)
        tmp = CONFIG_PATH.with_name(f".config-{secrets.token_hex(8)}.tmp")
        try:
            tmp.write_text(json.dumps(disk, indent=2), encoding="utf-8")
            tmp.replace(CONFIG_PATH)
        finally:
            tmp.unlink(missing_ok=True)
        cfg.update(changes)


def set_prefs(cfg: dict, body: dict) -> dict:
    with _PREF_LOCK:
        changed = _apply_prefs(cfg, body)
        return {"changed": sorted(changed), **get_prefs(cfg)}


def _apply_prefs(cfg, body):
    changed = {}
    for k, (typ, lo, hi) in PREF_KEYS.items():
        if k not in body:
            continue
        v = body[k]
        if k == "lock_minutes" and (not re.fullmatch(r"[0-9]{1,3}", str(v)) or int(v) > 240):
            continue  # Only an explicit zero selects a session-length grant.
        if typ is int:
            v = max(lo, min(hi, int(v)))
        elif typ is bool:
            v = bool(v)
        elif typ is list:
            v = [str(x).strip()[:200] for x in (v or []) if str(x).strip()][:200]
            if k == "app_history_rules" and len(app_history_rules({k: v})) != len(v):
                raise ValueError("Enter each app once as App name | seconds between checks | days to keep.")
            if k == "files_roots":
                v = [p for p in v if Path(p).is_dir()]
                if not v and sys.platform != "darwin":
                    v = None
        elif typ is str:
            v = str(v)[:400 if k == "backup_folder" else 80 if k in ("web_home_city", "web_brave_key") else 40].strip()
            if k in PREF_CHOICES and v not in PREF_CHOICES[k]:
                continue
            if k == "backup_folder" and v and not Path(v).is_dir():
                continue
        if v != cfg.get(k):
            changed[k] = v
    if changed:
        updates = dict(changed)
        entering_active = changed.get("hub_style") == "active"
        if entering_active:
            previous = cfg.get("hub_style", "overlay")
            updates["hub_previous_style"] = "window" if previous == "window" else "overlay"
            COMPANION.open(ROOT)
        try:
            _persist_prefs(cfg, updates)
        except Exception:
            if entering_active:
                COMPANION.close()
            raise
        if {"lock_minutes", "lock_with_hello"} & changed.keys():
            LOCK.lock()
        if "hub_style" in changed and not entering_active:
            COMPANION.close()
        for name in ("clicktodo", "livecaptions", "fileindex"):
            if name in changed or (name == "fileindex" and {"files_roots", "power_save", "power_low_percent"} & changed.keys()) or \
                    (name == "livecaptions" and {"captions_translate_to", "captions_source"} & changed.keys()):
                start_helper(name, cfg)  # starts, restarts or (when turned off) stops it
    return changed


def log_tail(path, count):
    """Limit diagnostic reads even when the log has been accumulating for months."""
    with path.open("rb") as source:
        end = source.seek(0, os.SEEK_END)
        start = max(0, end - 256 * 1024)
        source.seek(max(0, start - 1))
        fragment = source.read(end - source.tell())
    if start:
        fragment = fragment.partition(b"\n")[2]
    return fragment.decode("utf-8", errors="replace").splitlines()[-count:]


def health(cfg: dict) -> dict:
    procs = {n: ("running" if helper_alive(n) else f"stopped (exit {p.returncode})") for n, p in HELPERS.items() if helper_enabled(n, cfg)}
    for n in HELPER_SCRIPTS:
        if n not in procs:
            procs[n] = "not started" if helper_enabled(n, cfg) else "turned off"
    procs["embeddings"] = ("running" if _port_open(cfg["embed_port"])
                           else f"stopped: {HEALTH['embeddings_error']}" if HEALTH.get("embeddings_error") else "stopped")
    procs["chat_model"] = "loaded" if _port_open(urllib.parse.urlparse(cfg["llm_url"]).port or 80) else "starts on first use"
    pw = power.describe(cfg)
    procs["power"] = ("plugged in" if pw["ac"] else f"on battery {pw['percent']}%") + (
        " · saving battery" if pw["mode"] != "full" else "" if pw["ac"] else " · battery-aware mode off")

    import imagegen
    storage = {"screen history (encrypted)": frame_storage_bytes(FRAMES), "search index": (DB_PATH.stat().st_size if DB_PATH.exists() else 0)
               + ((DATA / "files.db").stat().st_size if (DATA / "files.db").exists() else 0),
               "image creations": directory_bytes(imagegen.OUT_DIR), "AI models": directory_bytes(ROOT / "models")}
    errors = []
    try:
        lines = log_tail(DATA / "myrecall.log", 400)
        errors = [l[:220] for l in lines if " ERROR " in l or " WARNING " in l][-5:]
    except OSError:
        pass
    import memguard
    memory = memguard.GUARD.status() if memguard.GUARD is not None else None
    return {"components": procs, "restarts": HEALTH["restarts"], "uptime": round(time.time() - HEALTH.get("started", time.time())),
            "memory": memory,
            "storage_mb": {k: round(v / 1e6, 1) for k, v in storage.items()}, "recent_problems": errors,
            "platform": capyplatform.current().name, "python": sys.version.split()[0],
            "chat_backend": __import__("llmbackend").choose(cfg),
            "screen_capture": "allowed" if CAPTURE_OS and capyplatform.current().capture.permitted() else "unavailable",
            "device_lock": "locked" if LOCK.locked(cfg) else "unlocked"}


_CAPTIONS = None


def mac_captions(cfg: dict):
    """Live Captions on a Mac run in this process; the menu-bar app draws them (captions_mac.py)."""
    global _CAPTIONS
    if _CAPTIONS is None:
        import captions_mac
        _CAPTIONS = captions_mac.CaptionService(cfg)
    return _CAPTIONS


def trigger_helper(name: str, command: str) -> bool:
    """Send a one-line command to a helper's control socket (clicktodo: 'clicktodo'/'hub'; captions: 'toggle')."""
    if sys.platform == "darwin" and name == "livecaptions":  # the menu-bar app owns the caption panel
        import hubmac
        return hubmac.overlay_cmd("captions")
    try:
        with socket.create_connection(("127.0.0.1", HELPER_PORTS[name]), timeout=2) as s:
            s.sendall((command + "\n").encode())
        return True
    except OSError:
        return False


def clicktodo_action(handler, cfg: dict, body: dict):
    """One Click to Do action for the Mac overlay. Text actions stream plain text; "Calendar" answers JSON after
    opening the event in the calendar app, where the user reviews it before saving."""
    import clickactions
    import tempfile
    action = str(body.get("action", ""))
    image = str(body.get("image") or "")
    image = image if image.startswith("data:image/") and len(image) < 4_000_000 else None
    try:
        system, content, max_tokens = clickactions.request(action, str(body.get("text", "")), str(body.get("question", "")),
                                                           str(body.get("language", "")), image)
    except ValueError as exc:
        return handler._json({"error": str(exc)}, 400)
    if action == "Calendar":
        if shieldpolicy.enabled():
            return handler._json({"error": "Capy Shield blocks sharing this selection with another app."}, 403)
        parts: list[str] = []
        stream_chat(cfg, [{"role": "user", "content": content}], parts.append, system=system, limit=20000,
                    max_tokens=max_tokens)
        try:
            ev = clickactions.parse_event("".join(parts))
            path = Path(tempfile.gettempdir()) / f"capy-event-{int(time.time())}.ics"
            path.write_text(clickactions.make_ics(ev), encoding="utf-8", newline="")
            shieldpolicy.require_unprotected()
            capyplatform.open_path(str(path))
        except PermissionError as exc:
            return handler._json({"error": str(exc)}, 403)
        except (ValueError, TypeError, OSError) as exc:
            return handler._json({"error": f"Couldn't read an event from that text ({exc})."}, 422)
        return handler._json({"title": str(ev.get("title") or "Event")})
    handler.send_response(200)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()

    def write(t):
        handler.wfile.write(t.encode("utf-8"))
        handler.wfile.flush()
    try:
        stream_chat(cfg, [{"role": "user", "content": content}], write, system=system, limit=20000, max_tokens=max_tokens)
    except (BrokenPipeError, ConnectionResetError):
        pass  # the overlay closed
    except Exception as exc:
        log.warning("click to do: %s", exc)
        write(f"\n\nModel error: {exc}")


def save_prefs(cfg: dict, prefs: dict) -> dict:
    changed = {}
    for k in HOTKEY_KEYS:
        v = str(prefs.get(k, "")).strip().lower()
        if k == "clipboard_hotkey" and v == "off" and v != cfg.get(k):
            changed[k] = v
            continue
        if v and v != cfg.get(k) and re.fullmatch(r"copilot|((ctrl|alt|shift|win)\+){1,3}([a-z0-9]|f\d{1,2}|space)", v):
            changed[k] = v
    if changed:
        _persist_prefs(cfg, changed)
        owners = {"clipboard_hotkey": "clippicker", "captions_hotkey": "livecaptions"}
        for helper in sorted({owners.get(key, "clicktodo") for key in changed}):
            start_helper(helper, cfg)
        time.sleep(3)  # let them register so we can report shortcuts that are taken
    return hotkey_report(cfg)


def hotkey_report(cfg: dict) -> dict:
    p = DATA / "hotkey_failures.json"
    try:
        failed = json.loads(p.read_text()) if p.exists() else []
    except Exception:
        failed = []
    picker_key = cfg.get("clipboard_hotkey", "ctrl+shift+c")
    if helper_enabled("clippicker", cfg):
        try:
            picker = json.loads((DATA / "clipboard-hotkey.json").read_text(encoding="utf-8"))
            if picker.get("failed") == picker_key and picker_key not in failed:
                failed.append(picker_key)
        except (OSError, ValueError, AttributeError):
            pass
    return {**{k: cfg.get(k) for k in HOTKEY_KEYS}, "failed": failed}


CAPY_CORE = ("You are the assistant in Capy Space. Answer the question directly in plain language. "
             "Use concrete details and structure only where they help. Omit stock openings, repeated summaries, "
             "emojis, and closing offers unless the user asks for that style. State uncertainty plainly. "
             "Only say an action succeeded when you have a result confirming it.")
CAPY = (CAPY_CORE + " What you can do in Capy Space (suggest one only when the user asks what you can do or clearly needs a "
        "different tool): answer from the user's screen history, files, "
        "meetings and clipboard, look up scores, news, weather, and prices, record meetings, create and edit images, "
        "show live captions, and use voice chat. The desktop agent asks for approval before changes. "
        "Windows also supports Click to Do and Windows Settings actions.")


def stream_chat(cfg, messages: list, write, system: str | None = None, limit: int = 4000, deep: bool = False,
                max_tokens: int = 900, ordinary_chat: bool = False):
    import llmbackend
    if ordinary_chat:
        context = min(8192, llmbackend.llama_context(cfg)) if llmbackend.choose(cfg) == "llamacpp" else 8192
        messages = shieldlocal.recent_chat(messages[-12:], context, max_tokens)
    if deep and (deep_available() or _port_open(DEEP_PORT)):
        return stream_deep(messages, write, system, limit)
    if not llmbackend.local_url(cfg["llm_url"]):
        write("This request needs a local model endpoint.")
        return {"status": "source_disabled"}
    err = ensure_llm(cfg)
    if err:
        write(err)
        return {"status": "unavailable"}
    proc = _llm_proc
    system = system or (CAPY + " Be concise and direct. " + f"Today is {datetime.now():%A %B %d, %Y}.")
    msgs = [{"role": "system", "content": system}] + shieldlocal.messages(messages[-12:], limit)
    body = json.dumps({"model": cfg["llm_model"], "messages": msgs, "max_tokens": max_tokens, "temperature": 0.6,
                       "stream": True}).encode()
    req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
    t0 = time.perf_counter(); tm = {}
    try:
        _stream_body(req, write, tm, t0)
        return dict(llmbackend.runtime_profile(proc, cfg["llm_url"], tm.get("model")), phase="answer",
                    ms=round((time.perf_counter() - t0) * 1000))
    finally:
        log.info("llm: %d msgs, system %d chars, history %d chars | prompt %s tok in %s ms, wrote %s tok | first word %.2fs",
                 len(msgs), len(system), sum(len(json.dumps(m["content"])) for m in msgs[1:]), tm.get("prompt_n"),
                 round(tm.get("prompt_ms") or 0), tm.get("predicted_n"), tm.get("first") or -1)


def _stream_body(req, write, tm: dict, t0: float):
    with shieldlocal.open_model(req, timeout=300) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                j = json.loads(payload)
                if j.get("model"):
                    tm["model"] = j["model"]
                if j.get("timings"):
                    tm.update(j["timings"])
                delta = j["choices"][0].get("delta", {}).get("content") if j.get("choices") else None
            except Exception:
                continue
            if delta and "first" not in tm:
                tm["first"] = time.perf_counter() - t0
            if delta:
                try:
                    write(delta)
                except (ConnectionError, OSError):  # the window asking was closed: stop generating for nobody
                    return


def mem_now(cfg, q: str) -> str:
    return memory_block(cfg, q)


def screen_reply(cfg, q: str, *, source=None, voice=False):
    """Answer with one verified window and Capy’s owned model process."""
    import screenctx
    import trustedlocal

    grant = LOCK.grant_id(cfg)

    def authorized():
        return (cfg.get("screen_aware", True) and not cfg.get("config_recovery_required")
                and grant is not None and LOCK.grant_id(cfg) == grant)

    if not authorized():
        return None, "Enable window context and unlock Capy before using the screen."
    sc = screenctx.context(q, cfg, ocr_lines, excluded, source=source, grant=grant, authorized=authorized)
    if sc.get("none") or sc.get("private"):
        return None, sc.get("none") or "This window is private or Capy couldn’t verify it."
    parts = [{"type": "text", "text": screenctx.evidence(q, sc)}]
    if sc.get("image"):
        parts.append({"type": "image_url", "image_url": {"url": sc["image"]}})
    style = "Reply in one to three spoken sentences." if voice else "Be concise and direct."
    messages = [{"role": "system", "content": CAPY_CORE + " " + style + " " + screenctx.SYSTEM_GUIDANCE},
                {"role": "user", "content": parts}]
    try:
        reply = trustedlocal.chat(cfg, ROOT, ensure_llm, lambda: _llm_proc, authorized, messages,
                                  max_tokens=250 if voice else 600)
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, http.client.HTTPException):
        return None, "Capy’s local model could not answer from the window. Check model setup and try again."
    if not authorized():
        return None, "Capy locked while the window answer was in progress."
    return sc, reply


def screen_answer(cfg, q: str, write, voice: bool = False) -> bool:
    _, reply = screen_reply(cfg, q, voice=voice)
    write(reply)
    return True


def day_summary(cfg) -> dict | None:
    """Your last active day before today, from screen history: top apps (minutes), the last thing open, meetings."""
    import briefing
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    c = db()
    try:
        last = historydb.rows(c, "last_before", midnight)[0][0]
        if not last:
            return None
        start = datetime.fromtimestamp(last).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        rows = [dict(zip(("app", "title", "ts"), row)) for row in historydb.rows(c, "day", start, start + 86400)]
    finally:
        c.close()
    if not rows:
        return None
    mins: collections.Counter = collections.Counter()
    for a, b in zip(rows, rows[1:] + [None]):
        gap = min(600, (b["ts"] - a["ts"]) if b else 60)  # time until the next snapshot, capped (idle gaps don't count)
        mins[briefing.app_name(a["app"])] += gap / 60
    own = {*HUB_TITLES, "ApplicationFrameHost", "pythonw", "python", "SearchHost", "ShellExperienceHost", "LockApp",
           "StartMenuExperienceHost", "TextInputHost", "Microsoft.CmdPal.UI", "MyRecallOverlay"}  # Windows plumbing, not "apps"
    apps = {briefing.app_name(r["app"]) for r in rows}
    titles = [r["title"] for r in reversed(rows) if r["title"] and r["title"] not in own and r["title"] not in apps
              and not any(o in r["title"] for o in HUB_TITLES)]
    day = datetime.fromtimestamp(start)
    days_ago = (datetime.now().date() - day.date()).days
    label = "Yesterday" if days_ago == 1 else f"On {day:%A}"
    mts = []
    try:
        mts = [m.get("title") or "a meeting" for m in meetings.all_meetings()
               if m.get("started") and start <= float(m["started"]) < start + 86400][:4]
    except Exception:
        pass
    return {"label": label, "apps": [(a, round(m)) for a, m in mins.most_common(4) if round(m) >= 1 and a not in own],
            "last": titles[0][:80] if titles else None, "meetings": mts}


def briefing_ctx(cfg) -> dict:
    import capymem

    def reminders():
        if not cfg.get("capy_memory", True):
            return []
        return [{"id": i["id"], "text": i["text"]} for i in capymem.load()["items"] if i["text"].startswith("Reminder:")][:6]
    return {"unlocked": lambda: not LOCK.locked(cfg), "day_summary": lambda: day_summary(cfg), "reminders": reminders,
            "llm": lambda p: llm_once(cfg, p), "name": lambda: capymem.profile().get("name") if cfg.get("capy_memory", True) else ""}


def memory_block(cfg, q: str) -> str:
    """Capy's memory for a prompt: the profile always; related notes only while Capy Space is unlocked."""
    if not cfg.get("capy_memory", True):
        return ""
    try:
        import capymem
        return capymem.prompt_block(q, unlocked=not LOCK.locked(cfg))
    except Exception:
        log.exception("memory block")
        return ""


def memory_command(cfg, q: str) -> dict | None:
    """'remember that…', 'my team is…', 'I live in…', 'call me…', 'forget…', 'what do you remember about me?'.
    Returns {"reply", "saved"?, "forgot"?} or None when the message isn't a memory instruction."""
    if not cfg.get("capy_memory", True):
        return None
    import capymem
    import websearch
    c = capymem.command(q)
    if not c:
        return None
    if c["action"] == "list":
        if LOCK.locked(cfg):
            return {"reply": "My memory of you is locked - unlock Capy Space with Windows Hello and ask me again."}
        pub = capymem.public()
        p, items = pub["profile"], pub["items"]
        lines = ([f"Your name: {p['name']}"] if p.get("name") else []) + ([f"Home: {p['city']}"] if p.get("city") else []) + \
                ([f"Teams: {', '.join(p['teams'])}"] if p.get("teams") else []) + [i["text"].rstrip(".") for i in items[:15]]
        if not lines:
            return {"reply": "I don't remember anything about you yet. Tell me things like “remember that I prefer metric units” "
                             "or “my team is the Lakers”, and I'll keep them here on this PC."}
        return {"reply": "Here's what I remember (you can change it in Preferences → Capy's memory):\n" + "\n".join(f"- {x}" for x in lines),
                "private_context": True}
    if c["action"] == "forget":
        gone = capymem.forget_matching(c["what"])
        said = c["what"].lower()
        teams = [t for t in (cfg.get("web_teams") or []) if t.lower().split()[-1] not in said]  # "forget my team is the Lakers"
        if teams != (cfg.get("web_teams") or []):
            set_prefs(cfg, {"web_teams": teams})
            gone = gone or [f"you follow {t}" for t in (cfg.get("web_teams") or []) if t not in teams]
        return {"reply": ("Done - I've forgotten: " + "; ".join(g.rstrip(".") for g in gone) + ".") if gone else
                "I couldn't find a memory about that. Say “what do you remember about me?” to see what I have.", "forgot": gone}
    text, extra, kind = c["text"], [], "note"
    if c.get("teams"):
        found = []
        for t in c["teams"]:
            try:
                cands = websearch.find_teams(f"{t} game")
                if cands:
                    found.append(websearch._closest(cands[0], None)["name"])
            except Exception:
                pass
        if found:
            p = capymem.profile()
            capymem.set_profile(teams=list(dict.fromkeys((p.get("teams") or []) + found)))
            set_prefs(cfg, {"web_teams": list(dict.fromkeys((cfg.get("web_teams") or []) + found))})
            text, kind = f"Follows {', '.join(found)}", "profile"
            extra.append("I'll keep their scores fresh, so “how did my team do?” is instant")
    if c.get("city"):
        capymem.set_profile(city=c["city"])
        set_prefs(cfg, {"web_home_city": c["city"]})
        kind = "profile"
        extra.append("I'll use it for the weather")
    if c.get("name"):
        capymem.set_profile(name=c["name"])
        kind = "profile"
    units = "metric" if re.search(r"(?i)\b(metric|celsius|centigrade|km/h|kilomet)", text) else \
        "us" if re.search(r"(?i)\b(imperial|fahrenheit|miles|mph)\b", text) else None
    if units and units != cfg.get("web_units", "us"):  # a remembered preference that has a setting: apply it too
        set_prefs(cfg, {"web_units": units})
        extra.append("weather will use " + ("°C and km/h" if units == "metric" else "°F and mph"))
    it = capymem.add(text, kind, "you")
    if not it:
        return {"reply": "I won't store that - it looks like something private (a password, card or ID number). Keep it somewhere safe instead."}
    reply = (f"Nice to meet you, {c['name']}! I'll remember that." if c.get("name") else "Got it - I'll remember that.") + \
        (" " + "; ".join(extra) + "." if extra else "")
    return {"reply": reply, "saved": {"id": it["id"], "text": it["text"]}}


def sim_ctx(cfg, embedder=None) -> dict:
    """What a SIM round needs. Policy = Gemma on the NPU (fixed). Proposer: Gemma drafts on the NPU, Inkling reviews
    (hybrid), or either alone. Plus a short-answer judge, the agent planner and Ask-my-files hooks."""
    import llmbackend
    import powermodes
    def power_profile():
        status = power.status()
        return {"supply": "AC" if status.get("ac") else "battery", "saver": status.get("saver"),
                "mode": powermodes.effective_mode(powermodes.load())}

    runtime = llmbackend.runtime_profile(_llm_proc, cfg["llm_url"])
    runtime.update(llmbackend.sim_identity(_llm_proc))
    runtime["backend"] = runtime.get("backend") or "unknown"
    runtime["model"] = runtime.get("model") or "unknown"
    runtime["power"] = power_profile()
    runtime["grounding_profiles"] = cfg.get("grounding_profiles", {})
    runtime["grounding_ambiguity_profiles"] = cfg.get("grounding_ambiguity_profiles", [])
    def observe(work, reviewing=False):
        if work:
            target = runtime.setdefault("reviewer", {}) if reviewing else runtime
            target.update({k: work[k] for k in ("model", "artifact", "quantization", "backend", "device", "context", "settings") if k in work})
            target.update(llmbackend.sim_identity(_deep["proc"] if reviewing else _llm_proc))
            target["backend"] = target.get("backend") or "unknown"
            target["model"] = target.get("model") or "unknown"
            target["power"] = power_profile()

    def collect(system, messages, max_tokens, limit=6000):
        out: list[str] = []
        observe(stream_chat(cfg, messages, out.append, system=system, limit=limit, max_tokens=max_tokens))
        return "".join(out).replace("⁣", "")

    def policy(system, question):
        return collect(system, [{"role": "user", "content": question}], 260, 4000)

    def draft(system, prompt):  # Gemma: fast, on the NPU
        return collect(system, [{"role": "user", "content": prompt}], 1800, 80000)

    def review(system, prompt):  # Inkling: slower, reasons first (CPU). Hybrid only needs a review -> lighter reasoning
        out: list[str] = []
        observe(stream_deep([{"role": "user", "content": prompt}], out.append, system, 80000,
                            effort="low" if cfg.get("sim_proposer", "hybrid") == "hybrid" else "medium"), reviewing=True)
        return "".join(out)

    def judge(prompt):
        return collect("Answer exactly in the requested format, briefly.", [{"role": "user", "content": prompt}], 160, 8000)

    def agent_think(system, messages):
        return collect(system, messages, 300, 6000)

    def files_answer(q):
        ps = files_passages(embedder, q) if embedder and not LOCK.locked(cfg) else []
        if not ps:
            return "I couldn't find that in your indexed files.", []
        answer = file_answer(cfg, q, ps)["answer"]
        return answer, [p["name"] for p in ps]

    def files_sample(n):
        if LOCK.locked(cfg) or not (DATA / "files.db").exists():
            return []
        fc = files_db()
        try:
            rows = fc.execute("SELECT f.name, c.text FROM chunks c JOIN files f ON f.id = c.file_id WHERE c.idx >= 0 AND "
                              "(c.space IS NULL OR c.space != 'image') AND length(c.text) > 400 ORDER BY random() LIMIT ?", (n,)).fetchall()
            return [(r["name"], r["text"]) for r in rows]
        finally:
            fc.close()
    want = cfg.get("sim_proposer", "hybrid")
    has_deep = deep_available()
    mode = want if (want == "gemma" or has_deep) else "gemma"
    return {"llm": policy, "draft": draft, "review": review if has_deep else None, "mode": mode, "judge": judge,
            "agent_think": agent_think, "files_answer": files_answer if embedder else None,
            "files_sample": files_sample if embedder else None, "locked": lambda: LOCK.locked(cfg),
            "sim_profile": runtime, "power_profile": runtime["power"],
            "policy": runtime.get("model") or "unknown", "proposer": mode}


def llm_once(cfg, prompt: str) -> str:
    """One short non-streamed Gemma answer (e.g. turning a research question into search queries)."""
    out: list[str] = []
    stream_chat(cfg, [{"role": "user", "content": prompt}], out.append,
                system="Follow the requested output format exactly. No explanations.", limit=4000)
    return "".join(out)


def stream_deep(messages: list, write, system: str | None, limit: int, effort: str = "medium"):
    """Inkling 2 Mini: it reasons first (hidden; we show a 'thinking' marker), then answers."""
    err = ensure_deep()
    if err:
        write(err)
        return
    msgs = ([{"role": "system", "content": system}] if system else []) + shieldlocal.messages(messages[-12:], limit)
    body = json.dumps({"model": "inkling-2-mini", "messages": msgs, "max_tokens": 4096, "stream": True,
                       "chat_template_kwargs": {"reasoning_effort": effort}}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{DEEP_PORT}/v1/chat/completions", body, {"Content-Type": "application/json"})
    import llmbackend
    thinking = False
    t0, model, proc = time.perf_counter(), None, _deep["proc"]
    with shieldlocal.open_model(req, timeout=900) as r:
        for raw in r:
            _deep["last"] = time.time()
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            if line[5:].strip() == "[DONE]":
                break
            try:
                packet = json.loads(line[5:])
                model = packet.get("model") or model
                d = packet["choices"][0].get("delta", {})
            except Exception:
                continue
            if d.get("reasoning_content") and not thinking:
                thinking = True
                write("⁣")  # invisible marker: the UI shows "thinking…" until the answer starts
            if d.get("content"):
                try:
                    write(d["content"])
                except (ConnectionError, OSError):
                    return
    return dict(llmbackend.runtime_profile(proc, f"http://127.0.0.1:{DEEP_PORT}/v1", model), phase="answer",
                ms=round((time.perf_counter() - t0) * 1000))


_CFG: dict = {}


def cfg_global() -> dict:
    return _CFG or load_config()


def describe_image(cfg: dict, img: Image.Image, prompt: str, max_tokens: int = 120) -> str:
    """One-shot question about an image to the local vision model (Gemma 4 + projector on the NPU)."""
    import base64
    if ensure_llm(cfg):
        return ""
    im = img.convert("RGB")
    im.thumbnail((768, 768))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    body = json.dumps({"model": cfg["llm_model"], "max_tokens": max_tokens, "temperature": 0.1, "messages": [
        {"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}]}]}).encode()
    req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
    with shieldlocal.open_model(req, timeout=180) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"].strip().replace("**", "")


def enhance_prompt(cfg, prompt: str) -> str:
    err = ensure_llm(cfg)
    if err:
        raise RuntimeError(err)
    system = ("You write prompts for an image generator. Expand the user's idea into ONE vivid, concrete prompt of at "
              "most 60 words: subject, setting, composition, lighting, style, mood. Output only the prompt, no quotes.")
    body = json.dumps({"model": cfg["llm_model"], "max_tokens": 120, "temperature": 0.7,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
    with shieldlocal.open_model(req, timeout=120) as r:
        out = json.loads(r.read())["choices"][0]["message"]["content"].strip().strip('"')
    return re.sub(r"^(prompt|image prompt)\s*:\s*", "", out, flags=re.I)


_thumb_cache: dict[int, bytes] = {}


def file_thumb(fid: int) -> bytes | None:
    if fid in _thumb_cache:
        return _thumb_cache[fid]
    fc = files_db()
    try:
        r = fc.execute("SELECT path FROM files WHERE id=? AND kind='image'", (fid,)).fetchone()
    finally:
        fc.close()
    if not r:
        return None
    shieldpolicy.require_local_path(r["path"])
    with Image.open(r["path"]) as im:
        im.thumbnail((480, 480))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "WEBP", quality=70)
    if len(_thumb_cache) > 400:
        _thumb_cache.clear()
    _thumb_cache[fid] = buf.getvalue()
    return _thumb_cache[fid]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------------------- web server


ACTIVE_OVERLAY_OS = IS_WINDOWS or sys.platform == "darwin"


def active_context_module():
    """Point-bound window context: UI Automation on Windows, the Accessibility API on a Mac."""
    if IS_WINDOWS:
        import activecontext
        return activecontext
    import activecontext_mac
    return activecontext_mac


def active_overlay_request(action, body, cfg, embedder, stop, grant_id):
    if not ACTIVE_OVERLAY_OS:
        return {"error": "The Active Overlay is only available on Windows and macOS."}, 409
    if action == "toggle-mode":
        if body:
            raise ValueError("Mode switch takes no arguments")
        with _PREF_LOCK:
            if stop.is_set():
                return {"error": "Capy Space is stopping."}, 409
            if LOCK.locked(cfg):
                return {"locked": True, "error": "Unlock Capy Space to switch modes."}, 423
            style = "active"
            if cfg.get("hub_style") == "active":
                style = "window" if cfg.get("hub_previous_style") == "window" else "overlay"
            _apply_prefs(cfg, {"hub_style": style})
            return {"enabled": style == "active", "hub_style": style}, 200
    with _PREF_LOCK:
        if cfg.get("hub_style") != "active" or stop.is_set():
            return {"error": "Active Overlay is off."}, 409
        if action == "register":
            COMPANION.register(body.get("instance"), body.get("pid"))
            return {"ok": True}, 200
        if action == "open":
            command = body.get("command", "prompt")
            if command not in ("prompt", "toggle"):
                raise ValueError("Invalid command")
            COMPANION.open(ROOT, command)
            return {"ok": True}, 200
    if action == "hub":
        import hubwin
        view = body.get("view", "home")
        if view not in ("home", "prefs", "agent"):
            raise ValueError("Invalid view")
        if view != "home" and IS_WINDOWS and not hubwin.OVERLAY_EXE.exists():
            HUB_INBOX.append({"nav": view, "t": time.time()})
        threading.Thread(target=hubwin.show_hub, args=(cfg, view), daemon=True).start()
        return {"ok": True}, 200
    if action not in ("ask", "act"):
        return {"error": "Unknown companion action."}, 404
    if not cfg.get("screen_aware", True):
        return {"error": "Screen awareness is off in Settings."}, 403
    if action == "act" and shieldpolicy.enabled():
        return {"error": "Shield is on. You can ask about this window. Desktop changes are blocked."}, 403
    question = body.get("question")
    if (not isinstance(question, str) or not question.strip() or len(question) > 2000
            or set(body) != {"question", "x", "y", "hwnd", "pid"}):
        raise ValueError("Invalid question or target")
    question = question.strip()
    target = {k: body[k] for k in ("x", "y", "hwnd", "pid")}
    bounds = {"x": (-2**31, 2**31-1), "y": (-2**31, 2**31-1),
              "hwnd": (1, 2**63-1), "pid": (1, 2**32-1)}
    if any(type(v) is not int or not bounds[k][0] <= v <= bounds[k][1] for k, v in target.items()):
        raise ValueError("Invalid point or window")
    grant = grant_id()
    if not grant:
        return {"error": "Unlock Capy Space to use screen context."}, 423
    helper_pid = COMPANION.state()["helper_pid"]
    if not helper_pid:
        return {"error": "The companion session has ended."}, 409

    def available():
        return (not stop.is_set() and cfg.get("hub_style") == "active" and cfg.get("screen_aware", True)
                and COMPANION.state()["helper_pid"] == helper_pid and grant_id() == grant)

    activecontext = active_context_module()
    policy = {"excluded": excluded, "locked": lambda: not available(), "helper_pid": helper_pid,
              "grant_id": grant_id}
    try:
        captured = activecontext.capture(cfg, target, **policy, want_image=(action == "ask"))
    except activecontext.BrowserUnavailable as error:
        return {"error": str(error)}, 403
    binding = captured["target"]

    def verified():
        if not available():
            return False
        try:
            captured["verify"]()
        except (PermissionError, LookupError):
            return False
        return True

    def local_model(messages, limit):
        if not verified():
            raise PermissionError("The pointed window changed.")
        reply = trustedlocal.chat(cfg, ROOT, ensure_llm, lambda: _llm_proc, verified, messages, limit)
        if not verified():
            raise PermissionError("The pointed window changed.")
        return reply

    if action == "ask":
        return {"answer": local_model(activecontext.question_messages(question, captured), 400)}, 200
    overrides = {"active_mode": "act", "active_context": captured, "active_target": binding,
                 "locked": lambda: not available(), "memory": lambda _q: "",
                 "active_think": lambda system, turns: local_model([{"role": "system", "content": system}, *turns], 420)}
    if not verified():
        raise PermissionError("Point at the window again.")
    run = start_agent(question, cfg, embedder, overrides=overrides)
    if run is None:
        return {"error": "Finish or stop the current agent task first."}, 409
    return agent_status(cfg, run), 200


def agent_status(cfg, run):
    status = run.public() if run else {"state": "idle", "steps": []}
    if LOCK.locked(cfg):
        return {"steps": [], **{k: status[k] for k in ("state", "run_id") if k in status}}
    return status


def conversation_status(cfg, status):
    if LOCK.locked(cfg):
        return {"active": status["active"], "state": status["state"], "level": 0, "partial": "", "turns": [], "pending": False}
    return status


def utility_context(cfg, embedder, stop=None):
    unlocked = lambda: not (stop and stop.is_set()) and not LOCK.locked(cfg)

    def grant_id():
        return None if stop and stop.is_set() else LOCK.grant_id(cfg)

    def private_vectors(texts):
        import embedfmt
        payload = {"input": embedfmt.adapt(texts, cfg.get("embed_model", ""))}
        result = trustedlocal.post(cfg["embed_port"], "/v1/embeddings", payload,
                                   [bin_dir(ROOT) / f"llama-server{EXE}"], unlocked, embedder.proc)
        rows = sorted(result["data"], key=lambda row: row["index"])
        vectors = np.array([row["embedding"] for row in rows], dtype=np.float32)
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-6)

    def semantic(query, limit, index_path):
        from capyfind import scoped_semantic
        return scoped_semantic(query, limit, index_path, files_db=files_db, file_vectors=FILEVEC,
                               private_vectors=private_vectors, model=cfg["embed_model"], unlocked=unlocked)

    def local_llm(prompt):
        return trustedlocal.chat(cfg, ROOT, ensure_llm, lambda: _llm_proc, unlocked, [{"role": "user", "content": prompt}])

    return {"cfg": cfg, "data": DATA, "unlocked": unlocked, "grant_id": grant_id, "semantic": semantic,
            "local_llm": local_llm, "ocr_lines": ocr_lines, "pick_file": lambda: pick_path("send-file")}


def make_handler(cfg, state: State, embedder: Embedder, token: str, stop: threading.Event):
    import chatarchive
    import devicechecks
    import macselection
    utilities = utility_context(cfg, embedder, stop)
    device_checks = devicechecks.DeviceChecks(grant_id=utilities["grant_id"], stop=stop)
    selections = macselection.Selections(DATA) if sys.platform == "darwin" else None

    class H(http.server.BaseHTTPRequestHandler):
        def _local_client(self, method):
            import shieldclient
            with foreground.request():
                return shieldclient.handle(self, method, utilities["unlocked"],
                    lambda msgs, limit, allowed: trustedlocal.chat(cfg, ROOT, ensure_llm, lambda: _llm_proc, allowed, msgs, limit))

        def do_GET(self):
            if self.path.startswith("/shield/v1/"):
                return self._local_client("GET")
            return self._get()

        def do_POST(self):
            if self.path.startswith("/shield/v1/"):
                return self._local_client("POST")
            return self._post()

        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype="application/json", extra=None):
            try:
                historydb.check()  # Last check after JSON serialization or raster decryption.
            except historydb.Locked:
                code, body, ctype, extra = 423, b'{"locked":true}', "application/json", None
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-DNS-Prefetch-Control", "off")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if code == 200:
                if not historydb.write_body(self.wfile, body):
                    self.close_connection = True
            else:
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode())

        def _authorized(self, qs, *, root_launch=False) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost"):
                return False  # blocks DNS-rebinding attacks from web pages
            cookie = self.headers.get("Cookie") or ""
            m = re.search(r"(?:^|;\s*)myrecall=([^;]*)", cookie)
            query_token = qs.get("t", [None])[0]
            # Only a valid root launch can repair a stale cookie. Other requests keep cookie precedence.
            if root_launch and query_token and query_token.isascii() and secrets.compare_digest(query_token, token):
                return True
            if root_launch and "c" in qs:  # a one-time launch code ("Open as a window" on a Mac: launchcodes.py)
                import launchcodes
                if launchcodes.consume(qs["c"][0]):
                    return True
            given = (m.group(1) if m else None) or query_token or self.headers.get("X-MyRecall-Token")
            return bool(given and given.isascii() and secrets.compare_digest(given, token))

        def _native_shell(self):
            supplied = self.headers.get("X-MyRecall-Token", "")
            return (selections is not None and self.headers.get("Origin") is None
                    and self.headers.get("Cookie") is None and self.headers.get("Sec-Fetch-Site") is None
                    and supplied.isascii() and secrets.compare_digest(supplied, token))

        def _get(self):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            if not self._authorized(qs, root_launch=u.path == "/"):
                return self._send(403, (b"Forbidden - open Capy Space from the menu bar" if sys.platform == "darwin" else b"Forbidden - open Capy Space with: myrecall.ps1 open"), "text/plain")
            if u.path in ("/api/native/status", "/api/native/quick-look"):
                if not self._native_shell():
                    return self._json({"error": "Use this command in the macOS app."}, 403)
                if u.path.endswith("/status"):
                    import imagegen
                    recorder = meetings.REC
                    with recorder.lock:
                        recording, notes = bool(recorder.current), len(recorder.processing)
                    jobs, image_job, image_failed = imagegen.menu_activity()
                    with closing(db()) as history:
                        newest = history.execute("SELECT max(ts) FROM frames").fetchone()[0]
                    return self._json({**screen_history_status(cfg, state, newest),
                                       "recording": recording, "meeting_jobs": notes, "image_jobs": jobs,
                                       "image_job": image_job, "image_failed": image_failed})
                try:
                    with historydb.grant(utilities["grant_id"]):
                        path = attachments.preview_file(qs.get("id", [""])[0], DATA, historydb.check)
                        return self._json({"path": path})
                except historydb.Locked:
                    return self._json({"error": "Unlock Capy before previewing files."}, 423)
                except (attachments.Rejected, OSError, ValueError):
                    return self._json({"error": "This file is unavailable for Quick Look."}, 404)
            if u.path == "/api/active-overlay/status":
                return self._json({**COMPANION.state(), "enabled": cfg.get("hub_style") == "active",
                                   "screen_aware": cfg.get("screen_aware", True), "locked": LOCK.locked(cfg)})
            if u.path == "/api/lock/status":
                return self._json({"locked": LOCK.locked(cfg)})
            if u.path == foreground.ACTIVITY_PATH:
                return self._json(foreground.snapshot())
            if u.path == "/api/device-checks/status":
                if not utilities["unlocked"]():
                    return self._json({"state": "locked"}, 423)
                return self._json(device_checks.status())
            if u.path == "/api/chat-archive":
                with foreground.http_request("GET", u.path):
                    return self._archive(qs.get("id", [None])[0], None, qs.get("q", [""])[0])
            if u.path == "/api/workspaces":
                return self._workspaces()
            if (LOCKED_PATHS.match(u.path) or LOCKED_EXTRA.match(u.path)) and LOCK.locked(cfg):
                return self._json({"locked": True, "error": "Capy Space is locked"}, 423)
            with foreground.http_request("GET", u.path):
                if u.path == "/api/clips" or u.path.startswith("/api/clips/"):
                    return self._clipboard("GET", u, qs)
                if historydb.private_get(u.path):
                    try:
                        with historydb.grant(utilities["grant_id"]), closing(db()) as history:
                            return self._get_route(history, u, qs)
                    except historydb.Locked:
                        return self._json({"locked": True}, 423)
                return self._get_route(None, u, qs)

        def _workspaces(self, body=None):
            try:
                with historydb.grant(utilities["grant_id"]):
                    def frame(fid, ts):
                        with closing(db()) as c:
                            found = historydb.identity(c, fid)
                        return found is not None and found[0] == ts
                    return self._json(workspaces.update(DATA, decrypt, encrypt, historydb.check, body, frame=frame))
            except historydb.Locked:
                return self._json({"error": "Unlock Capy Space."}, 423)
            except (OSError, ValueError, TypeError, KeyError):
                return self._json({"error": "The workspace entry could not be read or saved."}, 400)

        def _archive(self, chat_id, action, query=""):
            try:
                with historydb.grant(utilities["grant_id"]):
                    if action is None:
                        result = (chatarchive.get_chat(DATA, chat_id, decrypt, historydb.check) if chat_id is not None
                                  else chatarchive.list_chats(DATA, decrypt, historydb.check, query))
                    elif action.get("action") == "save":
                        result = chatarchive.save_chat(DATA, action.get("title"), action.get("messages"),
                                                       encrypt, historydb.check)
                    elif action.get("action") == "delete":
                        chatarchive.delete_chat(DATA, action.get("id"), historydb.check)
                        result = {"ok": True}
                    else:
                        return self._json({"error": "Choose save or delete."}, 400)
                    return self._json(result)
            except historydb.Locked:
                return self._json({"locked": True}, 423)
            except FileNotFoundError:
                return self._json({"error": "Saved chat is no longer available."}, 404)
            except ValueError as error:
                return self._json({"error": str(error)}, 400)
            except Exception:
                log.exception("saved chat")
                return self._json({"error": "Capy couldn’t access saved chats."}, 500)

        def _clipboard(self, method, u, qs):
            origin = self.headers.get("Origin")
            if ((origin and origin != "http://" + self.headers.get("Host", ""))
                    or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
                return self._json({"error": "Open Clipboard in Capy Space."}, 403)
            grant = utilities["grant_id"]()

            def current():
                return grant is not None and utilities["grant_id"]() == grant

            locked = {"locked": True, "error": "Capy Space is locked"}
            if not current():
                return self._json(locked, 423)
            try:
                if method == "GET":
                    with closing(db()) as c:
                        if u.path == "/api/clips/manager":
                            result = clipstore.page(c, *clipstore.manager_args(qs))
                            result["capture"] = clip_capture_status(cfg, state)
                        elif u.path == "/api/clips":
                            q = qs.get("q", [""])[0].strip()[:300]
                            result = clips_search(c, embedder, q, limit=30 if q else 60)
                        else:
                            image = re.fullmatch(r"/api/clips/([0-9]+)/image", u.path)
                            if not image:
                                return self._json({"error": "Unknown clipboard route."}, 404)
                            cid = clipstore.canonical_id(c, clipstore.number(image[1], 1, 2**63-1))
                            row = c.execute("""SELECT protected FROM clip_payloads JOIN clips USING(id)
                                               WHERE id=? AND kind='image'""", (cid,)).fetchone()
                            if row is None:
                                return self._json({"error": "Clipboard image not found."}, 404)
                            png = decrypt(row[0])
                            if not current():
                                return self._json(locked, 423)
                            return self._send(200, png, "image/png", {"Cross-Origin-Resource-Policy": "same-origin"})
                    return self._json(result) if current() else self._json(locked, 423)

                match = re.fullmatch(r"/api/clips/([0-9]+)/(copy|copy-result|pin|delete|action)", u.path)
                if not match and u.path not in ("/api/clips/clear", "/api/clips/skip-next"):
                    return self._json({"error": "Unknown clipboard route."}, 404)
                cid = clipstore.number(match[1], 1, 2**63-1) if match else None
                op = match[2] if match else u.path.rsplit("/", 1)[1]
                length = int(self.headers.get("Content-Length") or 0)
                max_body = 128 * 1024 if op == "copy-result" else 4096
                if self.headers.get("Transfer-Encoding") or not 0 <= length <= max_body:
                    return self._deny_post(413, b"Invalid clipboard request size", "text/plain")
                if op == "action":
                    self._clip_current = current
                    with closing(db()) as c:
                        return self._post_route(c, u)
                raw = self.rfile.read(length)
                if op in ("pin", "delete", "clear"):
                    if u.query:
                        raise ValueError
                    body = clipstore.command_body(raw)
                else:
                    body = json.loads(raw) if raw else {}
                if not isinstance(body, dict):
                    raise ValueError
                if op == "skip-next":
                    if body:
                        raise ValueError
                    if not current():
                        return self._json(locked, 423)
                    state.skip_next_clip()
                    return self._json({"ok": True})
                if op == "clear" and (set(body) - {"confirm", "keep_pinned"} or body.get("confirm") != "DELETE"
                                      or type(body.get("keep_pinned", False)) is not bool):
                    return self._json({"error": "Confirm DELETE to clear clipboard history."}, 400)
                if op == "pin" and (set(body) != {"pinned"} or type(body["pinned"]) is not bool):
                    raise ValueError
                if op == "copy" and (set(body) - {"plain"} or type(body.get("plain", False)) is not bool):
                    raise ValueError
                if op == "copy-result":
                    text = body.get("text")
                    if (set(body) != {"text"} or not isinstance(text, str) or not text.strip() or "\0" in text
                            or len(text) > clipstore.MAX_TEXT or len(text.encode("utf-16-le")) > 2 * clipstore.MAX_TEXT):
                        raise ValueError
                if op == "delete" and body:
                    raise ValueError
                may_remove = op in ("delete", "clear") or (op == "pin" and not body["pinned"])
                with closing(db()) as c, clipprivacy.writer(c, truncate=may_remove, compact=False):
                    # Serialize against capture, retention, and removal; recheck after any writer wait.
                    c.execute("BEGIN IMMEDIATE")
                    if not current():
                        return self._json(locked, 423)
                    if cid is not None and op not in ("delete", "pin"):
                        cid = clipstore.canonical_id(c, cid)
                    if op == "clear":
                        result = {"deleted": clipstore.clear(c, body.get("keep_pinned", False))}
                    elif op == "delete":
                        if not clipstore.delete(c, cid):
                            raise KeyError(cid)
                        result = {"ok": True}
                    elif op == "pin":
                        key = clipstore.set_pin(c, cid, body["pinned"])
                        result = {"ok": True, "pinned": body["pinned"], "pin_key": key}
                    else:
                        if op == "copy-result":
                            row = c.execute("SELECT kind FROM clips WHERE id=?", (cid,)).fetchone()
                            if row is None:
                                raise KeyError(cid)
                            if row[0] != "text":
                                return self._json({"error": "AI actions require a text clip."}, 400)
                            item = ("text", text, None)
                        else:
                            item = clipstore.entry(c, cid, decrypt)
                            if item is None:
                                raise KeyError(cid)
                        if not current():
                            return self._json(locked, 423)
                        clipboard = _clipboard_module()
                        plain = op == "copy-result" or body.get("plain", False)
                        sequence = clipboard.restore_entry_with_sequence(*item, plain=plain, allowed=current)
                        if not current():
                            return self._json(locked, 423)
                        if type(sequence) is not int or not 0 < sequence <= 0xffffffff:
                            return self._json({"error": "Could not verify the clipboard copy. Try again."}, 503)
                        if op == "copy":
                            c.execute("UPDATE clips SET ts=? WHERE id=?", (time.time(), cid))
                        result = {"ok": True, "sequence": sequence}
                    if may_remove and not clipprivacy._native_fts_erasure():
                        c.execute("INSERT INTO clips_fts(clips_fts) VALUES('optimize')")
                    c.execute("PRAGMA busy_timeout=0")
                    if not current():
                        c.rollback()
                        return self._json(locked, 423)
                    c.commit()
                return self._json(result) if current() else self._json(locked, 423)
            except KeyError:
                return self._json({"error": "Clipboard item not found."}, 404)
            except (ValueError, UnicodeError, RecursionError):
                return self._json({"error": "Invalid clipboard request."}, 400)
            except (OSError, *capydb.errors()):
                return self._json({"error": "Clipboard storage is unavailable."}, 503)

        def _get_route(self, c, u, qs):
            try:
                if u.path == "/api/hub/launch-code":
                    import launchcodes
                    return self._json({"code": launchcodes.mint()})
                if u.path == "/api/activity/follow":
                    return self._json({"games": cfg.get("activity_games") or [], "available": sys.platform == "darwin"})
                if u.path == "/api/context/window":
                    if cfg.get("config_recovery_required"):
                        return self._json({"reason": "Restore Capy’s privacy settings before using a window."})
                    if not CAPTURE_OS or not cfg.get("screen_aware"):
                        return self._json({"reason": "Window context is off. You can enable it in Privacy settings."})
                    if sys.platform == "darwin" and not capture_available():
                        return self._json({"reason": "Allow Screen Recording in Mac privacy settings and reopen Capy.",
                                           "permission": "screen"})
                    grant = LOCK.grant_id(cfg)
                    if grant is None:
                        return self._json({"reason": "Unlock Capy to choose a window.", "locked": True})
                    import screenctx
                    result = screenctx.source_preview(cfg, excluded, grant=grant)
                    if LOCK.grant_id(cfg) != grant:
                        return self._json({"reason": "Unlock Capy to choose a window.", "locked": True})
                    return self._json(result)
                if u.path == "/":
                    cookie = {"Set-Cookie": f"myrecall={token}; HttpOnly; SameSite=Strict; Path=/"}
                    # Keep other fields byte-for-byte. Browsers carry the fragment across the redirect.
                    fields = u.query.split("&")
                    kept = [field for field in fields if urllib.parse.unquote_plus(field.partition("=")[0]) not in ("t", "c")]
                    if len(kept) != len(fields):
                        query = "&".join(kept)
                        location = "/?" + query if query else "/"
                        return self._send(303, b"", extra={**cookie, "Location": location})
                    body = (WEB_DIR / "index.html").read_bytes()
                    return self._send(200, body, "text/html; charset=utf-8",
                                      {**cookie,
                                       "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; "
                                       "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; "
                                       "base-uri 'none'; frame-ancestors 'none'"})
                if u.path == "/api/power":  # power modes + live battery numbers
                    import powermodes
                    return self._json(powermodes.describe() | {"npu_running": (_llm_power[0] or "").rstrip("?") or None,
                                                               "engine": _llm_engine[0]})
                if u.path == "/api/briefing":  # the morning briefing (yesterday + reminders only while unlocked)
                    import briefing
                    return self._json(briefing.build(cfg, briefing_ctx(cfg), intro=qs.get("intro", ["1"])[0] == "1"))
                if u.path == "/api/memory":  # Capy's memory (locked with the rest of your personal data)
                    import capymem
                    return self._json(capymem.public())
                if u.path == "/api/sim/status":  # self-improvement: harness version, rounds, the SIM record, your reports
                    import sim
                    result = sim.status(cfg, {"locked": lambda: LOCK.locked(cfg)})
                    if LOCK.locked(cfg) or result.get("locked"):
                        return self._json({"locked": True, "error": "Capy Space is locked"}, 423)
                    return self._json(result)
                if u.path == "/api/web/live":  # live score cards refresh themselves with this
                    import websearch
                    qs = urllib.parse.parse_qs(u.query)
                    ids = [x for x in (qs.get("ids", [""])[0]).split(",") if x][:20]
                    try:
                        return self._json({"games": websearch.live_games(qs.get("league", [""])[0], ids)})
                    except Exception as e:
                        return self._json({"error": str(e)}, 502)
                if u.path == "/api/web/img":  # team logos, fetched once and kept locally (the page never talks to ESPN)
                    import hashlib
                    src = urllib.parse.parse_qs(u.query).get("u", [""])[0]
                    if urllib.parse.urlparse(src).netloc not in ("a.espncdn.com", "secure.espncdn.com") or not src.startswith("https://"):
                        return self._send(404, b"", "text/plain")
                    p = DATA / "webimg" / (hashlib.sha256(src.encode()).hexdigest()[:24] + ".png")
                    if not p.exists():
                        import websearch
                        r = websearch._S.get(src, timeout=5)
                        if r.status_code != 200 or not r.headers.get("Content-Type", "").startswith("image/"):
                            return self._send(404, b"", "text/plain")
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(r.content[:400_000])
                    return self._send(200, p.read_bytes(), "image/png", {"Cache-Control": "max-age=604800"})
                if u.path == "/api/shield/status":
                    return self._json(shieldpolicy.status())
                if u.path == "/api/captions/state" and sys.platform == "darwin":
                    return self._json(mac_captions(cfg).state())
                if u.path == "/api/status":
                    with closing(db()) as history:
                        n, oldest, newest, pending = historydb.rows(history, "stats")[0]
                    size = frame_storage_bytes(FRAMES)
                    ui_version = int(max(f.stat().st_mtime for f in WEB_DIR.glob("*")))
                    _, _, transparency_enabled = windows_appearance()
                    return self._json({**screen_history_status(cfg, state, newest), "frames": n, "oldest": oldest, "newest": newest,
                                       "startup_fingerprint": STARTUP_FINGERPRINT, "native_files_at_startup": STARTUP_NATIVE_FILES,
                                       "policy_fingerprint": policy_fingerprint(cfg),
                                       "ui_version": ui_version, "platform": capyplatform.current().name, "meeting": meetings.REC.status(), "power": power.describe(cfg),
                                       "quiet": quiet(cfg), "dnd": bool(cfg.get("dnd")), "theme": cfg.get("theme", "auto"),
                                       "transparency_reduced": not transparency_enabled, "hub_style": cfg.get("hub_style", "overlay"),
                                       "selfcheck": selfcheck_summary(), "nudges": list(__import__("briefing").NUDGES),
                                       "lock": LOCK.status(cfg), "shield": shieldpolicy.status(),
                                       "pending_embeddings": pending, "disk_mb": round(size / 1e6, 1),
                                       "review_model_available": review_model_available(),
                                       "last_capture": state.last_capture, "skip_reason": state.last_skip_reason,
                                       "retention_days": cfg["retention_days"],
                                       "llm_running": _port_open(urllib.parse.urlparse(cfg["llm_url"]).port or 80)})
                if u.path == "/api/timeline":
                    try:
                        before = float(qs.get("before", [time.time() + 1])[0])
                        limit = max(0, min(int(qs.get("limit", [60])[0]), 200))
                        before_id = int(qs["before_id"][0]) if "before_id" in qs else None
                        if not math.isfinite(before) or before_id is not None and not 0 <= before_id < 2**63:
                            raise ValueError
                    except (ValueError, OverflowError):
                        return self._json({"error": "Invalid timeline cursor."}, 400)
                    app = qs.get("app", [""])[0][:120]
                    days = qs.get("days", ["0"])[0]
                    if days not in ("0", "1", "7", "30"):
                        return self._json({"error": "Choose a valid history period."}, 400)
                    if app or days != "0":
                        args = [before, time.time() - int(days) * 86400 if days != "0" else 0, app, app, limit]
                        return self._json([dict(row) for row in c.execute(
                            "SELECT id,ts,app,title FROM frames WHERE ts < ? AND ts >= ? AND (?='' OR app=? COLLATE NOCASE) "
                            "ORDER BY ts DESC,id DESC LIMIT ?", args)])
                    return self._json(historydb.timeline(c, before, limit, before_id))
                if u.path == "/api/history/apps":
                    # App names seen in the last 30 days, most recent first, for the per-app rule picker.
                    return self._json([row[0] for row in c.execute(
                        "SELECT app FROM frames WHERE ts >= ? AND app != '' GROUP BY app COLLATE NOCASE "
                        "ORDER BY MAX(ts) DESC LIMIT 40", [time.time() - 30 * 86400])])
                if u.path == "/api/search":
                    q = qs.get("q", [""])[0].strip()
                    since = qs.get("since", [None])[0]
                    return self._json(search(c, embedder, q, since=float(since) if since else None) if q else [])
                m = re.fullmatch(r"/api/frame/(\d+)", u.path)
                if m:
                    fid = int(m.group(1))
                    r = historydb.detail(c, fid) if fid < 2**63 else None
                    return self._json(r) if r else self._json({"error": "not found"}, 404)
                m = re.fullmatch(r"/img/(\d+)(_t)?", u.path)
                if m:
                    fid = int(m.group(1))
                    identity = historydb.identity(c, fid) if fid < 2**63 else None
                    if identity is None:
                        return self._send(404, b"", "text/plain")
                    if "captured_at" in qs:
                        try:
                            matches = len(qs["captured_at"]) == 1 and float(qs["captured_at"][0]) == identity[0]
                        except (ValueError, OverflowError):
                            matches = False
                        if not matches:
                            return self._send(409, b"", "text/plain")
                    try:
                        image = historydb.raster(FRAMES, identity[1], decrypt, thumbnail=bool(m.group(2)))
                    except FileNotFoundError:
                        return self._send(404, b"", "text/plain")
                    except historydb.UnsafeFramePath:
                        return self._send(409, b"", "text/plain")
                    if historydb.identity(c, fid) != identity:
                        return self._send(409, b"", "text/plain")
                    return self._send(200, image, "image/webp")
                if u.path == "/api/files":
                    q = qs.get("q", [""])[0].strip()
                    return self._json(files_search(embedder, q) if q else {"files": [], "images": []})
                if u.path == "/api/files/passages":  # Ask my files, step 1: the sources (shown while the answer streams)
                    q = qs.get("q", [""])[0].strip()[:500]
                    grant = utilities["grant_id"]()
                    if grant is None:
                        return self._json({"locked": True}, 423)
                    ps = files_passages(embedder, q) if q else []
                    if utilities["grant_id"]() != grant:
                        return self._json({"locked": True}, 423)
                    receipt = secrets.token_urlsafe(18)
                    with _passage_lock:
                        _PASSAGES[receipt] = (q, grant, ps)
                        while len(_PASSAGES) > 20:
                            _PASSAGES.pop(next(iter(_PASSAGES)))
                    return self._json({"passages": ps, "receipt": receipt})
                if u.path == "/api/life/sources":  # Ask my life, step 1: numbered sources from everything
                    q = qs.get("q", [""])[0].strip()[:500]
                    grant = utilities["grant_id"]()
                    if grant is None:
                        return self._json({"locked": True}, 423)
                    src = life_sources(c, embedder, q) if q else []
                    if utilities["grant_id"]() != grant:
                        return self._json({"locked": True}, 423)
                    cache_life_sources(q, grant, src)
                    return self._json({"sources": src})
                if u.path == "/api/rewind":  # compact index of every snapshot + markers, for the time-travel view
                    frames = historydb.rows(c, "rewind")
                    clipsr = clipstore.timeline(c)
                    mts = [{"id": m["id"], "start": m["started"], "end": m["started"] + (m.get("duration") or 0),
                            "title": m.get("title") or "Meeting"} for m in meetings.all_meetings()]
                    return self._json({"frames": frames,
                                       "clips": [[r["id"], round(r["ts"], 1), r["app"]] for r in clipsr], "meetings": mts})
                if u.path == "/api/files/similar":  # right-click "Find similar files"
                    return self._json(files_similar(embedder, qs.get("path", [""])[0]))
                if u.path == "/api/files/status":
                    p = DATA / "fileindex_status.json"
                    return self._json(json.loads(p.read_text()) if p.exists() else {"state": "not started"})
                if u.path == "/api/settings/search":
                    import settings_agent
                    return self._json(settings_agent.search(cfg, qs.get("q", [""])[0][:300]))
                if u.path == "/api/settings/state":
                    import settings_agent
                    return self._json(settings_agent.state())
                if u.path == "/api/health":
                    return self._json(health(cfg))
                if u.path == "/api/backup/status":
                    import backup
                    folder = Path(cfg.get("backup_folder") or backup.default_folder())
                    shieldpolicy.require_local_path(folder)
                    return self._json({"job": {k: v for k, v in backup.JOB.items()}, "folder": str(folder),
                                       "backups": backup.list_backups(folder)})
                if u.path == "/api/selfcheck":
                    return self._json({"last": SELFCHECK.last, "models": SELFCHECK.models, "running": SELFCHECK.running})
                if u.path == "/api/agent/status":
                    import agent
                    return self._json(agent_status(cfg, agent.CURRENT))
                if u.path == "/api/convo/status":
                    import convo
                    return self._json(conversation_status(cfg, {**convo.CONVO.status(), "deep_available": deep_available(), "wake": WAKE.last}))
                if u.path == "/api/voice/status":
                    from voice import VOICE
                    return self._json(VOICE.status())
                if u.path == "/api/hub/inbox":
                    msgs = [m for m in HUB_INBOX if time.time() - m["t"] < 60]
                    HUB_INBOX.clear()
                    return self._json(msgs)
                if u.path == "/api/prefs/all":
                    return self._json(get_prefs(cfg))
                if u.path == "/api/hub/prefs" and sys.platform == "darwin":
                    return self._json({**mac_hotkey_report(cfg), "briefing_auto": cfg.get("briefing_auto", True)})
                if u.path == "/api/hub/prefs":
                    return self._json({**hotkey_report(cfg), "briefing_auto": cfg.get("briefing_auto", True),
                                       "helpers": {n: bool(p.poll() is None) for n, p in HELPERS.items()}})
                if u.path.startswith("/api/meetings"):
                    R = meetings.REC
                    if u.path == "/api/meetings":
                        q = qs.get("q", [""])[0].strip()
                        rows = meetings.search(q) if q else [meetings.summary_row(m) for m in meetings.all_meetings()]
                        for r in rows:
                            r["phase"] = R.processing.get(r["id"])
                        return self._json(rows)
                    if u.path == "/api/meetings/status":
                        return self._json(R.status())
                    if u.path == "/api/meetings/inputs":
                        return self._json(meetings.input_devices())
                    if u.path == "/api/meetings/live":
                        return self._json(R.live(int(qs.get("since", [0])[0])))
                    m = re.fullmatch(r"/api/meetings/([0-9a-f]{12})(\.md)?", u.path)
                    if m:
                        try:
                            mt = meetings.load(m.group(1))
                        except (FileNotFoundError, ValueError):
                            return self._json({"error": "meeting not found"}, 404)
                        if m.group(2):
                            name = re.sub(r"[^\w\- ]+", "", mt.get("title") or "meeting").strip()[:60] or "meeting"
                            return self._send(200, meetings.to_markdown(mt).encode("utf-8"), "text/markdown; charset=utf-8",
                                              {"Content-Disposition": f'attachment; filename="{name}.md"'})
                        return self._json({**mt, "phase": R.processing.get(mt["id"])})
                if u.path.startswith("/api/create"):
                    import imagegen
                    if u.path == "/api/create/info":
                        return self._json(imagegen.capabilities())
                    if u.path == "/api/create/recent":
                        return self._json(imagegen.recent())
                    if u.path == "/api/create/queue":
                        return self._json(imagegen.active_jobs())
                    m = re.fullmatch(r"/api/create/job/([0-9a-f]{12})", u.path)
                    if m:
                        j = imagegen.JOBS.get(m.group(1))
                        return self._json(imagegen.public(j) if j else {"error": "unknown job"}, 200 if j else 404)
                    m = re.fullmatch(r"/api/create/img/([\w.\-]+\.png)", u.path)
                    if m and (imagegen.OUT_DIR / m.group(1)).is_file():
                        path = imagegen.OUT_DIR / m.group(1)
                        if qs.get("clean") == ["1"]:
                            return self._send(200, imagegen.clean_png(path), "image/png",
                                              {"Content-Disposition": 'attachment; filename="capy-image.png"'})
                        return self._send(200, path.read_bytes(), "image/png")
                    return self._send(404, b"not found", "text/plain")
                m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/state", u.path)
                if m:
                    session = EDITS.get(m.group(1))
                    if not session:
                        return self._json({"error": "Photo session expired."}, 404)
                    with session.lock:
                        edit_state = session.state()
                    return self._json(edit_state)
                m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/upscale-progress", u.path)
                if m:
                    session = EDITS.get(m.group(1))
                    status = session.upscale_progress if session else None
                    return self._json({"version": status[0], "fraction": status[1]} if status else {})
                m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/(image|original)\.png", u.path)
                if m:
                    s = EDITS.get(m.group(1))
                    if not s:
                        return self._send(404, b"expired", "text/plain")
                    if m.group(2) == "original":
                        image = s.original
                    else:
                        with s.lock:
                            if "version" in qs and qs["version"] != [str(s.version)]:
                                return self._send(409, b"This photo revision has changed.", "text/plain")
                            image = s.current
                    return self._send(200, _png(image), "image/png")
                m = re.fullmatch(r"/api/upscale/([0-9a-f]{16})\.png", u.path)
                if m:
                    b = _upscaled.get(m.group(1))
                    return self._send(200, b, "image/png") if b else self._send(404, b"expired", "text/plain")
                m = re.fullmatch(r"/api/files/raw/(\d+)", u.path)
                if m:  # original bytes of an indexed image (for the upscaler)
                    fc = files_db()
                    try:
                        r = fc.execute("SELECT path FROM files WHERE id=? AND kind='image'", (int(m.group(1)),)).fetchone()
                    finally:
                        fc.close()
                    if r:
                        shieldpolicy.require_local_path(r["path"])
                    if not r or not os.path.exists(r["path"]):
                        return self._send(404, b"", "text/plain")
                    return self._send(200, Path(r["path"]).read_bytes(), "application/octet-stream",
                                      {"X-File-Name": urllib.parse.quote(Path(r["path"]).name)})
                m = re.fullmatch(r"/api/files/thumb/(\d+)", u.path)
                if m:
                    b = file_thumb(int(m.group(1)))
                    return self._send(200, b, "image/webp") if b else self._send(404, b"", "text/plain")
                if u.path in ("/liquid.css", "/tools-workspace.css", "/plugins-workspace.css", "/settings-workspace.css", "/clipboard-workspace.css", "/workspace.css", "/navigation.css", "/theme.css"):
                    return self._send(200, (WEB_DIR / u.path[1:]).read_bytes(), "text/css; charset=utf-8")
                if u.path in ("/app.js", "/settings.js", "/hub.js", "/meetings.js", "/ui.js", "/features.js", "/toolsview.js", "/devicechecks.js") or u.path in capyutilities.ASSETS:
                    return self._send(200, (WEB_DIR / u.path[1:]).read_bytes(), "text/javascript; charset=utf-8")
                if u.path in ("/icon-192.png", "/favicon-32.png", "/favicon.ico"):
                    p = WEB_DIR / ("favicon-32.png" if u.path == "/favicon.ico" else u.path[1:])
                    return self._send(200, p.read_bytes(), "image/png")
                return self._send(404, b"not found", "text/plain")
            except PermissionError:
                return self._json({"error": "This operation was denied. Check Shield and local file access."}, 403)
            except Exception as e:
                log.exception("GET %s", u.path)
                return self._json({"error": str(e)}, 500)

        def _deny_post(self, code, body, content_type):
            # Return the denial before draining. Winsock can otherwise reset the
            # connection with the error response still in flight if a POST body follows.
            self.close_connection = True
            self._send(code, body, content_type, {"Connection": "close"})
            connection = getattr(self, "connection", None)
            if connection is None:
                return
            try:
                connection.shutdown(socket.SHUT_WR)
                remaining = min(65536, int(self.headers.get("Content-Length", 0)))
                deadline = time.monotonic() + 0.25
                while remaining > 0:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0:
                        break
                    connection.settimeout(timeout)
                    block = self.rfile.read1(min(8192, remaining))
                    if not block:
                        break
                    remaining -= len(block)
            except (OSError, ValueError):
                pass

        def _post(self):
            u = urllib.parse.urlparse(self.path)
            if not self._authorized({}):
                return self._deny_post(403, b"Forbidden", "text/plain")
            if self.headers.get("X-MyRecall") != "1":
                return self._deny_post(403, b"Missing header", "text/plain")  # CSRF guard
            if (LOCKED_PATHS.match(u.path) or LOCKED_EXTRA.match(u.path) or u.path in ("/api/attachments/ask", "/api/files/answer", "/api/open-source-link", "/api/clips/skip-next")
                    or u.path.startswith("/api/utilities/") or u.path in ("/api/active-overlay/ask", "/api/active-overlay/act")) and LOCK.locked(cfg):
                return self._deny_post(423, b'{"locked":true,"error":"Capy Space is locked"}', "application/json")
            with foreground.http_request("POST", u.path):
                if u.path.startswith("/api/clips/"):
                    return self._clipboard("POST", u, {})
                return self._post_route(None, u)

        def _post_route(self, c, u):
            if u.path.startswith("/api/device-checks/"):
                if not utilities["unlocked"]():
                    return self._deny_post(423, b'{"state":"locked"}', "application/json")
                origin = self.headers.get("Origin")
                if origin is not None and origin != "http://" + self.headers.get("Host", ""):
                    return self._deny_post(403, b'{"state":"invalid"}', "application/json")
                return devicechecks.handle_post(self, u.path.removeprefix("/api/device-checks/"), device_checks)
            if u.path.startswith("/api/utilities/"):
                return capyutilities.handle(self, u.path, utilities)
            if u.path == "/api/unlock":  # shows the Windows Hello prompt and waits for it
                return self._json(LOCK.unlock(cfg))
            if u.path == "/api/lock":
                LOCK.lock()
                if selections:
                    selections.discard()
                __import__("screenctx").revoke_sources()
                return self._json({"locked": LOCK.required(cfg)})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.close_connection = True
                return self._json({"error": "Invalid content length."}, 400)
            if n < 0 or self.headers.get("Transfer-Encoding"):
                return self._deny_post(400, b'{"error":"Expected a fixed content length."}', "application/json")
            if u.path == "/api/chat-archive":
                if self.headers.get_content_type() != "application/json" or not 0 < n <= chatarchive.MAX_REQUEST:
                    return self._deny_post(413, b'{"error":"Choose a smaller conversation."}', "application/json")
                try:
                    action = json.loads(self.rfile.read(n))
                    if not isinstance(action, dict):
                        raise ValueError()
                except (UnicodeError, ValueError, RecursionError):
                    return self._json({"error": "Invalid saved chat request."}, 400)
                return self._archive(None, action)
            if u.path == "/api/workspaces":
                if not 0 < n <= 4096 or self.headers.get_content_type() != "application/json":
                    return self._deny_post(400, b'{"error":"Invalid workspace request."}', "application/json")
                try:
                    body = json.loads(self.rfile.read(n))
                except (ValueError, UnicodeError, RecursionError):
                    body = None
                return self._workspaces(body) if isinstance(body, dict) else self._json({"error": "Invalid workspace request."}, 400)
            if u.path in ("/api/native/selection", "/api/attachments/discard-selection"):
                native = u.path.startswith("/api/native/")
                if not selections or (native and not self._native_shell()):
                    return self._deny_post(403, b'{"error":"Use the macOS app."}', "application/json")
                if self.headers.get_content_type() != "application/json" or not 0 < n <= (100_000 if native else 100):
                    return self._deny_post(413, b'{"error":"Selection size is outside the limit."}', "application/json")
                try:
                    body = json.loads(self.rfile.read(n))
                    if native:
                        before = utilities["grant_id"]()
                        if not before:
                            return self._json({"error": "Unlock Capy, then use Services again."}, 423)
                        receipt = selections.add(body, before)
                        if utilities["grant_id"]() != before:
                            selections.discard(receipt["id"])
                            return self._json({"error": "Unlock Capy, then use Services again."}, 423)
                        return self._json(receipt)
                    selection_id = body.get("id") if isinstance(body, dict) else None
                    if not isinstance(selection_id, str) or not re.fullmatch(r"[0-9a-f]{32}", selection_id):
                        raise ValueError()
                    selections.discard(selection_id)
                    return self._json({"ok": True})
                except (OSError, ValueError, RecursionError):
                    return self._json({"error": "Choose supported text or up to four local files under 8 MB each."}, 400)
            if u.path in ("/api/attachments/ask", "/api/attachments/compare"):
                return attachments.handle_post(self, n, grant_id=utilities["grant_id"], data=DATA, frames=FRAMES, compare=u.path.endswith("/compare"),
                    selections=selections, history=db, decrypt=decrypt, chat=lambda messages, current: trustedlocal.chat(
                        cfg, ROOT, ensure_llm, lambda: _llm_proc, current, messages, max_tokens=600))
            frame_question = re.fullmatch(r"/api/frame/([0-9]{1,19})/question", u.path)
            if frame_question:
                if self.headers.get_content_type() != "application/json":
                    return self._deny_post(415, b'{"error":"Expected JSON."}', "application/json")
                if self.headers.get("Transfer-Encoding") or not 0 < n <= 16384:
                    return self._deny_post(413, b'{"error":"Question size is outside the allowed range."}', "application/json")
                try:
                    request = json.loads(self.rfile.read(n))
                except (UnicodeError, ValueError, RecursionError):
                    return self._json({"error": "Invalid question."}, 400)
                fid = int(frame_question[1])
                if fid > (1 << 63) - 1:
                    return self._json({"error": "Snapshot not found."}, 404)
                if not moment.SLOT.acquire(blocking=False):
                    return self._json({"error": "Capy is answering another snapshot question. Try again shortly."}, 429)
                try:
                    with historydb.grant(utilities["grant_id"]), closing(db()) as history:
                        result = moment.answer(history, fid, request, grant_id=utilities["grant_id"],
                            load_image=lambda path: moment.snapshot_image(FRAMES, path, decrypt),
                            chat=lambda messages, current: trustedlocal.chat(cfg, ROOT, ensure_llm, lambda: _llm_proc,
                                                                           current, messages, 300,
                                                                           response_schema=moment.REPLY_SCHEMA))
                        return self._json(result)
                except (moment.MomentLocked, historydb.Locked):
                    return self._json({"locked": True, "error": "Unlock History and ask again."}, 423)
                except moment.MomentGone:
                    return self._json({"error": "This snapshot is no longer available."}, 404)
                except moment.MomentChanged:
                    return self._json({"error": "This moment changed. Select the snapshot again."}, 409)
                except moment.InvalidQuestion:
                    return self._json({"error": "Enter a question of up to 1,800 characters for this snapshot."}, 400)
                except (ValueError, OSError, RuntimeError, KeyError, IndexError, TypeError, *capydb.errors(), http.client.HTTPException):
                    return self._json({"error": "The saved evidence or Capy’s local model is unavailable."}, 503)
                finally:
                    moment.SLOT.release()
            if u.path.startswith("/api/active-overlay/"):
                if not 0 <= n <= 16384:
                    return self._deny_post(413, b"Request too large", "text/plain")
                try:
                    request = json.loads(self.rfile.read(n) if n else b"{}")
                    if not isinstance(request, dict):
                        raise ValueError("Expected a JSON object.")
                    response, code = active_overlay_request(u.path.removeprefix("/api/active-overlay/"), request, cfg, embedder, stop, utilities["grant_id"])
                    return self._json(response, code)
                except (ValueError, UnicodeError):
                    return self._json({"error": "Invalid companion request."}, 400)
                except PermissionError:
                    return self._json({"error": "This window is private or no longer available."}, 403)
                except Exception:
                    return self._json({"error": "The companion could not complete this request."}, 503)
            if u.path.startswith("/api/edit"):  # photo editor: raw image / mask bytes or small JSON
                if n > 80_000_000:
                    return self._json({"error": "file too large"}, 400)
                raw = self.rfile.read(n) if n else b""
                qs = urllib.parse.parse_qs(u.query)
                try:
                    if u.path == "/api/edit/load":
                        try:
                            with Image.open(io.BytesIO(raw)) as im:
                                sess = EditSession(im, urllib.parse.unquote(qs.get("name", ["image"])[0]))
                        except OSError as exc:
                            raise ValueError("This image is unreadable or incomplete. Choose another copy.") from exc
                        sid = secrets.token_hex(8)
                        with _edit_sessions_lock:
                            if len(EDITS) >= 5:
                                for key, old in sorted(EDITS.items(), key=lambda item: item[1].touched):
                                    if old.lock.acquire(blocking=False):
                                        try:
                                            del EDITS[key]
                                        finally:
                                            old.lock.release()
                                        break
                                else:
                                    raise ValueError("All photo editors are busy. Try again when an edit finishes.")
                            EDITS[sid] = sess
                        result = {"id": sid, **sess.state()}
                        import imagegen
                        import photoedit
                        import upscale
                        result["actions"] = photoedit.available_actions()
                        engines = imagegen.engines()
                        if engines["best"] or engines["light"]:
                            result["actions"].append("restyle")
                        result["upscale_modes"] = upscale.available_modes()
                        return self._json(result)
                    m = re.fullmatch(r"/api/edit/([0-9a-f]{16})/(select|erase|removebg|blur|undo|reset|restore|restyle|adopt|upscale)", u.path)
                    if m:
                        return self._json(edit_action(m.group(1), m.group(2), raw, qs))
                    return self._send(404, b"not found", "text/plain")
                except (UnidentifiedImageError, Image.DecompressionBombError):
                    return self._json({"error": "Choose a readable image within the supported size."}, 400)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                except Exception as e:
                    log.exception("edit")
                    return self._json({"error": str(e)}, 500)
            if u.path == "/api/upscale":  # raw image bytes, not JSON
                if not 0 < n <= 60_000_000:
                    return self._json({"error": "image must be under 60 MB"}, 400)
                raw = self.rfile.read(n)
                qs = urllib.parse.parse_qs(u.query)
                try:
                    return self._json(do_upscale(raw, 2 if qs.get("scale", ["4"])[0] == "2" else 4,
                                                 "fast" if qs.get("mode", [""])[0] == "fast" else "quality"))
                except (UnidentifiedImageError, Image.DecompressionBombError):
                    return self._json({"error": "Choose a readable image within the supported size."}, 400)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                except Exception as e:
                    log.exception("upscale")
                    return self._json({"error": str(e)}, 500)
            if n > MAX_JSON_REQUEST:
                return self._deny_post(413, b'{"error":"Request body is too large."}', "application/json")
            try:
                body = json.loads(self.rfile.read(n)) if n else {}
                if not isinstance(body, dict):
                    raise ValueError("Expected an object")
            except (UnicodeError, ValueError, RecursionError):
                return self._json({"error": "Expected a valid JSON object."}, 400)
            try:
                if u.path == "/api/open-source-link":
                    url = body.get("url")
                    if (set(body) != {"url"} or type(url) is not str or len(url) > 4096
                            or re.search(r"[\x00-\x20\\\x7f]", url)):
                        return self._json({"error": "Invalid source link."}, 400)
                    link = urllib.parse.urlsplit(url)
                    if link.scheme not in ("http", "https") or not link.hostname or link.username is not None or link.password is not None:
                        return self._json({"error": "Unsupported source link."}, 400)
                    if shieldpolicy.enabled():
                        return self._json({"error": "Shield blocks opening this external source while protection is on."}, 403)
                    with shieldpolicy.unprotected_operation():
                        capyplatform.open_path(url)
                    return self._json({"ok": True})
                if u.path == "/api/pause":
                    state.set("paused", True)
                    return self._json({"paused": True})
                if u.path == "/api/resume":
                    if cfg.get("config_recovery_required"):
                        return self._json({"error": "Restore your Capy settings and restart before resuming history."}, 409)
                    if sys.platform == "darwin" and not capture_available():
                        return self._json({"error": "Allow Screen Recording in Mac privacy settings first."}, 409)
                    state.set("paused", False)
                    return self._json({"paused": False})
                if u.path == "/api/ask":
                    try:
                        with historydb.grant(utilities["grant_id"]), closing(db()) as history:
                            return self._json(ask(history, cfg, embedder, str(body.get("q", ""))[:500]))
                    except historydb.Locked:
                        return self._json({"locked": True}, 423)
                m_clip = re.fullmatch(r"/api/clips/([0-9]+)/action", u.path)
                if m_clip or u.path == "/api/life/answer":
                    if m_clip:
                        if not self._clip_current():
                            return self._json({"locked": True}, 423)
                        cid = clipstore.canonical_id(c, int(m_clip[1]))
                        row = c.execute("SELECT text FROM clips WHERE id=? AND kind='text'", (cid,)).fetchone()
                        act = str(body.get("action", ""))
                        if not row or act not in CLIP_ACTIONS:
                            return self._json({"error": "unknown clip or action"}, 400)
                        instr = CLIP_ACTIONS[act].format(lang=str(body.get("lang") or "English")[:30])
                        system, msgs = ("You transform text the user copied. Follow the instruction exactly.",
                                        [{"role": "user", "content": f"{instr}\n\n---\n{row['text']}"}])
                    else:
                        q = str(body.get("q", "")).strip()[:500]
                        grant = utilities["grant_id"]()
                        if grant is None:
                            return self._json({"locked": True}, 423)
                        with historydb.grant(utilities["grant_id"], expected=grant), closing(db()) as history:
                            src = cached_life_sources(history, q, grant)
                            if src is None:
                                src = life_sources(history, embedder, q)
                        if not src:
                            system, msgs = None, None
                        else:
                            system, msgs = life_prompt(q, src), [{"role": "user", "content": q}]
                    current = self._clip_current if m_clip else lambda: utilities["grant_id"]() == grant
                    if not current():
                        return self._json({"locked": True}, 423)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()

                    def write(t):
                        if not current():
                            raise PermissionError("Clipboard session ended.")
                        self.wfile.write(t.encode("utf-8"))
                        self.wfile.flush()
                    if msgs is None:
                        write("I couldn't find anything about that in your screen history, files, meetings or clipboard.")
                        return
                    try:
                        stream_chat(cfg, msgs, write, system=system, limit=24000)
                    except PermissionError:
                        return
                    except Exception as e:
                        write(f"\n[error: {e}]")
                    return
                if u.path == "/api/tts":  # natural voice: a WAV of the text (the hub plays it)
                    import tts
                    if not tts.available():
                        return self._json({"error": "natural voice not installed"}, 404)
                    wav = tts.wav_bytes(str(body.get("text", ""))[:600], str(body.get("voice") or cfg.get("voice_name") or "af_heart"))
                    return self._send(200, wav, "audio/wav")
                if u.path.startswith("/api/agent/"):
                    import agent
                    if u.path == "/api/agent/start":
                        task = str(body.get("task", "")).strip()
                        if not task:
                            return self._json({"error": "describe the task"}, 400)
                        run = start_agent(task, cfg, embedder, bool(body.get("careful")))
                        return self._json(agent_status(cfg, run))
                    run = agent.CURRENT
                    if run is None or run.public().get("outcome"):
                        return self._json({"error": "no active task"}, 409)
                    if u.path == "/api/agent/decide":
                        decision = body.get("decision_id")
                        if not isinstance(decision, str) or not decision or type(body.get("approve")) is not bool:
                            return self._json({"error": "decision_id and a boolean approve are required"}, 400)
                        if body.get("run_id", run.run_id) != run.run_id:
                            return self._json({"error": "stale task"}, 409)
                        if body["approve"] and LOCK.locked(cfg):
                            return self._json({"error": "Capy Space is locked"}, 423)
                        if not run.decide(body["approve"], str(body.get("answer") or "")[:500] or None, decision_id=decision):
                            return self._json({"error": "decision is no longer pending"}, 409)
                    elif u.path == "/api/agent/stop":
                        if body.get("run_id") != run.run_id:
                            return self._json({"error": "stop requires the displayed run_id"}, 409)
                        run.stop()
                    else:
                        return self._json({"error": "unknown agent action"}, 404)
                    return self._json(agent_status(cfg, run))
                if u.path == "/api/hub/dock":  # compact side panel <-> full window
                    import hubwin
                    try:
                        return self._json({"mode": hubwin.toggle_dock()})
                    except LookupError:
                        return self._json({"error": "open Capy Space's own window first"}, 404)
                if u.path == "/api/hub/popout":  # overlay -> the classic window, for long jobs beside other apps
                    import hubwin
                    view = body.get("view") if body.get("view") in ("home", "tools", "prefs", "meetings", "files", *capyutilities.VIEW_IDS) else "home"
                    hubwin.overlay_cmd("hide")
                    threading.Thread(target=hubwin.open_window, args=(cfg, view), daemon=True).start()
                    return self._json({"ok": True})
                if u.path == "/api/report":  # "Report a problem": your words + recent logs, saved locally only
                    d = DATA / "reports"
                    d.mkdir(exist_ok=True)
                    p = d / f"report-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}.md"
                    parts = [f"# Capy Space problem report\n\n{datetime.now():%A %B %d %Y %H:%M}\n\n## What happened\n\n{str(body.get('text', ''))[:4000]}\n",
                             f"## Where\n\npage: {str(body.get('page', ''))[:80]}\n",
                             "## Health\n\n```json\n" + json.dumps(health(cfg), indent=1)[:4000] + "\n```\n",
                             "## Self-check\n\n```json\n" + json.dumps((SELFCHECK.last or {}).get("summary"), indent=1) + "\n```\n"]
                    for name in ("myrecall.log", "clicktodo.log", "fileindex.log", "tray.log", "deepthink.log", "captions.log"):
                        f = DATA / name
                        if f.exists():
                            tail = log_tail(f, 120)
                            parts.append(f"## {name} (last {len(tail)} lines)\n\n```\n" + "\n".join(l[:300] for l in tail) + "\n```\n")
                    p.write_text("\n".join(parts), encoding="utf-8")
                    return self._json({"saved": str(p)})
                if u.path in ("/api/convo/start", "/api/convo/stop"):
                    import convo
                    import tts
                    tts.speaker().voice = cfg.get("voice_name") or "af_heart"
                    status = convo.CONVO.start() if u.path.endswith("start") else convo.CONVO.stop()
                    return self._json(conversation_status(cfg, status))
                if u.path == "/api/quick":  # mini bar / right-click: one question -> one streamed plain-text answer
                    q = str(body.get("q", "")).strip()[:1000]
                    fpath = str(body.get("file") or "")
                    image = body.get("image") if str(body.get("image") or "").startswith("data:image/") else None
                    prev = body.get("previous_turn")
                    deep = bool(body.get("deep")) or bool(DEEP_WORDS.search(q))
                    events = body.get("events") is True
                    kind = "file" if fpath else "vision" if image else quick_route(q, prev, cfg.get("web_auto", True))
                    if kind in ("file", "files", "recall", "meeting") and LOCK.locked(cfg):
                        return self._json({"locked": True, "kind": kind}, 423)
                    recall_grant = utilities["grant_id"]() if kind == "recall" else None
                    if kind == "recall" and not recall_grant:
                        return self._json({"locked": True, "kind": kind}, 423)
                    extra = {}
                    if kind == "settings":
                        import settings_agent
                        top = (settings_agent.search(cfg, q) or [{}])[0]
                        extra = {"title": top.get("title"), "uri": top.get("uri")}
                    self.send_response(200)
                    self.send_header("Content-Type", ("application/x-ndjson" if events else "text/plain") + "; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Kind", kind)
                    self.send_header("X-Extra", json.dumps(extra))
                    self.end_headers()

                    def emit(event):
                        if events:
                            self.wfile.write((json.dumps(event) + "\n").encode("utf-8"))
                            self.wfile.flush()

                    def write(t):
                        if events:
                            emit({"t": t})
                        else:
                            self.wfile.write(t.encode("utf-8"))
                            self.wfile.flush()

                    def answer(*args, **kwargs):
                        work = stream_chat(*args, deep=deep, **kwargs)
                        if work:
                            emit({"model_work": work})

                    try:
                        if kind == "file":
                            text, img = file_context(fpath)
                            name = Path(fpath).name
                            sysmsg = (f"You help with the user's file '{name}'. Answer from its contents only; quote figures, "
                                      "dates and names exactly; say so if the answer isn't in it. Be concise.")
                            content = ([{"type": "text", "text": q}, {"type": "image_url", "image_url": {"url": img}}] if img
                                       else f"File: {name}\n\n{text}\n\nRequest: {q}")
                            if img:
                                answer(cfg, [{"role": "user", "content": content}], write, system=sysmsg, limit=20000)
                            else:
                                result = file_answer(cfg, q, [{"name": name, "text": text}], deep)
                                emit({"grounding": {k: result[k] for k in ("outcome", "work")}})
                                write(result["answer"])
                        elif kind == "vision":
                            answer(cfg, [{"role": "user", "content": [{"type": "text", "text": q},
                                                                         {"type": "image_url", "image_url": {"url": image}}]}], write)
                        elif kind == "files":
                            result = indexed_answer(cfg, embedder, q, deep)
                            emit({"grounding": {k: result[k] for k in ("outcome", "work")}})
                            write(result["answer"])
                        elif kind == "recall":
                            with historydb.grant(utilities["grant_id"], expected=recall_grant), closing(db()) as history:
                                r = ask(history, cfg, embedder, q)
                                text = re.sub(r"\[#\d+\]", "", r.get("answer", "")).strip()
                                historydb.check()
                                write(text)
                        elif kind == "meeting":
                            rows = [r for r in meetings.search(q) if r["status"] == "done"] or \
                                   [meetings.summary_row(m) for m in meetings.all_meetings() if m.get("status") == "done"]
                            if not rows:
                                write("I don't have any finished meeting notes yet.")
                            else:
                                mt = meetings.load(rows[0]["id"])
                                system = ("You answer questions about one meeting using only its notes and transcript. "
                                          "'You' is the person who recorded it.\n\n" + meetings.ask_context(mt, q))
                                write(f"From \u201c{mt.get('title') or 'your meeting'}\u201d:\n")
                                stream_chat(cfg, [{"role": "user", "content": q}], write, system=system, limit=30000)
                        elif kind == "settings":
                            write(f"That's the \u201c{extra.get('title') or 'matching'}\u201d setting. Open it in Capy Space to change it, "
                                  "or I can open the Windows Settings page.")
                        elif kind == "create":
                            write("Image creation opens in Capy Space, where you can see and save the picture.")
                        elif kind == "web":
                            import websearch
                            info = public_answer(cfg, q, prev, deep)
                            if not info:
                                write("I couldn't verify that from a public source.")
                            else:
                                emit({"grounding": {k: info.get(k) for k in ("turn", "outcome", "work", "ms")}})
                                if info.get("need") or info.get("answer"):
                                    write(info.get("need") or info["answer"])
                                else:
                                    answer(cfg, [{"role": "user", "content": q}], write, system=websearch.system_prompt(q, info))
                                    if info.get("sources"):
                                        write("\n\nSources: " + " · ".join(s["site"] for s in info["sources"][:5]))
                        else:
                            mc = memory_command(cfg, q)
                            import briefing
                            if mc:
                                write(mc["reply"])
                            elif cfg.get("screen_aware", True) and __import__("screenctx").is_screen_question(q, True):
                                screen_answer(cfg, q, write)  # the mini bar opens over the app you mean: "what's this?"
                            elif briefing.is_request(q):  # the mini bar's "good morning": the whole briefing as text
                                b = briefing.build(cfg, briefing_ctx(cfg))
                                write(b["intro"] + ("\n\n" + b["text"] if b["text"] else ""))
                            else:
                                answer(cfg, [{"role": "user", "content": q}], write,
                                            system=CAPY + " Be concise and direct. " + f"Today is {datetime.now():%A %B %d, %Y}." +
                                            memory_block(cfg, q))
                    except Exception as e:
                        write(f"\n[error: {e}]")
                    return
                if u.path == "/api/files/answer":  # Ask my files, step 2: streamed answer citing [n] = passage n
                    q = str(body.get("q", "")).strip()[:500]
                    grant = utilities["grant_id"]()
                    receipt = body.get("receipt")
                    if grant is None:
                        return self._json({"locked": True}, 423)
                    passages = None
                    if receipt is not None:
                        with _passage_lock:
                            saved = _PASSAGES.get(receipt) if isinstance(receipt, str) else None
                            if saved is not None and saved[:2] == (q, grant):
                                passages = _PASSAGES.pop(receipt)[2]
                        if passages is None:
                            return self._json({"error": "The cited passages expired."}, 409)
                    result = indexed_answer(cfg, embedder, q, bool(body.get("deep")), passages)
                    if utilities["grant_id"]() != grant:
                        return self._json({"locked": True}, 423)
                    self.send_response(200)
                    self.send_header("X-Grounding", json.dumps({k: result[k] for k in ("outcome", "work")}))
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()

                    def write(t):
                        self.wfile.write(t.encode("utf-8"))
                        self.wfile.flush()
                    write(result["answer"])
                    return
                if u.path == "/api/chat":  # streamed plain text; the connection closes when the answer ends
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()

                    def write(t):
                        self.wfile.write(t.encode("utf-8"))
                        self.wfile.flush()
                    try:
                        stream_chat(cfg, body.get("messages", []), write, deep=bool(body.get("deep")))
                    except Exception as e:
                        write(f"\n[error: {e}]")
                    return
                if u.path == "/api/webchat":  # chat that goes online by itself for live questions; NDJSON events
                    import websearch
                    msgs = body.get("messages", [])
                    last = msgs[-1]["content"] if msgs else ""
                    has_image = isinstance(last, list) and any(p.get("type") == "image_url" for p in last)
                    q = (" ".join(p.get("text", "") for p in last if p.get("type") == "text") if isinstance(last, list) else str(last)).strip()[:1000]
                    force, deep = bool(body.get("web")), bool(body.get("deep"))
                    scores_only = body.get("scores_only") is True
                    temporary = body.get("temporary") is True
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()

                    def emit(o):
                        self.wfile.write((json.dumps(o) + "\n").encode("utf-8"))
                        self.wfile.flush()

                    work = None
                    said: list[str] = []
                    t_start = time.time()

                    def write(t):
                        said.append(t)
                        emit({"t": t})
                    info = None
                    mc = None
                    try:
                        if temporary:
                            work = stream_chat(cfg, msgs, write, deep=deep, ordinary_chat=True)
                            if work:
                                emit({"model_work": work})
                            return
                        if scores_only:
                            import scoreanswers
                            scores = scoreanswers.live_answer(q, body.get("previous_turn")) if not has_image else None
                            if not scores:
                                scores = {"answer": "Choose a league or game so Capy can refresh it from ESPN.",
                                          "outcome": "clarify", "turn": None}
                            info = scores  # No local model fallback or learning for a refresh.
                            emit({"web": {"kind": "scoreboard", "instant": True, "q": q,
                                          **{key: scores.get(key) for key in ("outcome", "turn", "freshness")}}})
                            write(scores["answer"])
                            return
                        selected_source = body.get("window_source")
                        mc = memory_command(cfg, q) if q and not has_image and selected_source is None else None
                        if mc:  # "remember that…", "my team is…", "forget…", "what do you remember about me?"
                            if mc.get("private_context"):
                                emit({"private_context": True})
                            if mc.get("saved"):
                                emit({"memory": {"saved": [mc["saved"]]}})
                            write(mc["reply"])
                            return
                        import screenctx
                        if q and not has_image and selected_source is not None:
                            mc = {"screen": True}
                            sc, reply = screen_reply(cfg, q, source=selected_source)
                            if sc:
                                emit({"screen": {key: sc[key] for key in ("app", "title", "thumb", "ms")}})
                            write(reply)
                            return
                        import briefing
                        if q and briefing.is_request(q):  # "good morning", "brief me", "what's my day"
                            b = briefing.build(cfg, briefing_ctx(cfg))
                            emit({"briefing": b})
                            write(b["intro"])
                            mc = {"briefing": True}  # (not something to learn from)
                            return
                        if q and not has_image:
                            if quick_private_route(q) == "files":
                                mc = {"files": True}
                                emit({"private_context": True})
                                result = indexed_answer(cfg, embedder, q, deep)
                                emit({"grounding": {k: result[k] for k in ("outcome", "work")}})
                                write(result["answer"])
                                return
                            info = public_answer(cfg, q, body.get("previous_turn"), deep, force)
                        if info:
                            research = info["research"]
                            emit({"web": {k: info.get(k) for k in
                                  ("kind", "cards", "sources", "ms", "read", "turn", "q", "research", "outcome", "work", "freshness")} |
                                  {"instant": bool(info.get("answer")) and not research}})
                            if info.get("need"):
                                write(info["need"])
                                return
                            if info.get("answer") and (not research or info.get("intent") == "record"):
                                write(info["answer"])
                                return
                            work = stream_chat(cfg, [{"role": "user", "content": q}], write,
                                               system=websearch.system_prompt(q, info, deep=research),
                                               limit=4000, deep=deep, max_tokens=1400 if research else 260)
                        else:
                            memory = memory_block(cfg, q)
                            if memory:
                                emit({"private_context": True})
                            work = stream_chat(cfg, msgs, write, deep=deep, ordinary_chat=True,
                                               system=CAPY + " Be concise and direct. " + f"Today is {datetime.now():%A %B %d, %Y}." +
                                               memory)
                        if work:
                            emit({"model_work": work})
                    except (ConnectionError, OSError):
                        pass
                    except Exception as e:
                        log.exception("ask")
                        try:
                            write(f"\n[error: {e}]")
                        except OSError:
                            pass
                    finally:
                        if q and not temporary and not info and not mc and not has_image and cfg.get("capy_memory", True) and cfg.get("capy_learn", True):
                            try:  # anything durable you said about yourself -> a visible, undoable note (Gemma, NPU)
                                import capymem
                                learned = capymem.learn(q, lambda p: llm_once(cfg, p))
                                if learned:
                                    emit({"memory": {"learned": [{"id": i["id"], "text": i["text"]} for i in learned]}})
                            except (ConnectionError, OSError):
                                pass
                            except Exception:
                                log.exception("memory learn")
                        if q and not temporary:  # the encrypted question log SIM learns from (and what 👍 / 👎 refer to)
                            try:
                                import sim
                                tid = sim.trace(q, (info or {}).get("kind") or "chat", (info or {}).get("intent"),
                                                "".join(said).replace("⁣", ""), round(1000 * (time.time() - t_start)),
                                                {"instant": bool((info or {}).get("answer")) and not work,
                                                 "outcome": (info or {}).get("outcome"),
                                                 "work": (info or {}).get("work", []) + ([work] if work else [])})
                                emit({"trace": tid})
                            except (ConnectionError, OSError):
                                pass
                            except Exception:
                                log.exception("sim trace")
                    return
                if u.path in ("/api/memory/delete", "/api/memory/add", "/api/memory/clear"):
                    import capymem
                    if u.path.endswith("delete"):
                        gone = next((i for i in capymem.load()["items"] if i["id"] == str(body.get("id", ""))), None)
                        ok = capymem.remove(str(body.get("id", "")))
                        if gone and re.search(r"(?i)\b(metric|celsius)", gone["text"]) and cfg.get("web_units") == "metric":
                            set_prefs(cfg, {"web_units": "us"})  # undoing "prefers metric" puts the units back
                        return self._json({"ok": ok})
                    if u.path.endswith("clear"):
                        capymem.clear()
                        return self._json({"ok": True})
                    it = capymem.add(str(body.get("text", "")), "note", "you")
                    return self._json({"ok": bool(it), "item": it and {"id": it["id"], "text": it["text"]}})
                if u.path == "/api/sim/feedback":
                    import sim
                    result = sim.feedback(str(body.get("trace", "")), bool(body.get("good")),
                                          str(body.get("note") or ""), cfg, sim_ctx(cfg, embedder))
                    return self._json(result, 423 if result.get("locked") else 200)
                if u.path == "/api/sim/feedback/remove":
                    import sim
                    trace_id = body.get("trace")
                    if not isinstance(trace_id, str) or not re.fullmatch(r"[a-f0-9]{12}", trace_id):
                        return self._json({"error": "invalid trace ID"}, 400)
                    sim.prune_traces(cfg["retention_days"], remove_id=trace_id)
                    return self._json({"ok": True})
                if u.path == "/api/sim/run":
                    import sim
                    if sim.STATE["running"]:
                        return self._json({"error": "a round is already running"}, 409)
                    threading.Thread(target=sim.run_round, args=(cfg, sim_ctx(cfg, embedder)), name="sim-round", daemon=True).start()
                    return self._json({"started": True})
                if u.path == "/api/sim/revert":
                    import sim
                    return self._json(sim.revert())
                if u.path in ("/api/sim/approve", "/api/sim/reject"):
                    import sim
                    return self._json(sim.approve() if u.path.endswith("approve") else sim.reject(str(body.get("note") or "")))
                if u.path == "/api/web/clear":
                    import shutil
                    import websearch
                    websearch.STORE.clear()
                    shutil.rmtree(DATA / "webimg", ignore_errors=True)
                    return self._json({"ok": True})
                if u.path == "/api/power/apply":  # changes Windows power limits: only ever sent by an Apply button
                    import powermodes
                    try:
                        r = powermodes.apply(body)
                    except (ValueError, RuntimeError) as e:
                        return self._json({"error": str(e)}, 400)
                    _llm_last[0] = 0  # let the NPU clock mode follow right away if the model is idle
                    threading.Thread(target=restart_llm_for_power, args=(cfg,), daemon=True).start()
                    return self._json(r | {"now": powermodes.describe()})
                if u.path == "/api/settings/apply":
                    import settings_agent
                    try:
                        return self._json(settings_agent.apply(str(body.get("action")), body.get("value")))
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                if u.path == "/api/settings/open":
                    import settings_agent
                    settings_agent.open_page(str(body.get("uri", "")))
                    return self._json({"ok": True})
                if u.path == "/api/activity/follow":
                    import scorefeed
                    key = body.get("game")
                    follow = body.get("follow")
                    if (sys.platform != "darwin" or not isinstance(key, str)
                            or not re.fullmatch(r"[a-z]{2,8}:[0-9]{1,20}", key) or type(follow) is not bool):
                        return self._json({"error": "Choose a supported game to follow."}, 400)
                    with _PREF_LOCK:
                        games = list(cfg.get("activity_games") or [])
                        if follow and key not in games:
                            candidates = scorefeed.snapshot()["games"]
                            if not any(f"{g['league']}:{g['id']}" == key and not g.get("completed")
                                       for g in candidates):
                                return self._json({"error": "This game is no longer available to follow."}, 409)
                            if len(games) >= 12:
                                return self._json({"error": "Unfollow a game before adding another."}, 409)
                            games.append(key)
                        if not follow and key in games:
                            games.remove(key)
                        if games != cfg.get("activity_games"):
                            _persist_prefs(cfg, {"activity_games": games})
                    return self._json({"games": games, "available": True})
                if u.path == "/api/prefs/all":
                    if body.get("web_brave_key") == MASK:
                        body.pop("web_brave_key")  # unchanged (the page only ever sees it masked)
                    touching = [k for k in SENSITIVE_PREFS if k in body and body[k] != cfg.get(k)]
                    if touching and LOCK.locked(cfg):
                        return self._json({"locked": True, "error": "Unlock Capy Space to change privacy settings"}, 423)
                    if cfg.get("lock_with_hello", True) and body.get("lock_with_hello") is False and LOCK.required(cfg):
                        if not LOCK.confirm() or LOCK.locked(cfg):
                            return self._json({"error": "Turning the lock off needs Windows Hello", "changed": []}, 403)
                    return self._json(set_prefs(cfg, body))
                if u.path in ("/api/voice/start", "/api/voice/stop"):
                    from voice import VOICE
                    try:
                        return self._json(VOICE.start() if u.path.endswith("start") else VOICE.stop())
                    except Exception as e:
                        log.exception("voice")
                        return self._json({"error": f"Microphone or speech model problem: {e}"}, 500)
                if u.path == "/api/hub/inject":  # voice text from the Copilot key -> the open hub window
                    nav = body.get("nav") if body.get("nav") in ("meetings", "similar", "clipboard") else None
                    HUB_INBOX.append({"text": str(body.get("text", ""))[:1000], "voice": bool(body.get("voice")), "t": time.time(),
                                      "link": bool(body.get("link")),  # from a capy: link (could be a web page): actions wait for Enter
                                      **({"nav": nav, "path": str(body.get("path", ""))[:1000]} if nav else {})})
                    del HUB_INBOX[:-10]
                    return self._json({"ok": True})
                if u.path == "/api/history/delete_all":
                    if body.get("confirm") != "DELETE":
                        return self._json({"error": "type DELETE to confirm"}, 400)
                    with closing(db()) as history:
                        return self._json({"deleted": delete_frames(history, "1=1")})
                if u.path == "/api/shutdown":  # clean stop (used by the tray): helpers are terminated in main()
                    stop.set()
                    return self._json({"ok": True})
                if u.path.startswith("/api/meetings"):
                    R = meetings.REC
                    if u.path == "/api/meetings/start":
                        src = str(body.get("sources", "both"))
                        if src not in ("both", "mic", "system"):
                            return self._json({"error": "sources must be both, mic or system"}, 400)
                        microphone = body.get("microphone")
                        try:
                            return self._json(R.start(src, str(body.get("title", "")), **({"microphone": microphone} if microphone is not None else {})))
                        except ValueError as exc:
                            return self._json({"error": str(exc)}, 400)
                    if u.path == "/api/meetings/stop":
                        return self._json(R.stop())
                    if u.path == "/api/meetings/call":  # answer to "Take meeting notes?" (take / later / never)
                        app, choice = str(body.get("app", ""))[:40], str(body.get("choice", ""))
                        if choice not in ("take", "later", "never") or not app:
                            return self._json({"error": "bad answer"}, 400)
                        try:
                            r = meetings.WATCH.answer(app, choice)
                        except ValueError as exc:  # a Mac audio permission is missing
                            return self._json({"error": str(exc)}, 400)
                        if choice == "never":
                            ign = list(cfg.get("meetings_detect_ignore") or [])
                            set_prefs(cfg, {"meetings_detect_ignore": ign + [app] if app not in ign else ign})
                        return self._json(r)
                    m = re.fullmatch(r"/api/meetings/([0-9a-f]{12})/(delete|rename|renotes|action|segment|ask)", u.path)
                    if not m:
                        return self._send(404, b"not found", "text/plain")
                    mid, act = m.groups()
                    if act == "delete":
                        with R.lock:
                            return self._json({"deleted": meetings.delete(mid)})
                    if act == "renotes":
                        field = body.get("field", "all")
                        if field not in ("all", "summary", "action_items"):
                            return self._json({"error": "Choose which notes to regenerate."}, 400)
                        if not R.queue_notes(mid, field):
                            return self._json({"error": "busy"}, 409)
                        return self._json({"ok": True})
                    with R.lock:  # small edits: read-modify-write under the recorder lock
                        mt = meetings.load(mid)
                        if act != "ask" and (mid in R.processing or (R.current and R.current["id"] == mid)):
                            return self._json({"error": "Wait until the recording and notes are finished."}, 409)
                        if act == "segment":
                            index, timestamp, speaker = body.get("i"), body.get("seconds"), body.get("speaker")
                            revision = mt.get("transcript_revision", 0)
                            if body.get("revision") != revision:
                                return self._json({"error": "The transcript changed. Reopen it before editing."}, 409)
                            if (type(index) is not int or not 0 <= index < len(mt["segments"])
                                    or type(timestamp) not in (int, float) or not 0 <= timestamp <= mt.get("duration", 0) + 1
                                    or not isinstance(speaker, str) or not 0 < len(speaker.strip()) <= 60):
                                return self._json({"error": "Enter a valid speaker and time within the meeting."}, 400)
                            mt["segments"][index].update(who=speaker.strip(), t=round(timestamp, 1))
                            mt["segments"].sort(key=lambda segment: segment["t"])
                            mt["transcript_revision"] = revision + 1
                            meetings.save(mt)
                            return self._json({"ok": True})
                        if act == "rename":
                            mt["title"] = str(body.get("title", "")).strip()[:120] or mt.get("title")
                            meetings.save(mt)
                            return self._json({"ok": True, "title": mt["title"]})
                        if act == "action":
                            items = (mt.get("notes") or {}).get("action_items") or []
                            i = int(body.get("i", -1))
                            if not 0 <= i < len(items):
                                return self._json({"error": "no such action item"}, 400)
                            items[i]["done"] = bool(body.get("done"))
                            meetings.save(mt)
                            return self._json({"ok": True})
                    # ask: streamed answer from the meeting's notes and transcript
                    q = str(body.get("q", ""))[:500]
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()

                    def write(t):
                        self.wfile.write(t.encode("utf-8"))
                        self.wfile.flush()
                    system = ("You answer questions about one meeting using only its notes and transcript below. "
                              "'You' is the person who recorded it; 'Others' are people heard through the computer. "
                              "Quote timestamps like [12:30] when useful. If the answer isn't there, say so.\n\n"
                              + meetings.ask_context(mt, q))
                    try:
                        stream_chat(cfg, [{"role": "user", "content": q}], write, system=system, limit=30000)
                    except Exception as e:
                        write(f"\n[error: {e}]")
                    return
                if u.path.startswith("/api/backup/"):
                    import backup
                    try:
                        if u.path == "/api/backup/create":
                            folder = str(body.get("folder") or cfg.get("backup_folder") or "") or None
                            shieldpolicy.require_local_path(folder or backup.default_folder())
                            return self._json(backup.create(backup_ctx(cfg, utilities["grant_id"]), str(body.get("passphrase", "")), folder))
                        if u.path == "/api/backup/restore":
                            p = str(body.get("path", ""))
                            shieldpolicy.require_local_path(p)
                            if not p.lower().endswith(".mrbak") or not Path(p).is_file():
                                return self._json({"error": "choose a .mrbak backup file"}, 400)
                            return self._json(backup.restore(backup_ctx(cfg, utilities["grant_id"]), p, str(body.get("passphrase", "")),
                                                             bool(body.get("settings"))))
                        if u.path == "/api/backup/browse":
                            p = pick_path("folder" if body.get("mode") == "folder" else "file")
                            if p and body.get("mode") == "folder":
                                set_prefs(cfg, {"backup_folder": p})
                            return self._json({"path": p})
                        if u.path == "/api/backup/reveal":
                            p = Path(str(body.get("path", "")))
                            shieldpolicy.require_local_path(p)
                            if p.suffix.lower() == ".mrbak" and p.is_file():
                                capyplatform.reveal(str(p))
                            return self._json({"ok": p.is_file()})
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                if u.path in ("/api/captions/start", "/api/captions/stop") and sys.platform == "darwin":
                    if u.path.endswith("start") and not cfg.get("livecaptions", True):
                        return self._json({"error": "Live Captions are turned off in Preferences."}, 409)
                    service = mac_captions(cfg)
                    return self._json(service.start() if u.path.endswith("start") else service.stop())
                if u.path == "/api/selfcheck/run":
                    threading.Thread(target=SELFCHECK.run, args=(cfg, embedder, selfcheck_ctx()), daemon=True).start()
                    return self._json({"started": True})
                if u.path == "/api/clicktodo/state":  # the Mac overlay, as it opens: may it hand things to other apps?
                    return self._json({"shield": shieldpolicy.enabled(), "langs": __import__("clickactions").LANGS})
                if u.path == "/api/clicktodo/action":  # the Mac overlay's AI actions (Windows runs them in clicktodo.py)
                    return clicktodo_action(self, cfg, body)
                if u.path == "/api/hub/trigger":
                    what = str(body.get("what"))
                    if what == "clicktodo" and sys.platform == "darwin":
                        import hubmac
                        return self._json({"ok": cfg.get("clicktodo", True) and hubmac.overlay_cmd("clicktodo")})
                    ok = (trigger_helper("clicktodo", "clicktodo") if what == "clicktodo" else
                          trigger_helper("livecaptions", "toggle") if what == "captions" else False)
                    return self._json({"ok": ok})
                if u.path == "/api/hub/prefs":
                    return self._json(save_mac_prefs(cfg, body) if sys.platform == "darwin" else save_prefs(cfg, body))
                if u.path == "/api/create":
                    import imagegen
                    try:
                        return self._json(imagegen.start_job(
                            str(body.get("prompt", "")), str(body.get("engine", "auto")), str(body.get("style", "none")),
                            str(body.get("negative", "")), body.get("steps"), float(body.get("guidance", 7.5)),
                            int(body.get("seed", -1)), int(body.get("count", 1)), int(body.get("size", 1024)),
                            preview=body.get("preview") is True, on_ac=body.get("on_ac") is True))
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                if u.path == "/api/create/cancel":
                    import imagegen
                    job = imagegen.cancel(str(body.get("id", "")))
                    if job is None:
                        return self._json({"error": "Image job not found."}, 404)
                    return self._json({"ok": True, "status": job["status"]})
                if u.path == "/api/create/enhance":
                    return self._json({"prompt": enhance_prompt(cfg, str(body.get("prompt", ""))[:400])})
                if u.path == "/api/create/reveal":
                    import imagegen
                    p = imagegen.OUT_DIR / os.path.basename(str(body.get("name", "")))
                    if p.is_file():
                        capyplatform.reveal(str(p))
                    return self._json({"ok": p.is_file()})
                if u.path == "/api/files/open":
                    fc = files_db()
                    try:
                        r = fc.execute("SELECT path,mtime FROM files WHERE id=?", (int(body.get("id", 0)),)).fetchone()
                    finally:
                        fc.close()
                    if r and "mtime" in body:
                        try:
                            file = Path(r["path"])
                            shieldpolicy.require_local_storage_path(file)
                            if file.stat().st_mtime != r["mtime"] or body["mtime"] != r["mtime"]:
                                raise ValueError
                        except (OSError, ValueError):
                            return self._json({"error": "This file has changed since the passage was indexed."}, 409)
                    if r and shieldpolicy.enabled():
                        if not body.get("reveal"):
                            return self._json({"error": "Shield keeps the file inside Capy. Use Show in folder to locate a local file."}, 403)
                        shieldpolicy.require_local_path(r["path"])
                    if not r or not os.path.exists(r["path"]):
                        return self._json({"error": "file not found"}, 404)
                    page = int(body.get("page") or 0)
                    if body.get("reveal"):
                        capyplatform.reveal(r["path"])
                    elif page > 0 and r["path"].lower().endswith(".pdf"):
                        import hubwin  # Edge's PDF viewer can jump to a page (the default app can't be told to)
                        uri = Path(r["path"]).as_uri() + f"#page={page}"
                        if hubwin.EDGE:
                            subprocess.Popen([str(hubwin.EDGE), uri])
                        else:
                            capyplatform.open_path(r["path"])
                    else:
                        capyplatform.open_path(r["path"])
                    return self._json({"ok": True})
                if u.path == "/api/delete":
                    if "id" in body:
                        where, values = "id = ?", (int(body["id"]),)
                    elif "minutes" in body:
                        where, values = "ts >= ?", (time.time() - float(body["minutes"]) * 60,)
                    else:
                        return self._json({"error": "id or minutes required"}, 400)
                    with closing(db()) as history:
                        return self._json({"deleted": delete_frames(history, where, values)})
                return self._send(404, b"not found", "text/plain")
            except historydb.Locked:
                return self._json({"locked": True}, 423)
            except PermissionError:
                return self._json({"error": "This operation was denied. Check Shield and local access."}, 403)
            except Exception as e:
                log.exception("POST %s", u.path)
                return self._json({"error": str(e)}, 500)

    return H


# --------------------------------------------------------------------------- main


def stop_with_mac_host(pid, stop):
    # Closing or crashing the menu-bar app ends its server and login grant.
    while pid > 1 and os.getppid() == pid and not stop.wait(2):
        pass
    stop.set()


_SHUTDOWN_DEADLINE = threading.Event()
_CHILDREN: dict = {}  # objects main() created that own child processes
SHUTDOWN_GRACE_SECONDS = 10


def stop_children():
    """Ask every model server and helper this process started to exit. Safe to call more than once."""
    procs = [_deep["proc"], WAKE.proc, _llm_proc, *HELPERS.values()]
    embedder = _CHILDREN.get("embedder")
    if embedder is not None:
        procs.append(embedder.proc)
    for p in procs:
        try:
            if p and p.poll() is None:
                p.terminate()
        except Exception:
            pass


def _exit_after_deadline():
    """Started by the first SIGTERM/SIGINT: if the normal shutdown hasn't finished in time, stop the children and
    end the process, so nothing (the Mac app, CI, launchd) waits on a server that can't unwind."""
    time.sleep(SHUTDOWN_GRACE_SECONDS)
    log.warning("shutdown took over %d s: stopping child processes and exiting", SHUTDOWN_GRACE_SECONDS)
    stop_children()
    logging.shutdown()
    os._exit(0)


def main():
    global FILE_INDEX_THREAD
    mac_host = os.getppid() if sys.platform == "darwin" and os.environ.get("CAPY_HOST") == "mac-app" else None
    native_ready = mac_host and os.environ.pop("CAPY_READY_ON_STDOUT", "") == "1"
    host_channel = None
    if sys.platform == "darwin":  # first: the Mac app hands the data key over on stdin (before any helper starts)
        import platform_macos
        if native_ready and os.environ.pop("CAPY_NATIVE_AUTH", "") == "1":
            host_channel = platform_macos.start_host_channel()
        platform_macos.accept_handed_key(host_channel.reader if host_channel else None)

    def notify_host(message):
        if host_channel is not None:
            host_channel.send(message)
        elif native_ready:
            print(message, flush=True)

    shieldpolicy.install()
    if not IS_WINDOWS:  # stop cleanly (model servers, meeting notes) on SIGTERM / SIGINT, even when started with nohup &
        import signal

        def _interrupt(signum, frame):
            # The main thread only sees KeyboardInterrupt between bytecodes: blocked in a native call (a permission
            # prompt, a screen capture, OCR) it may never see it. A deadline makes sure the process still ends.
            if not _SHUTDOWN_DEADLINE.is_set():
                _SHUTDOWN_DEADLINE.set()
                threading.Thread(target=_exit_after_deadline, name="shutdown-deadline", daemon=True).start()
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, _interrupt)
        signal.signal(signal.SIGINT, _interrupt)
    DATA.mkdir(parents=True, exist_ok=True)
    if not IS_WINDOWS:  # the token and the search database: owner-only (Linux homes are often group-readable)
        os.umask(0o077)
        os.chmod(DATA, 0o700)
    FRAMES.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    # Bounded: 10 MB, then myrecall.log.1 .. .3 (it once reached 72 MB repeating one failure).
    log_file = RotatingFileHandler(DATA / "myrecall.log", maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[log_file],
                        format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    cfg = load_config()
    _CFG.update(cfg)
    if _port_open(cfg["web_port"]):
        print("Capy Space is already running.")
        return
    if mac_host:
        # Lead a process group, so the menu-bar app can stop every model server with us even if it has to SIGKILL.
        try:
            os.setpgid(0, 0)
        except OSError:
            pass
    if not IS_WINDOWS:  # model servers an earlier run left behind hold GBs and our ports: stop them first
        try:
            import enginereaper
            enginereaper.reap([cfg["embed_port"], urllib.parse.urlparse(cfg["llm_url"]).port, DEEP_PORT,
                               shieldlocal.VISION], bin_dir=bin_dir(ROOT))
        except Exception:
            log.exception("could not check for model servers left behind")
    if mac_host or not TOKEN_PATH.exists():
        TOKEN_PATH.write_text(secrets.token_urlsafe(24))
    if not IS_WINDOWS:
        os.chmod(TOKEN_PATH, 0o600)
    token = TOKEN_PATH.read_text().strip()
    if sys.platform == "darwin":
        notice = (lambda: notify_host("CAPY_MIGRATING_INDEXES")) if native_ready else None
        capydb.configure(DATA, platform_macos.KeychainKeyStore().get_or_create(), announce_migration=notice)
    init_db()
    state = State()
    stop = threading.Event()
    embedder = Embedder(cfg)
    _CHILDREN["embedder"] = embedder
    if sys.platform != "darwin":
        start_embedder(embedder)  # a missing or mismatched engine must not stop the hub from opening
    threads = [
        threading.Thread(target=reembed_if_model_changed, args=(cfg, embedder, stop), name="reembed", daemon=True),
        threading.Thread(target=embed_worker, args=(cfg, embedder, stop), name="embed", daemon=True),
        threading.Thread(target=retention_loop, args=(cfg, stop), name="retention", daemon=True),
    ]
    if sys.platform == "darwin":
        import fileindex
        FILE_INDEX_THREAD = threading.Thread(target=fileindex.run, args=(cfg, stop),
                                             kwargs={"start_model": embedder.start}, name="fileindex", daemon=True)
        threads.append(FILE_INDEX_THREAD)
    if mac_host:
        threads.append(threading.Thread(target=stop_with_mac_host, args=(mac_host, stop),
                                        name="mac-host", daemon=True))
    class LocalHubServer(http.server.ThreadingHTTPServer):
        def server_bind(self):
            # A numeric loopback listener needs no reverse DNS.
            import socketserver
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

        def get_request(self):
            conn, peer = super().get_request()
            conn.settimeout(15)  # Release request threads when a local client stops sending or reading.
            return conn, peer

    srv = LocalHubServer(("127.0.0.1", cfg["web_port"]), make_handler(cfg, state, embedder, token, stop))
    if native_ready:
        notify_host("CAPY_READY " + token)
    threads.append(threading.Thread(target=srv.serve_forever, name="web", daemon=True))
    for t in threads:
        t.start()
    for name in HELPER_SCRIPTS:
        start_helper(name, cfg)
    threading.Thread(target=watchdog, args=(cfg, embedder, stop), name="watchdog", daemon=True).start()
    if sys.platform == "darwin":  # the menu-bar app shows the offer and the notices (CallPromptPanel.swift)
        import hubmac
        meetings.configure(cfg, encrypt, decrypt, DATA, ensure_llm, prompt=hubmac.call_prompt,
                           quiet=lambda: quiet(cfg), notify=hubmac.call_notice)
    else:
        meetings.configure(cfg, encrypt, decrypt, DATA, ensure_llm,
                           prompt=lambda app: trigger_helper("clicktodo", "callprompt " + app), quiet=lambda: quiet(cfg))
    threading.Thread(target=meetings.REC.resume_unfinished, name="meeting-resume", daemon=True).start()
    threading.Thread(target=LOCK.check, name="hello-check", daemon=True).start()
    if IS_WINDOWS or sys.platform == "darwin":  # call detection: WASAPI sessions (calls.py) or Core Audio (calls_mac.py)
        threading.Thread(target=meetings.WATCH.run, args=(stop,), name="call-watch", daemon=True).start()
    if CAPTURE_OS:  # clipboard history: WM_CLIPBOARDUPDATE on Windows, NSPasteboard on macOS
        state.clipboard_watcher = make_clip_watcher(cfg, state)
        threading.Thread(target=state.clipboard_watcher.run, args=(stop,), name="clipboard", daemon=True).start()
    import convo
    import settings_agent

    def _life(q):
        c2 = db()
        try:
            return life_sources(c2, embedder, q)
        finally:
            c2.close()
    convo.CONVO.configure({
        "cfg": cfg, "route": lambda q, prev: quick_route(q, prev, cfg.get("web_auto", True)), "life_sources": _life, "life_prompt": life_prompt,
        "chat": lambda msgs, write, system, deep: stream_chat(cfg, msgs, write, system=system, limit=24000, deep=deep),
        "settings_search": lambda q: settings_agent.search(cfg, q), "apply_setting": settings_agent.apply,
        "open_settings": settings_agent.open_page, "locked": lambda: LOCK.locked(cfg), "unlock": lambda: LOCK.unlock(cfg),
        "agent": lambda: __import__("agent").CURRENT, "agent_start": lambda task: start_agent(task, cfg, embedder),
        "grounded_web": lambda q, prev, deep: public_answer(cfg, q, prev, deep),
        "file_answer": lambda q, deep: indexed_answer(cfg, embedder, q, deep),
        "memory_command": lambda q: memory_command(cfg, q), "memory_block": lambda q: memory_block(cfg, q),
        "briefing": lambda: __import__("briefing").build(cfg, briefing_ctx(cfg), intro=False),
        "screen": lambda q, fresh: CAPTURE_OS and not LOCK.locked(cfg) and cfg.get("screen_aware", True)
            and __import__("screenctx").is_screen_question(q, fresh),
        "screen_answer": lambda q: screen_reply(cfg, q, voice=True)[1]})

    def on_wake():  # "Hey Capy": start talking, and show the conversation in the Capy Space window
        if convo.CONVO.active.is_set():
            return
        import tts
        tts.speaker().voice = cfg.get("voice_name") or "af_heart"
        convo.CONVO.start()
        HUB_INBOX.append({"text": "", "nav": "talk", "t": time.time()})
        import hubwin
        threading.Thread(target=hubwin.show_hub, args=(cfg,), daemon=True).start()
    if CAPTURE_OS:  # "Hey Capy": the Windows speech recognizer, or Apple's on-device one (wake_mac.py)
        threading.Thread(target=WAKE.run, args=(cfg, stop, on_wake), name="wakeword", daemon=True).start()
    import websearch
    import scorefeed
    threading.Thread(target=scorefeed.run, args=(stop,), name="sports-plugin", daemon=True).start()
    if sys.platform == "darwin":
        import activity
        threading.Thread(target=activity.watch, args=(cfg, stop, DATA), name="activity", daemon=True).start()
    threading.Thread(target=websearch.keep_fresh, args=(lambda: cfg, stop), name="web-fresh", daemon=True).start()
    import sim
    threading.Thread(target=sim.auto_loop, args=(lambda: cfg, lambda: sim_ctx(cfg, embedder), idle_seconds, lambda: power.status()["ac"], stop),
                     name="sim-auto", daemon=True).start()
    websearch.EMBED = lambda texts: embedder.embed(texts)  # meaning-based ranking of web passages (local nomic embedder)
    websearch.PREFS = lambda: cfg                          # "my team", "at home" -> your followed teams / home city
    import capymem
    capymem.EMBED = lambda texts: embedder.embed(texts)    # Capy's memory picks related notes by meaning
    import briefing
    threading.Thread(target=briefing.nudge_loop, args=(lambda: cfg, lambda: briefing_ctx(cfg), idle_seconds, stop),
                     name="nudges", daemon=True).start()
    if CAPTURE_OS:  # which window you were using, for "what's on my screen"
        import screenctx
        threading.Thread(target=screenctx.tracker, args=(foreground_window, stop, idle_seconds), name="fg-tracker",
                         daemon=True).start()

    def warm_llm():  # load Gemma onto the NPU now, so the first question doesn't wait for it
        for attempt in range(12):  # the server answers 503 while it is still loading the model: keep trying for ~1 min
            try:
                if not ensure_llm(cfg):
                    llm_once(cfg, "Reply with OK.")
                return
            except Exception as e:
                if "503" not in str(e) or stop.wait(5):
                    log.info("warm-up: %s", e)
                    return
        log.info("warm-up: the model was still loading after a minute")
    if IS_WINDOWS:
        threading.Thread(target=warm_llm, name="llm-warm", daemon=True).start()

    def power_loop():  # Capy power modes: battery step-down, watt budget, NPU clock mode
        import powermodes
        while not stop.wait(20):
            try:
                powermodes.tick(cfg)
                restart_llm_for_power(cfg)
            except Exception as e:
                log.info("power modes: %s", e)
    if ACTIVE_OVERLAY_OS and cfg.get("hub_style") == "active":
        try:
            COMPANION.open(ROOT)
        except OSError:
            log.exception("Active Overlay could not start")
    if IS_WINDOWS:  # power plans (powercfg) and the overlay host are Windows-only for now
        threading.Thread(target=power_loop, name="power-modes", daemon=True).start()
        import hubwin
        if hubwin.overlay_on():  # start the overlay host hidden, so the first Copilot key press is instant
            threading.Thread(target=hubwin.overlay_cmd, args=("", cfg), daemon=True).start()
    threading.Thread(target=deep_idle_loop, args=(stop,), name="deep-idle", daemon=True).start()
    threading.Thread(target=llm_idle_loop, args=(cfg, stop), name="llm-idle", daemon=True).start()
    threading.Thread(target=SELFCHECK.schedule, args=(cfg, embedder, selfcheck_ctx(), stop), name="selfcheck", daemon=True).start()
    import memguard

    def _engines():
        named = {"chat model": _llm_proc, "embeddings": embedder.proc, "deep think": _deep["proc"]}
        return {name: p.pid for name, p in named.items() if p is not None and p.poll() is None}

    def _restart_service():
        import signal
        os.kill(os.getpid(), signal.SIGTERM)  # the same clean shutdown as Quit; the menu-bar app starts a new one
    memguard.on_pressure(VEC.invalidate)
    memguard.on_pressure(FILEVEC.release)
    memguard.start(cfg, stop, supervised=bool(mac_host), children=_engines, request_exit=_restart_service)
    HEALTH["started"] = time.time()
    log.info("Capy Space started on http://127.0.0.1:%d", cfg["web_port"])
    try:
        if CAPTURE_OS:
            if not IS_WINDOWS:
                print(f"Capy Space is running on local port {cfg['web_port']}.", flush=True)
                if not state.get("paused") and not cfg.get("config_recovery_required"):
                    _request_mac_permissions()
            capture_loop(cfg, state, stop)  # OCR (WinRT) runs on the main thread
        else:  # headless on Linux: server and web UI only
            print(f"Capy Space is running on local port {cfg['web_port']}.", flush=True)
            while not stop.wait(3600):
                pass
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        COMPANION.close()
        for module_name in ("capysend", "capyfind"):
            shutdown = getattr(sys.modules.get(module_name), "stop", None)
            if shutdown:
                try:
                    shutdown()
                except Exception:
                    log.warning("Could not close %s cleanly", module_name)
        try:
            meetings.REC.shutdown()  # saves the transcript so far; notes are written at the next start
        except Exception:
            log.exception("meeting shutdown")
        for p in (_deep["proc"], WAKE.proc):  # deep-think server and wake-word listener
            if p and p.poll() is None:
                p.terminate()
        srv.shutdown()
        embedder.stop()
        for h in HELPERS.values():
            h.terminate()
        if _llm_proc:
            _llm_proc.terminate()
        log.info("Capy Space stopped")


if __name__ == "__main__":
    sys.modules.setdefault("myrecall", sys.modules[__name__])
    try:
        main()
    except KeyboardInterrupt:  # stopped while still starting up, before main()'s own cleanup was in place
        stop_children()
