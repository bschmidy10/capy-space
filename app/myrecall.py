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
import math  # noqa: F401  (the route modules use these through myrecall)
import os
import re
import secrets
import socket
import stat
import sqlite3
import capydb
import privacy_session
import subprocess
import sys
import threading
import types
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
from PIL import Image, UnidentifiedImageError  # noqa: F401 - postroutes reads app.UnidentifiedImageError

from branding import DISPLAY_NAMES, HUB_TITLES
import attachments
import capyutilities  # noqa: F401 - controlroutes reads app.capyutilities
import clipprivacy
import clipstore
import recentlydeleted
from activemode import COMPANION
from activeoverlay import windows_appearance  # noqa: F401 - getroutes reads app.windows_appearance
import moment  # noqa: F401 - routes and qualification read app.moment
import history as historydb
from historyrules import app_history_rules, history_rule_for, rule_site
import foreground
import meetings
import promises
import questionscope
import workspaces
from filesearch import (FILEVEC, QUESTION_WORDS, STOPWORDS, FileVectors, file_context, files_db,  # noqa: F401
                        files_passages, files_search, files_similar)
from wakeword import WakeWord
import trustedlocal
import shieldlocal
import shieldpolicy
import capyguide
import publicweb
import power
import capyplatform
import screenshots
import toolbox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # sibling modules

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
    "llm_unload_on_battery_minutes": 5,   # on battery, free the chat model after this long unused (0 = keep it loaded)
    "llm_unload_idle_minutes": 60,     # plugged in, free the chat model after this long unused (0 = keep it loaded)
    "memory_limit_mb": 0,              # restart the Capy service above this footprint (0 = automatic, see memguard.py)
    "retention_days": 30,
    "history_max_gb": 20,              # screen history never grows past this; the oldest snapshots go first (0 = no limit)
    "history_compact_days": 7,         # recompress snapshots older than this to a smaller size (0 = never)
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
    "screenshots": True,                  # Capy Screenshot: capture, mark up, copy text, pin and scrolling capture
    "screenshot_hotkey": "ctrl+alt+s",    # area or window (Space switches), Enter for the whole screen
    "scrollshot_hotkey": "ctrl+alt+r",    # scrolling capture
    "screenshot_save": True,              # also save each shot as a PNG in screenshot_folder
    "screenshot_folder": "",              # empty: Pictures/Capy Screenshots
    "screenshot_history": True,           # list each shot in clipboard history
    "livecaptions": True,
    "captions_hotkey": "ctrl+alt+l",
    "captions_source": "system",          # "system" (what's playing) or "mic"
    "meetings_detect": "ask",             # when a call app uses the mic: "ask" (offer notes), "auto" (just start), "off"
    "meetings_detect_ignore": [],         # apps never to offer notes for, e.g. ["Chrome"]
    "meetings_autostop": True,            # stop + write notes when the call app releases the mic
    "meetings_detect_browsers": False,    # also offer notes when a browser uses the mic (Meet, web Teams; also dictation)
    "meetings_speakers": True,            # tell voices apart in meeting transcripts ("Speaker 1", "Speaker 2"…)
    "meetings_calendar": True,            # name meeting notes after the calendar event on at the time, list its attendees
    "dnd": False,                         # Do not disturb: no Capy Space prompts or notifications
    "theme": "auto",                      # "auto" (follow Windows light/dark), "dark" or "light"
    "hub_style": "overlay",               # full-screen glass, active cursor companion, or classic window
    "density": "comfortable",             # "comfortable" or "compact" rows, toolbars and margins
    "text_size": "standard",              # answer text: "standard", "large" or "larger"
    "shield_web": False,                 # Separate public-only search permission while Shield is on.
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
    "recap_evening": False,               # an end-of-day "your day in review is ready" notification (recap.py)
    "recap_time": "18:00",                # …at this time, when you're at the computer
    "activity_quiet_hours": True,
    "nudges": True,                       # toasts: your team's game starting / final score, rain coming at home
    "promises": True,                     # spot "I'll send the deck Friday" and offer it as a reminder (briefing, "what did I promise?")
    "promises_meetings": True,            # …from your own lines and action items in meeting notes
    "promises_screen": True,              # …from mail and chat windows in your screen history
    "promises_notify": True,              # …with a notification when a new one turns up
    "engine_watch": True,                 # once a day: tell me when GenieX ships the faster NPU engine (ggml-hexagon 2.0)
    "screen_aware": True,                 # "what's this error?" -> Capy reads the window you were using (not private ones)
    "backup_folder": "",                  # where backups go (empty: Documents\MyRecall Backups)
    "model_updates": True,                # weekly: look for newer models (searches only; never downloads)
    "clipboard_media": False,             # retain copied formatting and file lists
    "clipboard_images": True,             # retain copied images, like Maccy (private apps and windows are still skipped)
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
    "capy_personality": "partner",
    "writing_style": 0,
    "llm_adaptive": False,
    "low_power": "auto",                  # low-power mode: "auto" (energy saver / Low Power Mode / low battery), "on", "off"
    "captions_language": None,            # None = auto-detect, or e.g. "es"
    "captions_translate_to": "English",   # or "Off", "Spanish", ...
    "captions_show_original": True,
    "captions_save_transcript": False,
    "captions_position": "bottom",
    "fileindex": True,
    "screenshot_search": True,           # read the words in screenshots so the launcher can find them (screenshots.py)
    "files_roots": None,                  # None = Documents, Desktop, Downloads, Pictures, OneDrive
    "files_max_mb": 200,
    "files_captions_idle_seconds": 600,   # describe photos only after this long without input (0 = any time on AC)
    "files_captions_per_day": 1000,       # at most this many photo descriptions a day (0 = no limit)
    "files_rescan_minutes": 10,
    "files_index_code": False,            # also index source files inside code projects (they churn all day)
    "files_hotkey": "ctrl+alt+f",
    "clipboard_hotkey": "ctrl+shift+c",
    "clipboard_auto_paste": False,
    "clipboard_poll_ms": 500, "clipboard_skip_types": [], "clipboard_preview": True,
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
# Mac installs from before shipped seven global shortcuts on; new ones ship three (MAC_HOTKEY_DEFAULTS). An upgraded
# install keeps the shortcuts it had: the first load writes their old defaults to config.json, unless already chosen.
MAC_SHORTCUT_DEFAULTS_KEY = "mac_shortcut_defaults"
MAC_LEGACY_HOTKEYS = {"mac_minibar_hotkey": "ctrl+option+space", "mac_captions_hotkey": "ctrl+option+l",
                      "mac_clicktodo_hotkey": "ctrl+option+q", "mac_scrollshot_hotkey": "ctrl+option+r"}
if sys.platform == "darwin":
    DEFAULT_CONFIG[MAC_SHORTCUT_DEFAULTS_KEY] = 2  # a new config.json: the three-shortcut defaults
    DEFAULT_CONFIG["wake_word"] = False  # opt-in on a Mac: it keeps the microphone (and its menu-bar light) on
    # Off until asked for on a Mac: reading the Desktop, where macOS saves screenshots, needs a privacy prompt.
    DEFAULT_CONFIG.update(clipboard_history=False, fileindex=False, files_roots=[], screenshot_search=False)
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
        for key in ("exclude_private", "redact_secrets", "screen_aware", "fileindex", "screenshot_search", "clipboard_history",
                    "wake_word", "activity_quiet_hours", "lock_with_hello", "shield_web"):
            if key in saved and type(saved[key]) is not bool:
                raise ValueError(f"Invalid privacy setting: {key}")
        for key in ("exclude_processes", "exclude_title_keywords", "exclude_sites", "files_roots"):
            if key in saved and not (key == "files_roots" and saved[key] is None):
                value = saved[key]
                if not isinstance(value, list) or any(not isinstance(entry, str) for entry in value):
                    raise ValueError(f"Invalid privacy setting: {key}")
        cfg.update(saved)
        if sys.platform == "darwin":
            _keep_legacy_mac_shortcuts(cfg, saved)
        if "clipboard_images" not in saved:
            # Older installations had one opt-in for all non-text formats.
            cfg["clipboard_images"] = saved.get("clipboard_media", False) is True
    except (OSError, ValueError, RecursionError) as error:
        log.error("config.json unavailable, collection paused: %s", error)
        cfg.update(clipboard_history=False, screen_aware=False, fileindex=False, screenshot_search=False, wake_word=False,
                   meetings_detect="off", config_recovery_required=True)
    return cfg


def legacy_mac_shortcuts(saved: dict) -> dict:
    """What an install from before the three-shortcut defaults writes to config.json to keep its shortcuts: the old
    default of each one it never chose, and the marker that says it's done. Empty for a new or already-kept config."""
    if MAC_SHORTCUT_DEFAULTS_KEY in saved:
        return {}
    return {**{k: v for k, v in MAC_LEGACY_HOTKEYS.items() if k not in saved}, MAC_SHORTCUT_DEFAULTS_KEY: 2}


def _keep_legacy_mac_shortcuts(cfg: dict, saved: dict) -> None:
    kept = legacy_mac_shortcuts(saved)
    if not kept:
        return
    cfg.update(kept)
    try:
        _persist_prefs(cfg, kept)
    except (OSError, ValueError) as error:  # still applies for this run; written next time
        log.warning("couldn't keep the Mac shortcuts in config.json: %s", error)


class State:
    """Small persisted flags shared between threads (paused, etc.)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"paused": sys.platform == "darwin"}
        if STATE_PATH.exists():
            try:
                self.data.update(json.loads(STATE_PATH.read_text()))
                if type(self.data.get("private_until", 0)) not in (int, float):
                    self.data["private_until"] = -1
                if type(self.data["paused"]) is not bool:
                    self.data["paused"] = True
            except Exception:
                self.data["paused"] = True
                self.data["private_until"] = -1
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
            updated = {**self.data, k: v}
            tmp = STATE_PATH.with_suffix(".state-tmp")
            tmp.write_text(json.dumps(updated))
            tmp.replace(STATE_PATH)
            self.data = updated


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
        if "site" not in {row[1] for row in c.execute("PRAGMA table_info(frames)")}:
            c.execute("ALTER TABLE frames ADD COLUMN site TEXT")  # the website a browser snapshot shows, for filters
        c.execute("CREATE INDEX IF NOT EXISTS frames_site ON frames(site) WHERE site IS NOT NULL")
        if "compacted" not in {row[1] for row in c.execute("PRAGMA table_info(frames)")}:
            c.execute("ALTER TABLE frames ADD COLUMN compacted INTEGER")  # 1 once an old snapshot was recompressed
        c.execute("CREATE INDEX IF NOT EXISTS frames_uncompacted ON frames(ts) WHERE compacted IS NULL")
        c.commit()
        clipstore.initialize(c)
        recentlydeleted.initialize(c)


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


def excluded(cfg, fg: dict, *, capture=False, clip=False) -> str | None:
    if cfg.get("config_recovery_required"):
        return "privacy settings are unavailable"
    if capture and (not fg.get("hwnd") or not fg.get("app") or not fg.get("title")):
        return "couldn't identify the window"
    if privacy_session.remote(fg):
        return "remote support window"
    # The program's own name too: installed web apps are listed by their title, but an exclusion may name the program.
    names = {fg["app"].lower(), (fg.get("bundle") or "").lower(), Path(fg.get("exe") or "").name.lower()} - {""}
    if any(p.lower() in names for p in cfg["exclude_processes"]):
        return f"excluded app {fg['app']}"
    title = fg["title"].lower()
    # Saved keyword lists can predate either branding; never capture our own branded windows. A copy is different:
    # Capy's own windows are recognised by app (clip_capture_source), so copying from a browser tab, editor or chat
    # whose title merely mentions Capy Space is still saved, as in any clipboard manager.
    if clip and fg["app"] in DISPLAY_NAMES:
        return "Capy Space's own window"
    for k in (*cfg["exclude_title_keywords"], *(() if clip else DISPLAY_NAMES)):
        if k.lower() in title:
            return f"excluded title keyword '{k}'"
    sites = cfg.get("exclude_sites") or []
    want_private = cfg.get("exclude_private", True)
    if fg.get("hwnd") and (sites or want_private or capture or clip):
        import browser
        if capture:
            b = browser.inspect(fg["hwnd"], fg["app"], fg["title"], need_url=True,
                                need_private=want_private, fresh=True)
        else:
            b = browser.inspect(fg["hwnd"], fg["app"], fg["title"], need_url=bool(sites) or clip, need_private=want_private)
        fg["url"] = b["url"]
        if privacy_session.remote(fg):
            return "remote support window"
        fg["site"] = historydb.site_key(b["host"] or "") if b["browser"] else None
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
    paused = bool(state.get("paused") or privacy_session.until(state))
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


def menubar_state(cfg, state: State) -> dict:
    """What the Mac menu-bar icon shows (hubmac.watch_menubar pushes it as it changes)."""
    history = screen_history_status(cfg, state, None)
    with meetings.REC.lock:
        recording = bool(meetings.REC.current)
    return {"history": "paused" if history["paused"] else "on",
            "permission": "missing" if history["capture_state"] == "permission" else "granted",
            "notes": "on" if recording else "off"}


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
            # Only rules that set their own check interval change the capture cadence; days-only rules don't.
            rules = {name: rule for name, rule in app_history_rules(cfg).items() if rule[0] is not None}
            power_factor = 2 if pm != "full" else 1
            interval = min([cfg["interval_seconds"], *(rule[0] for rule in rules.values())]) * power_factor
            if stop.wait(interval):
                break
            try:
                epoch = privacy_session.stamp(state)
                if state.get("paused") or privacy_session.until(state) or cfg.get("config_recovery_required"):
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
                key, rule = history_rule_for(rules, fg["app"], fg.get("site"))
                app = key or fg["app"].lower()
                app_interval = (rule[0] if rule else cfg["interval_seconds"]) * power_factor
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
                with privacy_session.gate:
                    if not privacy_session.permitted(state, epoch):
                        continue
                    save_frame(c, cfg, img, fg, text)
                try:  # "I'll send the deck Friday" in a mail or chat window: offer it as a reminder (no model call)
                    with privacy_session.gate:
                        if privacy_session.permitted(state, epoch):
                            promises.from_screen(cfg, text, fg)
                except Exception as e:
                    log.info("promises from screen: %s", e)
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
        # method 2: half the encode CPU of method 4 for ~2% larger files (1920 px screen, M3 Pro: 39 vs 77 ms)
        im.save(buf, "WEBP", quality=q, method=2)
        (FRAMES / (rel + suffix + ".bin")).write_bytes(encrypt(buf.getvalue()))
    c.execute("INSERT INTO frames(ts, app, title, path, width, height, text, site) VALUES (?,?,?,?,?,?,?,?)",
              (now, fg["app"], fg["title"], rel, full.width, full.height, text, fg.get("site")))
    c.commit()
    EMBED_WAKE.set()


def expire_history(c: sqlite3.Connection, cfg, now: float | None = None) -> int:
    """Delete snapshots past their keep time: a website's rule, else the app's rule, else retention_days."""
    now = time.time() if now is None else now
    default = now - cfg["retention_days"] * 86400
    rules = app_history_rules(cfg)
    if not rules:
        return delete_frames(c, "ts < ?", (default,))
    cases, args = [], []
    # Longest site first, so "eng.slack.com" wins over "slack.com" and both win over the browser's own rule.
    for name in sorted((n for n in rules if rule_site(n)), key=len, reverse=True):
        cases.append("WHEN site = ? OR substr(site, ?) = ? THEN ?")
        args += [name, -(len(name) + 1), "." + name, now - rules[name][1] * 86400]
    for name, (_, days) in rules.items():
        cases.append("WHEN lower(app) = ? THEN ?")
        args += [name, now - days * 86400]
    return delete_frames(c, f"ts < CASE {' '.join(cases)} ELSE ? END", (*args, default))


COMPACT_WIDTH = 1280    # old snapshots stay readable at this width
COMPACT_QUALITY = 40
COMPACT_BATCH = 200     # snapshots per pass, so a first run over months of history never hogs the CPU


def _frame_bytes(path: str) -> int:
    total = 0
    for suffix in ("", "_t"):
        try:
            total += (FRAMES / (path + suffix + ".bin")).stat().st_size
        except OSError:
            pass
    return total


def compact_frames(c: sqlite3.Connection, cfg, stop: threading.Event | None = None, now: float | None = None) -> tuple[int, int]:
    """Recompress the full-size image of snapshots older than history_compact_days. Returns (frames, bytes saved).

    Thumbnails, text and search vectors are untouched, so search and the timeline work as before."""
    days = int(cfg.get("history_compact_days") or 0)
    if days <= 0:
        return 0, 0
    cutoff = (now or time.time()) - days * 86400
    rows = c.execute("SELECT id, path FROM frames WHERE compacted IS NULL AND ts < ? ORDER BY ts LIMIT ?",
                     (cutoff, COMPACT_BATCH)).fetchall()
    done, saved = 0, 0
    for fid, rel in rows:
        if stop is not None and stop.is_set():
            break
        target = FRAMES / (rel + ".bin")
        width = height = None
        try:
            raw = target.read_bytes()
            with Image.open(io.BytesIO(decrypt(raw))) as im:
                im.load()
                small = im.convert("RGB")
            if small.width > COMPACT_WIDTH:
                small = small.resize((COMPACT_WIDTH, round(small.height * COMPACT_WIDTH / small.width)), Image.LANCZOS)
            buf = io.BytesIO()
            small.save(buf, "WEBP", quality=COMPACT_QUALITY, method=4)
            packed = encrypt(buf.getvalue())
            if len(packed) < len(raw):
                tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
                try:
                    tmp.write_bytes(packed)
                    os.replace(tmp, target)  # readers see either the old file or the new one, never half of one
                finally:
                    tmp.unlink(missing_ok=True)
                saved += len(raw) - len(packed)
                width, height = small.width, small.height
        except FileNotFoundError:
            pass  # deleted meanwhile; the row goes with retention
        except Exception:
            log.warning("compact: could not recompress %s", rel, exc_info=True)
        with c:
            if width:
                c.execute("UPDATE frames SET compacted=1, width=?, height=? WHERE id=? AND path=?", (width, height, fid, rel))
            else:
                c.execute("UPDATE frames SET compacted=1 WHERE id=? AND path=?", (fid, rel))
        done += 1
        if stop is not None:
            stop.wait(0.02)  # stay a background chore
    if saved:
        invalidate_frame_usage()
    return done, saved


def enforce_history_cap(c: sqlite3.Connection, cfg) -> int:
    """Delete the oldest snapshots until screen history fits in history_max_gb. Returns frames deleted."""
    cap = float(cfg.get("history_max_gb") or 0) * 1e9
    if cap <= 0:
        return 0
    invalidate_frame_usage()
    excess = frame_storage_bytes(FRAMES) - cap
    if excess <= 0:
        return 0
    excess += cap * 0.05  # a little headroom, so the cap isn't enforced again after every few captures
    deleted = 0
    while excess > 0:
        rows = c.execute("SELECT id, path FROM frames ORDER BY ts LIMIT 500").fetchall()
        if not rows:
            break
        last = 0
        for i, (_, rel) in enumerate(rows):
            excess -= _frame_bytes(rel)
            last = i
            if excess <= 0:
                break
        ids = [r[0] for r in rows[:last + 1]]
        n = delete_frames(c, f"id IN ({','.join('?' * len(ids))})", ids)
        deleted += n
        if not n:
            break
    return deleted


def vacuum_if_bloated(c: sqlite3.Connection) -> bool:
    """Give space from deleted snapshots back to the disk once at least a quarter of the index is empty pages."""
    free = c.execute("PRAGMA freelist_count").fetchone()[0]
    total = c.execute("PRAGMA page_count").fetchone()[0]
    # SQLCipher on macOS returns the page size as text. Convert before multiplying by the free page count.
    page = int(c.execute("PRAGMA page_size").fetchone()[0])
    if not total or free * page < 64e6 or free < total / 4:
        return False
    c.commit()
    c.execute("VACUUM")
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return True


def retention_loop(cfg, stop: threading.Event):
    last_vacuum = 0.0
    with closing(db()) as c:
        while not stop.is_set():
            try:
                n = expire_history(c, cfg)
                if n:
                    log.info("retention: deleted %d frames", n)
                clipstore.expire(c, time.time() - cfg["retention_days"] * 86400)
                recentlydeleted.expire(c, FRAMES)  # Recently deleted keeps items for 7 days
                n = enforce_history_cap(c, cfg)
                if n:
                    log.info("retention: deleted %d oldest frames to stay under %s GB", n, cfg.get("history_max_gb"))
                if power.status()["ac"]:  # recompressing is CPU work: leave it for when the Mac or PC is plugged in
                    while not stop.is_set():
                        done, saved = compact_frames(c, cfg, stop)
                        if saved:
                            log.info("retention: compacted %d frames, saved %.1f MB", done, saved / 1e6)
                        if done < COMPACT_BATCH or not power.status()["ac"]:
                            break
                for d in FRAMES.iterdir() if FRAMES.exists() else []:
                    if d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
                if time.time() - last_vacuum > 86400 and idle_seconds() > 300:
                    last_vacuum = time.time()
                    if vacuum_if_bloated(c):
                        log.info("retention: compacted the search index")
            except Exception:
                log.exception("retention")
            stop.wait(1800)


# --------------------------------------------------------------------------- search / ask


def _fts_query(q: str, mode: str) -> str:
    toks = re.findall(r"\w+", q)
    return f" {mode} ".join(f'"{t}"' for t in toks) if toks else ""


def search(c, embedder: Embedder, q: str, limit=40, since: float | None = None, *,
           until: float | None = None, app: str | None = None, site: str | None = None) -> list[dict]:
    """Keyword and meaning matches, optionally only from one app, one website (and its subdomains) and a time range."""
    historydb.check()
    narrowed = bool(until is not None or app or site)
    fts_ids: list[int] = []
    snippets: dict[int, str] = {}
    for mode in ("AND", "OR"):
        fq = _fts_query(q, mode)
        if not fq:
            break
        found = (historydb.rows(c, "matches_filtered", fq, since or None, until, app or None, site or None) if narrowed
                 else historydb.rows(c, "matches", fq, since or None))
        for fid, snippet in found:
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
            # A narrow filter can leave few of the nearest 150, so look further before filtering.
            order = np.argsort(-sims)[:1500 if narrowed else 150]
            if narrowed:
                meta = historydb.by_ids(c, "filter_meta", ids[order])
                folded = app.casefold() if app else None

                def keep(fid):
                    r = meta.get(fid)
                    return bool(r) and (not since or r["ts"] >= since) and (until is None or r["ts"] < until) and (
                        not folded or (r["app"] or "").casefold() == folded) and (
                        not site or historydb.site_matches(r["site"], site))
                order = [i for i in order if keep(int(ids[i]))]
            elif since:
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
_STARTED = time.monotonic()  # for the startup timings in HEALTH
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
        log.info("chat model not started: %s", e)
        return llmbackend.setup_message(cfg)
    shieldlocal.engine(cmd[0], port)
    for flag in ("-m", "--mmproj"):
        if flag in cmd:
            shieldlocal.model_file(cmd[cmd.index(flag) + 1])
    if not Path(cmd[0]).exists():
        return f"The local LLM at {cfg['llm_url']} is not running ({Path(cmd[0]).name} is not installed)."
    files = llmbackend.launch_files(cmd)
    started = time.monotonic()
    _llm_proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
    _llm_proc.launch_files = files
    wait = 30 if llmbackend.choose(cfg) == "geniex" else 120  # llama.cpp loads the whole GGUF first
    for _ in range(wait):
        time.sleep(1)
        if _port_open(port):
            HEALTH["chat_model_load_s"] = round(time.monotonic() - started, 1)
            log.info("chat model ready %.1f s after it was started", HEALTH["chat_model_load_s"])
            return None
        if _llm_proc.poll() is not None and llmbackend.choose(cfg) == "llamacpp" and cfg.get("llama_gpu_dirs") != []:
            log.info("GPU build of llama.cpp exited while starting: falling back to the CPU build")
            return _ensure_llm_locked(dict(cfg, llama_gpu_dirs=[]))
    return f"Started the model server but it did not come up in {wait} s."


def prepare_llm(cfg) -> bool:
    """Someone is about to ask (the panel opened, the ask box got focus): start loading the chat model in the
    background so the first answer doesn't also wait for it, then have it read Capy's everyday instructions once so
    the answer starts from llama.cpp's prompt cache. True if a load started."""
    import llmbackend
    if not cfg.get("llm_autostart") or not llmbackend.local_url(cfg["llm_url"]):
        return False
    if _llm_start_lock.locked():
        return False  # loading
    loaded = _port_open(urllib.parse.urlparse(cfg["llm_url"]).port)
    if loaded and not _prime_due(cfg):
        return False

    def work():
        if loaded or not ensure_llm(cfg):
            prime_chat(cfg)
    threading.Thread(target=work, name="llm-prepare", daemon=True).start()
    return not loaded


def chat_system(memory: str = "") -> str:
    """Capy's instructions for an everyday chat answer. prime_chat() sends the same text ahead of the question."""
    return CAPY + " Be concise and direct. " + f"Today is {datetime.now():%A %B %d, %Y}." + memory


PRIME_EVERY = 600     # seconds: llama.cpp keeps the prefix cached, so this only refreshes it after other work
_primed = {"key": "", "at": 0.0}
_prime_lock = threading.Lock()


def _prime_text(cfg) -> str:
    return chat_system(memory_block(cfg, ""))


def _prime_due(cfg) -> bool:
    import llmbackend
    if llmbackend.choose(cfg) != "llamacpp":
        return False  # GenieX keeps its own state; only llama.cpp has a prompt cache to fill
    key = hashlib.sha256(_prime_text(cfg).encode()).hexdigest()
    return key != _primed["key"] or time.monotonic() - _primed["at"] > PRIME_EVERY


def prime_chat(cfg) -> bool:
    """Process the everyday chat instructions (and the profile Capy remembers) with a one-token request, so the next
    question only has its own words left to read before the first word. True if the cache was filled."""
    if not _prime_due(cfg) or not _prime_lock.acquire(blocking=False):
        return False
    try:
        system = _prime_text(cfg)
        body = json.dumps({"model": cfg["llm_model"], "max_tokens": 1, "temperature": 0, "cache_prompt": True,
                           "messages": [{"role": "system", "content": system},
                                        *shieldlocal.messages([{"role": "user", "content": "Hi"}], 4000)]}).encode()
        req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body,
                                     {"Content-Type": "application/json"})
        started = time.perf_counter()
        with shieldlocal.open_model(req, timeout=60) as r:
            r.read()
        _primed.update(key=hashlib.sha256(system.encode()).hexdigest(), at=time.monotonic())
        log.info("chat instructions cached in %.2f s", time.perf_counter() - started)
        return True
    except Exception as e:  # the next answer simply reads the instructions itself
        log.info("prime chat: %s", e)
        return False
    finally:
        _prime_lock.release()


def prefetch_window(cfg) -> bool:
    """The panel opened: start reading the window underneath, so a question about it doesn't wait for OCR."""
    if not CAPTURE_OS or not cfg.get("screen_aware") or cfg.get("config_recovery_required"):
        return False
    if sys.platform == "darwin" and not capture_available():
        return False
    grant = LOCK.grant_id(cfg)
    if grant is None:
        return False
    import screenctx
    return screenctx.prefetch(cfg, ocr_lines, excluded, grant=grant,
                              authorized=lambda: cfg.get("screen_aware", True) and LOCK.grant_id(cfg) == grant)


FIRST_WORD_TARGET_S = 1.0


def record_first_word(seconds: float):
    """Keep the last 20 first-word times (question sent → first word streamed) for Diagnostics."""
    recent = HEALTH.setdefault("first_words", collections.deque(maxlen=20))
    recent.append(round(seconds, 2))
    if seconds > FIRST_WORD_TARGET_S:
        log.info("first word took %.2f s (target %.1f s)", seconds, FIRST_WORD_TARGET_S)


def first_word_summary() -> dict:
    recent = sorted(HEALTH.get("first_words") or ())
    if not recent:
        return {}
    return {"answers": len(recent), "median_s": recent[len(recent) // 2], "slowest_s": recent[-1],
            "under_target": sum(1 for x in recent if x <= FIRST_WORD_TARGET_S), "target_s": FIRST_WORD_TARGET_S}


def ask(c, cfg, embedder: Embedder, question: str, write=None) -> dict:
    """Answer from screen history. With `write`, the answer's words are also passed on as the model writes them."""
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
    body = json.dumps({"model": cfg["llm_model"], "messages": messages, "max_tokens": 600, "temperature": 0.2,
                       **({"stream": True} if write else {})}).encode()
    req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
    t = time.time()
    historydb.check()
    if write:
        said = []

        def pass_on(delta):
            historydb.check()  # locked meanwhile: not one more word
            said.append(delta)
            write(delta)
        _stream_body(req, pass_on, {}, time.perf_counter())
        historydb.check()
        return {"answer": "".join(said), "sources": hits, "seconds": round(time.time() - t, 1)}
    with shieldlocal.open_model(req, timeout=300) as r:
        out = json.loads(r.read())
    historydb.check()
    return {"answer": out["choices"][0]["message"]["content"], "sources": hits, "seconds": round(time.time() - t, 1)}


# --------------------------------------------------------------------------- file search: filesearch.py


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
LOCKED_EXTRA = re.compile(r"^/api/(privacy/(preview|forget|resume)|history/delete_all|delete|clips/clear|clips/\d+/delete|meetings/[0-9a-f]{12}/(delete|rename|renotes|segment|action)|"
                          r"memory/(add|delete)|sim/(approve|reject|revert|feedback|feedback/remove|run)|meetings/live)$")
# preferences that weaken privacy: changing them needs Capy Space unlocked (and turning the lock off needs Hello again)
SENSITIVE_PREFS = ("lock_with_hello", "lock_minutes", "exclude_processes", "exclude_title_keywords", "exclude_sites", "app_history_rules",
                   "exclude_private", "redact_secrets", "retention_days", "web_brave_key", "screen_aware", "clipboard_history", "clipboard_media", "clipboard_images", "clipboard_skip_types", "hub_style", "fileindex", "files_roots", "screenshot_search")
MASK = "••••••••"
LOCKED_PATHS = re.compile(r"^/(api/(timeline|today|history/(apps|sites|week)|search|frame/\d+(?:/question)?|ask|files|files/passages|files/answer|files/thumb/\d+|screenshots|screenshots/thumb/\d+|screenshots/open|"
                          r"backup/create|backup/restore|backup/schedule|files/similar|clips|clips/(manager|clear)|clips/\d+/(action|delete|copy|copy-result|manage-pin|copy-ocr|pin|image)|life/sources|life/answer|rewind|agent/start|recipes(?:/(?:save|run|rename|delete))?|recently-deleted(?:/(?:restore|delete|empty))?|sim/status|memory|memory/clear|"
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
    if publicweb.preferred_route(q):
        return None
    if re.search(_Q, q, re.I) and re.search(_DOCS, q, re.I) and questionscope.about_files(q):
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
    if publicweb.preferred_route(q):
        return "web"
    if re.search(r"\b(meeting|meetings|standup|(?:the|my|our|this|that|last|latest|today'?s|yesterday'?s|on a|sales|phone|zoom|team) (?:\w+ )?(?:call|sync))\b", s) and re.search(r"\b(what|who|when|decide\w*|agree\w*|action items?|summar\w*|said|recap)\b", s):
        return "meeting"
    if re.search(_Q, s) and re.search(_DOCS, s) and questionscope.about_files(s):
        return "files"
    # Settings answers name a Windows Settings or Mac System Settings page; elsewhere the question goes on.
    if (IS_WINDOWS or sys.platform == "darwin") and not capyguide.wants_advice(s) and questionscope.about_device(s) and re.search(r"\b(turn (on|off)|brightness|volume|mute|dark mode|light mode|bluetooth|wi-?fi|night (light|shift)|do not disturb|too (bright|dim|loud|quiet)|"
                 r"power (mode|saving|saver)|battery saver|performance mode|max(imum)? performance|save (power|battery)|"
                 r"make the battery last)\b", s):
        return "settings"
    import websearch
    weather = websearch.historical_weather_route(q)
    if weather:
        return "web" if weather == "weather" else "recall"
    if (websearch._REFERRED_RECORD.match(q) or (previous and websearch.public_followup(q)) or
            (websearch.SPORTY.search(s) and not websearch.PERSONAL_RE.search(s) and re.search(r"\b(game|score|record|win|won)\b", s))):
        return "web"
    general_news = re.search(r"\bnews\b", s) and not re.search(r"\b(i|my|we|our|screen)\b", s)
    if not general_news and questionscope.looks_back(s) and re.search(r"\b(what was|what did i|when did i|did i see|i saw|earlier today|yesterday|last week|on my screen|remind me what)\b", s):
        return "recall"
    try:
        import websearch
        if shieldpolicy.enabled():
            return "web" if websearch.live_public_kind(q) or publicweb.public_kind(q, websearch) else "chat"
        if allow_web and websearch.classify(q):  # scores, weather, news, markets, anything live: answered from the web
            return "web"
    except Exception:
        log.exception("web route")
    return "chat"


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
_CLIP_OS = "macOS" if sys.platform == "darwin" else "Windows"
CLIP_SKIP_FEEDBACK = {
    "ignored copy": "The last copy was skipped by your capture or privacy rules.",
    "sensitive content": "The last copy matched a sensitive-text rule.",
    "app asked not to be recorded": "The source app asked Capy to skip the last copy.",
    "unreadable history permission": "Capy could not verify permission to save the last copy.",
    "busy": _CLIP_OS + " was busy. Copy the item again.",
    "clipboard changed": "The clipboard changed before Capy could save the last copy.",
    "foreground or clipboard changed": "The active window or clipboard changed during the last copy.",
    "foreground unavailable": "Capy could not identify the source window.",
    "clipboard sequence unavailable": "Capy could not verify the last copy.",
    "text too long or incomplete": "The last text copy was incomplete or exceeded the 20,000-character limit.",
    "empty or invalid text": "The last copy contained empty or unreadable text.",
    "unreadable": _CLIP_OS + " could not provide the copied item. Try copying it again.",
    "clipboard format unavailable": _CLIP_OS + " could not provide the requested clipboard format.",
    "invalid or unsupported clipboard format": "The last copy used an unsupported format or exceeded the size limit.",
    "no supported format": "The last copy did not contain a supported, enabled format.",
    "not text": "The last copy did not contain text. Check which formats are enabled.",
    "media capture disabled": "Capture for this type of item was turned off.",
    "capture disabled": "Capture was turned off during the last copy.",
    "listener unavailable": "The clipboard listener is reconnecting.",
    "clipboard unavailable": "Capy could not save the last copy. Try copying it again.",
}


def clip_capture_status(cfg, state):
    watcher = getattr(state, "clipboard_watcher", None)
    listening = getattr(watcher, "listening", False) is True
    history = cfg.get("clipboard_history", True) is True
    paused = bool(privacy_session.until(state)) or (IS_WINDOWS and bool(state.get("paused")))
    skipped = getattr(watcher, "skipped", "")
    if not history:
        reason = "Clipboard history is off."
    elif paused:
        reason = "Capture is paused."
    elif not listening:
        reason = "The clipboard listener is unavailable."
    elif skipped == "ignored copy" and isinstance(getattr(state, "clip_skip_detail", None), str):
        reason = state.clip_skip_detail
    else:
        reason = CLIP_SKIP_FEEDBACK.get(skipped, "")
    return {"history": history, "images": clip_images_enabled(cfg), "media": cfg.get("clipboard_media") is True,
            "paused": paused, "listening": listening, "reason": reason}


def clip_capture_source(cfg, state, kind):
    if privacy_session.until(state) or not cfg.get("clipboard_history", True) or (IS_WINDOWS and state.get("paused")):
        return None
    if kind == "image" and not clip_images_enabled(cfg):
        return None
    if kind in ("rich", "files") and not cfg.get("clipboard_media", False):
        return None
    fg = foreground_window()
    if not fg or not fg.get("app") or fg.get("title") in HUB_TITLES:
        return None
    why = excluded(cfg, fg, clip=True)
    if why:
        try:  # remembered (as a fixed description) so the clipboard can say why the last copy wasn't saved
            state.clip_skip_detail = clip_skip_description(why)
        except AttributeError:
            pass
        return None
    return fg


def clip_skip_description(why: str) -> str:
    """A fixed description of why `excluded` skipped a copy: never the app name, title or site it named."""
    if why == "remote support window":
        return "Remote support copies are never added to clipboard history."
    if why == "private browsing window":
        return "The last copy came from a private browsing window, so it wasn’t saved."
    if why.startswith("can't confirm"):
        return ("The last copy came from a browser window Capy couldn’t confirm isn’t private, so it wasn’t saved. "
                "Allow Capy to control your browser in System Settings › Privacy & Security › Automation.")
    if why.startswith("excluded app"):
        return "The last copy came from an app you excluded in Settings, so it wasn’t saved."
    if why.startswith("excluded website"):
        return "The last copy came from a website you excluded in Settings, so it wasn’t saved."
    if why.startswith("excluded title keyword"):
        return "The last copy came from a window whose title matches one of your excluded keywords."
    if why == "Capy Space's own window":
        return "The last copy came from Capy Space itself."
    return "The last copy was skipped by your capture or privacy rules."


def make_clip_handler(cfg, state, source=None):
    source = source or (lambda kind: clip_capture_source(cfg, state, kind))

    def store(text, kind="text", payload=None):
        epoch = privacy_session.stamp(state)
        fg = source(kind)
        if not fg or not isinstance(text, str) or len(text) > clipstore.MAX_TEXT:
            return
        import redact
        if redact.unsafe_copy(text):
            return
        with privacy_session.gate, closing(db()) as c:
            if not privacy_session.permitted(state, epoch) or privacy_session.remote(fg):
                return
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
    epoch = None

    def identity(fg):
        return tuple(fg.get(k) for k in ("hwnd", "app", "exe", "title", "url")) if fg else None

    def begin_copy():
        nonlocal origin, epoch
        epoch = privacy_session.stamp(state)
        origin = None
        own = bool(consume_skip and consume_skip())
        try:
            state.clip_skip_detail = ("The last copy was Capy’s own, so it isn’t listed twice." if own
                                      else "The last copy was skipped by your capture or privacy rules.")
        except AttributeError:
            pass
        if own:
            return True
        origin = identity(clip_capture_source(cfg, state, "text"))
        return origin is None

    def current(kind):
        fg = clip_capture_source(cfg, state, kind)
        return fg if origin and privacy_session.permitted(state, epoch) and identity(fg) == origin else None

    store = make_clip_handler(cfg, state, current)
    watcher = clipboard.ClipWatcher(store, on_item=lambda kind, text, payload: store(text, kind, payload),
                                 allow_media=lambda: current("rich") is not None,
                                 allow_images=lambda: current("image") is not None, ignore_next=begin_copy)
    if sys.platform == "darwin":
        watcher.settings = cfg
    return watcher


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
                        "app": (r["app"] or "")[:60], "text": (r["text"] or "")[:900]})
    for p in files_passages(embedder, q, k=3):
        out.append({"type": "file", "id": p["file_id"], "ts": p["mtime"], "page": p.get("page"), "kind": p.get("kind"),
                    "label": p["name"] + (f", page {p['page']}" if p.get("page") else ""), "text": p["text"][:900]})
    for m in [m for m in meetings.search(q, limit=2) if m.get("status") == "done" and m.get("score", 0) > 1]:
        mt = meetings.load(m["id"])
        out.append({"type": "meeting", "id": m["id"], "ts": mt["started"], "label": mt.get("title") or "Meeting",
                    "offset": meetings.best_moment(mt, q),
                    "text": meetings.ask_context(mt, q, budget_words=350)[:2000]})
    for k in clips_search(c, embedder, q, limit=3):
        out.append({"type": "clip", "id": k["id"], "ts": k["ts"], "label": f"copied from {k['app']}", "text": (k["text"] or "")[:700]})
    return out


def _local_time(ts) -> str:
    return datetime.fromtimestamp(float(ts)).strftime("%a %b %d %Y, %I:%M %p").replace(" 0", " ") if ts else ""


def ai_search(embedder: Embedder, tool: str, args: dict, grant_id, grant) -> list[dict]:
    """One approved search for another AI app (aiaccess.py): plain rows, text only, nothing that can change data."""
    q, limit = args["query"], args["limit"]
    with historydb.grant(grant_id, expected=grant):
        if tool == "search_screen_history":
            with closing(db()) as c:
                since = time.time() - args["days"] * 86400 if args.get("days") else None
                hits = search(c, embedder, q, limit=limit, since=since, app=args.get("app"))
                evidence = historydb.by_ids(c, "evidence", (h["id"] for h in hits))
            return [{"time": _local_time(r["ts"]), "app": r["app"] or "", "title": r["title"] or "",
                     "text": (r["text"] or "")[:900]} for r in (evidence.get(h["id"]) for h in hits) if r]
        if tool == "search_files":
            return [{"name": p["name"], "page": p.get("page"), "modified": _local_time(p.get("mtime")),
                     "text": p["text"][:1200]} for p in files_passages(embedder, q, k=max(limit, 3))[:limit]]
        if tool == "search_meetings":
            out = []
            for m in meetings.search(q, limit=limit * 2):
                if m.get("status") != "done" or len(out) >= limit:
                    continue
                historydb.check()
                mt = meetings.load(m["id"])
                out.append({"title": m.get("title") or "Meeting", "time": _local_time(mt.get("started")),
                            "people": m.get("people") or [], "text": meetings.ask_context(mt, q, budget_words=500)[:3000]})
            return out
    raise ValueError("Unknown tool.")


def life_prompt(q: str, src: list[dict]) -> str:
    kinds = {"screen": "on screen", "file": "file", "meeting": "meeting", "clip": "clipboard"}
    parts = [f"[{i}] ({kinds[s['type']]}, {datetime.fromtimestamp(s['ts']):%a %b %d %Y %H:%M}) {s['label']}\n{s['text']}"
             for i, s in enumerate(src, 1)]
    return ("You answer the user's question about their own life on this computer, using ONLY the numbered sources: things "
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


# --------------------------------------------------------------------------- deep think (Inkling 2 Mini: CPU on Windows, Metal on a Mac)

import llmbackend as _llmbackend
DEEP_DIR = ROOT / "models" / _llmbackend.DEEP["folder"]
DEEP_PORT = 18192
_deep = {"proc": None, "last": 0.0, "lock": threading.Lock()}


DEEP_MIN_RAM = 48 * 2**30  # Windows (CPU): the 18 GB model plus a 32K context, beside chat, embeddings and speech
DEEP_MIN_RAM_MAC = _llmbackend.DEEP_MIN_RAM_MAC  # a Mac (Metal): 36 GB, with a smaller context below 48 GB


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


def deep_min_ram() -> int:
    return DEEP_MIN_RAM_MAC if sys.platform == "darwin" else DEEP_MIN_RAM


def deep_ram_ok() -> bool:
    ram = total_ram()
    return ram == 0 or ram >= deep_min_ram()  # unknown: don't block (Windows PCs that shipped with it already work)


def deep_available() -> bool:
    p = DEEP_DIR / _llmbackend.DEEP["model"]
    shieldlocal.model_file(p)
    shieldpolicy.require_local_path(DEEP_DIR / "downloading")
    return (deep_ram_ok() and p.exists() and p.stat().st_size > _llmbackend.DEEP["min_bytes"]
            and not (DEEP_DIR / "downloading").exists())


def review_model_available() -> bool:
    try:
        return deep_available()
    except (OSError, ValueError):
        return False


def ensure_deep() -> str | None:
    """Start the deep-think llama-server on first use (about 18 GB of memory); it is stopped after 15 idle minutes."""
    with _deep["lock"]:
        _deep["last"] = time.time()
        if _port_open(DEEP_PORT):
            return None
        if not deep_ram_ok():
            return f"Deep think needs {deep_min_ram() // 2**30} GB of memory; this computer has {total_ram() // 2**30} GB."
        if not deep_available():
            return "Deep think isn't installed yet."
        for key in ("mmproj", "draft"):
            shieldlocal.model_file(DEEP_DIR / _llmbackend.DEEP[key])
        cmd = _llmbackend.deep_command(DEEP_DIR, DEEP_PORT, _CFG, total_ram())
        shieldlocal.engine(cmd[0], DEEP_PORT)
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


def reload_chat_model() -> bool:
    """The chat model choice changed (the smarter model on or off): stop the llama.cpp server Capy started so the next
    question loads the other model. Gives up (the service restart then applies it) if a cold start holds the lock."""
    global _llm_proc
    if not _llm_start_lock.acquire(timeout=15):
        return False
    try:
        proc = _llm_proc
        if _llm_engine[0] != "llamacpp" or proc is None or proc.poll() is not None:
            return False
        log.info("chat model choice changed: unloading it (the new one loads on the next question)")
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


def llm_idle_unload(cfg, now: float | None = None) -> bool:
    """On battery, stop the chat model server (llama.cpp) after llm_unload_on_battery_minutes (5) without a question, to
    free its memory and GPU (several GB on a Mac). It starts again on the next question, which then waits a few
    seconds for the model to load. GenieX manages this itself (--keepalive). Only a server Capy started is stopped."""
    global _llm_proc
    plugged_in = power.mode(cfg) == "full"
    # Plugged in, the model still goes after llm_unload_idle_minutes (an hour by default): an idle chat model holds
    # 5-11 GB of unified memory that the rest of the Mac could use.
    minutes = cfg.get("llm_unload_idle_minutes", 0) if plugged_in else cfg.get("llm_unload_on_battery_minutes", 5)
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


def llm_model_switch(cfg, now: float | None = None) -> bool:
    """Low-power mode turned on or off and that changes which chat model llama.cpp should run (the smaller one on a
    Mac): stop the server Capy started once it has been idle 45 s, and the next question starts the right model."""
    global _llm_proc
    proc = _llm_proc
    if proc is None or proc.poll() is not None or _llm_engine[0] != "llamacpp":
        return False
    args = list(getattr(proc, "args", None) or [])
    if "-m" not in args:
        return False
    import llmbackend
    want = llmbackend.gguf_paths(cfg)[0]
    if want is None or Path(want) == Path(args[args.index("-m") + 1]):
        return False
    if (time.time() if now is None else now) - _llm_last[0] < 45:  # never cut an answer off
        return False
    if not _llm_start_lock.acquire(blocking=False):
        return False
    try:
        if _llm_proc is not proc:
            return False
        log.info("low-power mode changed: switching the chat model to %s on the next question", Path(want).name)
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
            llm_idle_unload(cfg) or llm_model_switch(cfg)
        except Exception:
            log.exception("chat model idle unload")


DEEP_WORDS = re.compile(r"\b(think (hard|carefully|deeply|it through)|deep think|step by step|take your time|prove|derive|"
                        r"design (a|an|the)|architecture|debug this|why exactly)\b", re.I)


# --------------------------------------------------------------------------- "Hey Capy" wake word (wakeword.py)

WAKE = WakeWord()


# --------------------------------------------------------------------------- "Do it for me" agent hooks

_agent_start_lock = threading.Lock()


def start_agent(task, cfg, embedder, careful=False, *, overrides=None, recipe=None):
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
        if recipe:  # a saved recipe guides the planner; each change still waits for Approve
            import recipes
            context["recipe"] = recipes.guide(recipe)
        agent.CURRENT = InteractiveRun(task, context)
        return agent.CURRENT


def agent_ctx(cfg, embedder, careful: bool = False) -> dict:
    def think(system, messages):
        system += capyguide.style(cfg) + " Keep the exact tool JSON format. Apply the style only to user-facing text."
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
        url, model = f"http://127.0.0.1:{DEEP_PORT}/v1", _llmbackend.DEEP["alias"]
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
        return result(f"Your files are locked. Unlock with {capyguide.unlock_name()} to ask about them.", "locked")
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
        # The file's name often holds the subject ("lease.pdf: Rent is due on the 1st"), so the model sees it too.
        # Only the quoted sentence itself reaches the answer.
        options = {}
        for sentence, n in quotes.items():
            name = Path(passages[n - 1].get("name") or "").name[:60]
            options[f"{name}: {sentence}" if name else sentence] = sentence
        chosen = decide(part, [decline, *options], work)
        if LOCK.locked(cfg):
            return locked()
        chosen = options.get(chosen, chosen)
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


_FEE_WORDS = re.compile(r"\b(?:fees?|costs?|pric(?:e|ing)|charg(?:e[sd]?|ing))\b", re.I)
_MONEY = re.compile(r"[$€£]\s*\d|\b\d[\d,.]*\s*(?:dollars|euros|pounds)\b", re.I)
# Words a request starts with. They are capitalized there but name nothing.
_OPENERS = {"Find", "Show", "Tell", "Give", "List", "Check", "Look", "Search", "Read", "Quote", "Explain", "Please", "Do", "Does",
            "Did", "Is", "Are", "Was", "Were", "Can", "Could", "Will", "Would", "Should", "Has", "Have", "In", "On", "At", "From",
            "For", "My", "Our"}


def _file_choices(question, sentences):
    """The excerpts that could answer, or None. "How much is the deposit?" rarely meets the word "fee" in a document,
    so an amount of money answers it, and without one the question is matched as an ordinary one."""
    if re.search(r"\bhow much\b", question, re.I) and not _FEE_WORDS.search(question):
        return (_ranked_choices(question, sentences, amount=True) or
                _ranked_choices(re.sub(r"\bhow much\b", "what", question, flags=re.I), sentences))
    return _ranked_choices(question, sentences)


def _ranked_choices(question, sentences, amount=False):
    """Rank excerpts, preserving file numbers. Match paraphrases and keep contradictory scalar values visible."""
    def words(text):
        text = text.lower()
        for label, pattern in _FILE_RELATIONS:
            text = re.sub(pattern, label, text)
        return set(re.findall(r"\w+", text)) - STOPWORDS - QUESTION_WORDS - {"s", "pdf", "indexed"}
    terms = words(question)
    fields = {key for key, _ in _FILE_RELATIONS} & terms
    names = set(re.findall(r"\b[A-Z][\w-]+", question)) - {"Who", "What", "Where", "When", "Which", "How", "Why", "According", "The"}
    opener = re.match(r"\W*([\w-]+)", question)
    if opener and opener[1] in _OPENERS:
        names.discard(opener[1])
    ranked = []
    for sentence, n, name in sentences:
        body = words(sentence)
        if amount and _MONEY.search(sentence) and body & (terms - fields):
            body.add("fee")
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


# --------------------------------------------------------------------------- hub: helpers, triggers, chat

HELPERS: dict[str, subprocess.Popen] = {}
FILE_INDEX_THREAD: threading.Thread | None = None
HELPER_SCRIPTS = {"clicktodo": "clicktodo.py", "livecaptions": "livecaptions.py", "fileindex": "fileindex.py", "clippicker": "clippicker.py",
                  "toolkeys": "toolkeys.py", "snippets": "snippets_win.py"}
HELPER_PORTS = {"clicktodo": 18201, "livecaptions": 18202}
HELPER_LOCKS = {"clicktodo": 18201, "livecaptions": 18202, "fileindex": 18203, "clippicker": 18206,
                "snippets": 18217}  # single-instance ports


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
HOTKEY_KEYS = ("hub_hotkey", "clicktodo_hotkey", "captions_hotkey", "files_hotkey", "minibar_hotkey", "clipboard_hotkey",
               "screenshot_hotkey", "scrollshot_hotkey")
# The Mac app registers its own shortcuts from these keys (see macos/Sources/CapyCore/HotkeySpec.swift, which holds the
# same defaults). Settings saves them here and then asks the app to register them again. A new install has three on:
# ⌥Space for Capy, ⌃⌥V for the clipboard and ⇧⌘S for screenshots (Shottr's keys). The rest are a Settings choice (the launcher's old
# ⌃⌥Space is macOS's own "Select next source in Input menu").
MAC_HOTKEY_DEFAULTS = {"mac_hotkey": "option+space", "mac_clipboard_hotkey": "ctrl+option+v",
                       "mac_minibar_hotkey": "off", "mac_captions_hotkey": "off",
                       "mac_clicktodo_hotkey": "off", "mac_screenshot_hotkey": "shift+cmd+s",
                       "mac_scrollshot_hotkey": "off"}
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
    # A tool that keeps its shortcut in one of these keys (the clipboard, the launcher) is that same shortcut, not a clash.
    owner = {t.config_keys[toolbox.MAC]: t.id for t in toolbox.tools(toolbox.MAC) if t.config_keys.get(toolbox.MAC)}
    tool_keys = {b[2]: (b[0], b[1]) for b in toolbox._bindings({**cfg, **changed}, toolbox.MAC)
                 if b[0] not in MAC_HOTKEY_DEFAULTS}
    clash = next((v for k, v in changed.items() if v != "off" and v in tool_keys and tool_keys[v][0] != owner.get(k)), None)
    if clash:
        return {**current, "error": f"{toolbox.label(clash, toolbox.MAC)} is already used by {tool_keys[clash][1]} in Toolbox."}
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
        return toolbox.is_on(cfg, "clipboard") and cfg.get("clipboard_hotkey", "ctrl+shift+c") not in ("off", "", None)
    if name == "toolkeys":
        return bool(toolbox.bindings(cfg, toolbox.WIN))
    if name == "snippets":  # Snippets' own switch (Tools > Snippets) decides whether its keyboard hook is installed
        return cfg.get("snippets_helper", True) is not False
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
    "history_max_gb": (int, 0, 10000), "history_compact_days": (int, 0, 3650),
    "capy_personality": (str, None, None),
    "writing_style": (int, 0, 32),
    "llm_adaptive": (bool, None, None),
    "llm_context_tokens": (int, 4096, 32768), "llm_threads": (int, 0, 128), "llm_smart": (bool, None, None),
    "exclude_processes": (list, None, None), "exclude_title_keywords": (list, None, None), "app_history_rules": (list, None, None),
    "screenshots": (bool, None, None), "screenshot_save": (bool, None, None), "screenshot_history": (bool, None, None),
    "screenshot_folder": (str, None, None),
    "clicktodo": (bool, None, None), "livecaptions": (bool, None, None), "fileindex": (bool, None, None), "files_index_code": (bool, None, None), "screenshot_search": (bool, None, None),
    "files_roots": (list, None, None), "captions_translate_to": (str, None, None), "captions_source": (str, None, None),
    "meetings_detect": (str, None, None), "meetings_detect_ignore": (list, None, None), "meetings_autostop": (bool, None, None),
    "power_save": (bool, None, None), "power_pause_history_on_saver": (bool, None, None), "power_low_percent": (int, 5, 60), "low_power": (str, None, None),
    "exclude_private": (bool, None, None), "exclude_sites": (list, None, None), "redact_secrets": (bool, None, None),
    "lock_with_hello": (bool, None, None), "lock_minutes": (int, 0, 240),
    "meetings_detect_browsers": (bool, None, None), "meetings_speakers": (bool, None, None), "meetings_calendar": (bool, None, None), "dnd": (bool, None, None), "theme": (str, None, None), "hub_style": (str, None, None),
    "density": (str, None, None), "text_size": (str, None, None),
    "shield_web": (bool, None, None), "web_auto": (bool, None, None), "web_home_city": (str, None, None), "web_units": (str, None, None),
    "web_teams": (list, None, None), "web_topics": (list, None, None), "web_brave_key": (str, None, None),
    "sim_auto": (bool, None, None), "sim_proposer": (str, None, None), "sim_mode": (str, None, None),
    "capy_memory": (bool, None, None), "capy_learn": (bool, None, None),
    "briefing_auto": (bool, None, None), "briefing_time": (str, None, None), "recap_evening": (bool, None, None), "recap_time": (str, None, None), "nudges": (bool, None, None), "engine_watch": (bool, None, None),
    "promises": (bool, None, None), "promises_meetings": (bool, None, None), "promises_screen": (bool, None, None),
    "promises_notify": (bool, None, None),
    "screen_aware": (bool, None, None),
    "activity_quiet_hours": (bool, None, None),
    "backup_folder": (str, None, None), "model_updates": (bool, None, None), "clipboard_history": (bool, None, None),
    "clipboard_media": (bool, None, None), "clipboard_images": (bool, None, None),
    "clipboard_auto_paste": (bool, None, None),
    "clipboard_poll_ms": (int, 100, 2000), "clipboard_skip_types": (list, None, None), "clipboard_preview": (bool, None, None),
    "wake_word": (bool, None, None), "voice_name": (str, None, None), "deep_draft": (bool, None, None),
}
PREF_CHOICES = {"capy_personality": ("partner", "companion", "operator"),
                "low_power": ("auto", "on", "off"), "meetings_detect": ("ask", "auto", "off"), "captions_source": ("system", "mic"), "theme": ("auto", "dark", "light"),
                "density": ("comfortable", "compact"), "text_size": ("standard", "large", "larger"),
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
    import llmbackend
    out["smart_model_supported"] = llmbackend.smart_supported()
    out["smart_model_installed"] = out["smart_model_supported"] and llmbackend.smart_installed()
    tier = llmbackend.smart_tier() if out["smart_model_installed"] else None
    offer = llmbackend.smart_offer() if out["smart_model_supported"] else None
    out["smart_model_name"] = (tier or offer or {}).get("label")
    out["smart_model_upgrade"] = bool(tier and tier.get("legacy") and offer) and offer["label"]
    out["llm_smart"] = cfg.get("llm_smart") is not False
    out["deep_model_supported"] = llmbackend.deep_supported_mac()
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
        if k == "shield_web" and type(v) is not bool:
            continue
        if k == "lock_minutes" and (not re.fullmatch(r"[0-9]{1,3}", str(v)) or int(v) > 240):
            continue  # Only an explicit zero selects a session-length grant.
        if typ is int:
            v = max(lo, min(hi, int(v)))
        elif typ is bool:
            v = bool(v)
        elif typ is list:
            v = [str(x).strip()[:200] for x in (v or []) if str(x).strip()][:200]
            if k == "app_history_rules" and len(app_history_rules({k: v})) != len(v):
                raise ValueError("Enter each app or website once as Name | seconds between checks (or blank) | days to keep.")
            if k == "files_roots":
                v = [p for p in v if Path(p).is_dir()]
                if not v and sys.platform != "darwin":
                    v = None
        elif typ is str:
            v = str(v)[:400 if k in ("backup_folder", "screenshot_folder") else 80 if k in ("web_home_city", "web_brave_key") else 40].strip()
            if k in PREF_CHOICES and v not in PREF_CHOICES[k]:
                continue
            if k in ("backup_folder", "screenshot_folder") and v and not Path(v).expanduser().is_dir():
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
        if "llm_smart" in changed:
            reload_chat_model()
        for name in ("clicktodo", "livecaptions", "fileindex"):
            if name in changed or (name == "fileindex" and {"files_roots", "files_index_code", "power_save", "power_low_percent", "low_power"} & changed.keys()) or \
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

    storage = {"screen history (encrypted)": frame_storage_bytes(FRAMES), "search index": (DB_PATH.stat().st_size if DB_PATH.exists() else 0)
               + ((DATA / "files.db").stat().st_size if (DATA / "files.db").exists() else 0),
               "AI models": directory_bytes(ROOT / "models")}
    errors = []
    try:
        lines = log_tail(DATA / "myrecall.log", 400)
        errors = [l[:220] for l in lines if " ERROR " in l or " WARNING " in l][-5:]
    except OSError:
        pass
    import memguard
    memory = memguard.GUARD.status() if memguard.GUARD is not None else None
    startup = {k: HEALTH[k] for k in ("listening_s", "chat_model_load_s", "first_word_s") if k in HEALTH}
    return {"components": procs, "restarts": HEALTH["restarts"], "startup": startup, "first_word": first_word_summary(),
            "uptime": round(time.time() - HEALTH.get("started", time.time())),
            "memory": memory, "power": power.describe(cfg),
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
    """One Click to Do action for the Mac overlay. Text actions stream plain text. "Calendar" answers JSON: with
    "direct": true the event itself ({"title", "start", "end", "location", "notes"}) for the app to show you and,
    once you confirm, save to Calendar; otherwise after opening it as an .ics in the calendar app for review."""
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
            if body.get("direct") is True:
                shieldpolicy.require_unprotected()
                return handler._json(clickactions.event_fields(ev))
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
        if k in ("clipboard_hotkey", "screenshot_hotkey", "scrollshot_hotkey") and v == "off" and v != cfg.get(k):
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


def toolbox_publish(cfg: dict) -> None:
    """Write the Toolbox shortcuts the native side registers (data/toolbox-<platform>.json)."""
    try:
        toolbox.publish(cfg, DATA, toolbox.platform_name())
    except OSError as e:
        log.warning("toolbox: couldn't publish shortcuts (%s)", e)


def toolbox_report(cfg: dict) -> dict:
    """Settings › Toolbox: every tool, its switch and shortcuts, clashes, and shortcuts another app holds."""
    platform = toolbox.platform_name()
    report = toolbox.state(cfg, platform)
    failed = []
    if platform == toolbox.WIN:
        try:
            failed = json.loads((DATA / "toolbox-hotkeys.json").read_text(encoding="utf-8")).get("failed") or []
        except (OSError, ValueError, AttributeError):
            pass
        failed += [k for k in hotkey_report(cfg)["failed"] if k == cfg.get("clipboard_hotkey")]
    report["failed"] = [k for k in failed if isinstance(k, str)]
    return report


# --------------------------------------------------------------------------- window snapping and layouts
# The Mac app snaps windows and keeps layouts itself (WindowSnapper.swift); the server only stores its switches.
# On Windows, Snap is built in and windowlayouts.py adds saved layouts.
WINDOW_OPTIONS = {"mac_window_drag_snap": True, "window_layouts_autorestore": True,
                  # The window switcher's (WindowSwitcher.swift, WindowSwitcherSettings.fromConfig).
                  "mac_switcher_previews": True, "mac_switcher_offscreen": True}


def window_options(cfg: dict) -> dict:
    """The snapping switches Settings shows, read with the rest of /api/hub/prefs (no extra request on open)."""
    return {k: cfg.get(k, d) is not False for k, d in WINDOW_OPTIONS.items()}


def window_layouts_autorestore(cfg: dict) -> bool:
    tool = "snap" if sys.platform == "darwin" else "window-layouts"
    return toolbox.is_on(cfg, tool) and cfg.get("window_layouts_autorestore", True) is not False


def window_layouts_report(cfg: dict, message: str | None = None) -> dict:
    import windowlayouts
    layouts = windowlayouts.instance()
    report = layouts.report(message) if layouts and IS_WINDOWS else {"platform": sys.platform, "layouts": []}
    report.update(window_options(cfg))
    report["on"] = toolbox.is_on(cfg, "snap" if sys.platform == "darwin" else "window-layouts")
    if message and "message" not in report:
        report["message"] = message
    return report


def window_layouts_action(cfg: dict, body: dict) -> dict:
    """Settings › Window snapping: {"action": "save" | "restore" | "delete" | "options", "id": ..., <option>: bool}."""
    import windowlayouts
    action = str(body.get("action") or "")
    if action == "options":
        changes = {k: body[k] for k in WINDOW_OPTIONS if isinstance(body.get(k), bool)}
        if changes:
            with _PREF_LOCK:
                _persist_prefs(cfg, changes)
        return window_layouts_report(cfg)
    layouts = windowlayouts.instance()
    if layouts is None or not IS_WINDOWS:
        return window_layouts_report(cfg, "The Mac app saves and restores layouts itself.")
    layout_id = str(body.get("id") or "")[:64] or None
    if action == "save":
        return window_layouts_report(cfg, layouts.save())
    if action == "restore":
        return window_layouts_report(cfg, layouts.restore(layout_id))
    if action == "delete" and layout_id:
        return window_layouts_report(cfg, layouts.remove(layout_id))
    return {**window_layouts_report(cfg), "error": "Unknown layout action."}


def toolbox_save(cfg: dict, body: dict) -> dict:
    platform = toolbox.platform_name()
    before = (toolbox.is_on(cfg, "clipboard"), cfg.get("clipboard_hotkey"))
    with _PREF_LOCK:
        result = toolbox.save(cfg, body, platform, _persist_prefs)
    if "error" in result:
        return result
    toolbox_publish(cfg)
    if platform == toolbox.WIN and IS_WINDOWS:
        start_helper("toolkeys", cfg)
        if before != (toolbox.is_on(cfg, "clipboard"), cfg.get("clipboard_hotkey")):
            start_helper("clippicker", cfg)
        time.sleep(1)  # let them register so the reply can name shortcuts another app holds
    return toolbox_report(cfg)


def toolbox_export(cfg: dict) -> dict:
    """Settings › Toolbox › Export setup: shortcuts, snippets and window layouts, for another Mac or PC."""
    import toolboxsetup
    return toolboxsetup.export(cfg, DATA, toolbox.platform_name())


def toolbox_import(cfg: dict, body: dict) -> dict:
    """Settings › Toolbox › Import setup: {"setup": <exported file>, "apply": bool, "parts": [...]}.

    Without "apply" the reply is a preview and nothing changes. With it, the chosen parts are imported and the
    shortcuts registered again, the same way a save from Settings does."""
    import toolboxsetup
    platform = toolbox.platform_name()
    parts = body.get("parts", list(toolboxsetup.PARTS))
    if not isinstance(parts, list) or not all(p in toolboxsetup.PARTS for p in parts):
        return {"error": "Choose shortcuts, snippets or window layouts to import."}
    try:
        if body.get("apply") is not True:
            return {"preview": toolboxsetup.preview(cfg, DATA, platform, body.get("setup"))}
        before = {k: cfg.get(k) for k in HOTKEY_KEYS} | {"clip": toolbox.is_on(cfg, "clipboard")}
        with _PREF_LOCK:
            result = toolboxsetup.apply(cfg, DATA, platform, body.get("setup"), _persist_prefs, parts)
    except toolboxsetup.SetupError as e:
        return {"error": str(e)}
    except (OSError, ValueError) as e:
        log.warning("toolbox import failed: %s", e)
        return {"error": "Couldn’t finish importing that setup. Check Settings › Toolbox, then try again."}
    if "shortcuts" in parts:
        toolbox_publish(cfg)
        if platform == toolbox.WIN and IS_WINDOWS:
            after = {k: cfg.get(k) for k in HOTKEY_KEYS} | {"clip": toolbox.is_on(cfg, "clipboard")}
            moved = {k for k in after if after[k] != before[k]}
            owners = {"clipboard_hotkey": "clippicker", "clip": "clippicker", "captions_hotkey": "livecaptions",
                      "hub_hotkey": "clicktodo", "clicktodo_hotkey": "clicktodo", "files_hotkey": "clicktodo"}
            for helper in ["toolkeys", *sorted({owners[k] for k in moved if k in owners})]:
                start_helper(helper, cfg)
            time.sleep(1)
    return {"import": result, "toolbox": toolbox_report(cfg)}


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


# Keep the factual window prompt independent of chat style and planning advice.
CAPY_CORE = ("You are the assistant in Capy Space. Answer the question directly in plain language. "
             "Use concrete details and structure only where they help. Omit stock openings, repeated summaries, "
             "emojis, and closing offers unless the user asks for that style. State uncertainty plainly. "
             "Only say an action succeeded when you have a result confirming it.")
CAPY = (CAPY_CORE + " Your name is Capy. Answer straightforward questions immediately. "
        "Separate evidence from assumptions. A draft is never a sent message. "
        "For questions about Capy Space, you can suggest searching indexed files, screen history, meeting notes, "
        "clipboard history, using public web answers or voice chat. Do it for me asks before desktop changes. "
        "Mention these features only when relevant.")


def stream_chat(cfg, messages: list, write, system: str | None = None, limit: int = 4000, deep: bool = False,
                max_tokens: int = 900, ordinary_chat: bool = False, notice=None):
    import llmbackend
    asked = time.perf_counter()
    if ordinary_chat:
        context = min(8192, llmbackend.llama_context(cfg)) if llmbackend.choose(cfg) == "llamacpp" else 8192
        messages = shieldlocal.recent_chat(messages[-12:], context, max_tokens)
        limit = None  # already fitted to the model's context
        if notice and shieldlocal.was_cut(messages):
            notice("Your message was too long to read in full, so this answer uses its beginning and end.")
    system = system or (chat_system() + capyguide.style(cfg))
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
        if tm.get("first"):
            if "first_word_s" not in HEALTH:  # the first answer since start, model load included
                HEALTH["first_word_s"] = round(t0 - asked + tm["first"], 2)
            record_first_word(t0 - asked + tm["first"])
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
    def open_promises():
        return promises.for_briefing() if cfg.get("promises", True) else []
    return {"unlocked": lambda: not LOCK.locked(cfg), "day_summary": lambda: day_summary(cfg), "reminders": reminders,
            "promises": open_promises, "promise_target": promises.target_name, "recap_headline": lambda: recap_headline(cfg),
            "llm": lambda p: llm_once(cfg, p), "name": lambda: capymem.profile().get("name") if cfg.get("capy_memory", True) else ""}


def recap_headline(cfg) -> str | None:
    """Day in review's one line for the evening notification (counts and app names only), or None while locked."""
    import recap
    grant = LOCK.grant_id(cfg)
    if grant is None:
        return None
    with historydb.grant(lambda: LOCK.grant_id(cfg), expected=grant), closing(db()) as c:
        return recap.build(c, None, historydb=historydb, meeting_list=meetings.all_meetings(),
                           promise_items=promises.load()["items"])["headline"]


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
            return {"reply": f"My memory is locked. Unlock Capy Space with {capyguide.unlock_name()} and ask again."}
        pub = capymem.public()
        p, items = pub["profile"], pub["items"]
        lines = ([f"Your name: {p['name']}"] if p.get("name") else []) + ([f"Home: {p['city']}"] if p.get("city") else []) + \
                ([f"Teams: {', '.join(p['teams'])}"] if p.get("teams") else []) + [i["text"].rstrip(".") for i in items[:15]]
        if not lines:
            return {"reply": "I don't remember anything about you yet. Tell me things like “remember that I prefer metric units” "
                             "or “my team is the Lakers”, and I'll keep them here on this " + ("Mac." if sys.platform == "darwin" else "PC.")}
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
    body = json.dumps({"model": _llmbackend.DEEP["alias"], "messages": msgs, "max_tokens": 4096, "stream": True,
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

    def known_names():
        """People from your meetings: Capy Shield hides their names from cloud models."""
        import people
        return [p["name"] for p in people.directory(meetings.all_meetings())]

    return {"cfg": cfg, "data": DATA, "unlocked": unlocked, "grant_id": grant_id, "semantic": semantic, "known_names": known_names,
            "local_llm": local_llm, "ocr_lines": ocr_lines, "pick_file": lambda: pick_path("send-file")}


class _GlobalsView:
    """Attribute access to this module's globals, looked up on use (so a patched function is the one called)."""
    __slots__ = ("_globals",)

    def __init__(self, namespace):
        self._globals = namespace

    def __getattr__(self, name):
        try:
            return self._globals[name]
        except KeyError:
            raise AttributeError(name) from None


def make_handler(cfg, state: State, embedder: Embedder, token: str, stop: threading.Event):
    import chatarchive
    import cliproutes
    import devicechecks
    import macselection
    import getroutes
    import postroutes
    utilities = utility_context(cfg, embedder, stop)
    device_checks = devicechecks.DeviceChecks(grant_id=utilities["grant_id"], stop=stop)
    selections = macselection.Selections(DATA) if sys.platform == "darwin" else None
    # Route modules (getroutes, postroutes, cliproutes and the ones postroutes hands on to) get the handler's state
    # here and read module globals through app_globals.
    env = types.SimpleNamespace(cfg=cfg, embedder=embedder, utilities=utilities, state=state, stop=stop, token=token,
                                selections=selections, device_checks=device_checks)
    import aiaccess
    aiaccess.configure(DATA, encrypt, decrypt)
    import shieldlabels
    shieldlabels.configure(DATA, encrypt, decrypt)
    import browserpages
    env.pages = browserpages.configure(DATA)

    def page_arrived(receipt, question):
        """The browser extension sent a page: open Capy with it attached (hub-voice.js reads the inbox)."""
        import hubwin
        HUB_INBOX.append({"nav": "page", "page": receipt, "question": question, "t": time.time()})
        del HUB_INBOX[:-10]
        threading.Thread(target=hubwin.show_hub, args=(cfg, "home"), daemon=True).start()

    page_ctx = {"grant_id": utilities["grant_id"], "deliver": page_arrived}

    def ai_prompt():
        """A request from another AI app is waiting: open Capy Shield, where you answer it."""
        import hubwin
        if IS_WINDOWS and not hubwin.OVERLAY_EXE.exists():
            HUB_INBOX.append({"nav": "capyshield", "t": time.time()})
        threading.Thread(target=hubwin.show_hub, args=(cfg, "capyshield"), daemon=True).start()

    ai_ctx = {"show_prompt": ai_prompt, "grant_id": utilities["grant_id"], "stop": stop,
              "protected": shieldpolicy.enabled, "known_names": utilities["known_names"],
              "run": lambda tool, args, grant: ai_search(embedder, tool, args, utilities["grant_id"], grant)}
    app_globals = _GlobalsView(globals())

    class H(http.server.BaseHTTPRequestHandler):
        def _local_client(self, method):
            import shieldclient
            with foreground.request():
                return shieldclient.handle(self, method, utilities["unlocked"],
                    lambda msgs, limit, allowed: trustedlocal.chat(cfg, ROOT, ensure_llm, lambda: _llm_proc, allowed, msgs, limit))

        def do_GET(self):
            if self.path.startswith(aiaccess.BASE + "/"):
                return aiaccess.handle(self, "GET", ai_ctx)
            if self.path.startswith("/shield/v1/"):
                return self._local_client("GET")
            if self.path.startswith(browserpages.BASE + "/"):
                return browserpages.handle(self, "GET", page_ctx)
            return self._get()

        def do_POST(self):
            if self.path.startswith(aiaccess.BASE + "/"):
                return aiaccess.handle(self, "POST", ai_ctx)
            if self.path.startswith("/shield/v1/"):
                return self._local_client("POST")
            if self.path.startswith(browserpages.BASE + "/"):
                return browserpages.handle(self, "POST", page_ctx)
            return self._post()

        def do_OPTIONS(self):
            return browserpages.preflight(self)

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
                    recorder = meetings.REC
                    with recorder.lock:
                        recording, notes = bool(recorder.current), len(recorder.processing)
                    with closing(db()) as history:
                        newest = history.execute("SELECT max(ts) FROM frames").fetchone()[0]
                    return self._json({**screen_history_status(cfg, state, newest),
                                       "recording": recording, "meeting_jobs": notes})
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
            if u.path == "/api/snippets" or u.path.startswith("/api/snippets/"):
                return self._snippets("GET", u)
            if (LOCKED_PATHS.match(u.path) or LOCKED_EXTRA.match(u.path)) and LOCK.locked(cfg):
                return self._json({"locked": True, "error": "Capy Space is locked"}, 423)
            with foreground.http_request("GET", u.path):
                if u.path == "/api/clips" or u.path.startswith("/api/clips/"):
                    return self._clipboard("GET", u, qs)
                if u.path in ("/api/recently-deleted", "/api/recipes"):
                    import trashroutes
                    return trashroutes.get(self, u, qs, env, app_globals)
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
                    elif action.get("action") == "keep":  # Ask Capy keeps each regular chat as it goes
                        result = chatarchive.keep_chat(DATA, action.get("id"), action.get("title"), action.get("messages"),
                                                       encrypt, decrypt, historydb.check)
                    elif action.get("action") == "rename":
                        result = chatarchive.rename_chat(DATA, action.get("id"), action.get("title"),
                                                         encrypt, decrypt, historydb.check)
                    elif action.get("action") == "pin":
                        result = chatarchive.pin_chat(DATA, action.get("id"), action.get("pinned"),
                                                      encrypt, decrypt, historydb.check)
                    elif action.get("action") == "delete":
                        with closing(db()) as c:  # kept in Recently deleted for 7 days
                            recentlydeleted.trash_chat(c, DATA, action.get("id"), encrypt, historydb.check)
                        result = {"ok": True}
                    else:
                        return self._json({"error": "Choose save, keep, rename, pin or delete."}, 400)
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

        def _snippets(self, method, u):
            import snippetroutes
            # A watcher can still type a snippet while Capy is locked; seeing or changing the list needs unlocking.
            if u.path not in snippetroutes.UNLOCKED_PATHS and LOCK.locked(cfg):
                if method == "POST":
                    return self._deny_post(423, b'{"locked":true,"error":"Capy Space is locked"}', "application/json")
                return self._json({"locked": True, "error": "Capy Space is locked"}, 423)
            return snippetroutes.handle(self, method, u, env, app_globals)

        def _clipboard(self, method, u, qs):
            return cliproutes.handle(self, method, u, qs, env, app_globals)

        def _get_route(self, c, u, qs):
            return getroutes.get(self, c, u, qs, env, app_globals)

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
            if u.path.startswith("/api/snippets/"):
                return self._snippets("POST", u)
            with foreground.http_request("POST", u.path):
                if u.path.startswith("/api/clips/"):
                    return self._clipboard("POST", u, {})
                return self._post_route(None, u)

        def _post_route(self, c, u):
            return postroutes.post(self, c, u, env, app_globals)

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
        threading.Thread(target=screenshots.run, args=(cfg, stop), name="screenshots", daemon=True),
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
    HEALTH["listening_s"] = round(time.monotonic() - _STARTED, 2)
    log.info("listening %.2f s after start", HEALTH["listening_s"])
    if native_ready:
        notify_host("CAPY_READY " + token)
    threads.append(threading.Thread(target=srv.serve_forever, name="web", daemon=True))
    for t in threads:
        t.start()
    toolbox_publish(cfg)
    for name in HELPER_SCRIPTS:
        start_helper(name, cfg)
    threading.Thread(target=watchdog, args=(cfg, embedder, stop), name="watchdog", daemon=True).start()
    meetings.speakers.configure(ROOT / "models")  # voice labels in meeting notes (off until the model is installed)
    if sys.platform == "darwin":  # the menu-bar app shows the offer and the notices (CallPromptPanel.swift)
        import hubmac
        meetings.configure(cfg, encrypt, decrypt, DATA, ensure_llm, prompt=hubmac.call_prompt,
                           quiet=lambda: quiet(cfg), notify=hubmac.call_notice)
        threading.Thread(target=hubmac.watch_menubar, args=(stop, lambda: menubar_state(cfg, state)),
                         name="menubar-push", daemon=True).start()
    else:
        meetings.configure(cfg, encrypt, decrypt, DATA, ensure_llm,
                           prompt=lambda app: trigger_helper("clicktodo", "callprompt " + app), quiet=lambda: quiet(cfg))
    threading.Thread(target=meetings.REC.resume_unfinished, name="meeting-resume", daemon=True).start()
    threading.Thread(target=LOCK.check, name="hello-check", daemon=True).start()
    if IS_WINDOWS or sys.platform == "darwin":  # call detection: WASAPI sessions (calls.py) or Core Audio (calls_mac.py)
        threading.Thread(target=meetings.WATCH.run, args=(stop,), name="call-watch", daemon=True).start()
    import windowlayouts
    window_layouts = windowlayouts.configure(DATA, lambda: window_layouts_autorestore(cfg), log=log.info)
    if IS_WINDOWS:  # saved layouts come back when their monitors do (the Mac app watches displays itself)
        threading.Thread(target=window_layouts.watch, args=(stop,), name="window-layouts", daemon=True).start()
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
        grant = utility_context(cfg, None, stop)["grant_id"]
        threading.Thread(target=WAKE.run, args=(cfg, stop, on_wake, grant), name="wakeword", daemon=True).start()
    import websearch
    threading.Thread(target=websearch.keep_fresh, args=(lambda: cfg, stop), name="web-fresh", daemon=True).start()
    try:  # SIM's background rounds are an extra: a missing or broken sim.py must not stop Capy Space from starting
        import sim
    except Exception:
        log.exception("SIM is unavailable; Capy Space runs without self-improvement rounds")
    else:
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
    import alertroutes  # "tell me when…": web pages and windows Capy is watching
    threading.Thread(target=alertroutes.configure(cfg, sys.modules[__name__]).run, args=(stop,), name="alerts", daemon=True).start()
    import keepawake  # toolbox: keep the computer awake by hand or by rule (downloads, apps, presenting)
    threading.Thread(target=keepawake.loop, args=(lambda: cfg, stop), name="keep-awake", daemon=True).start()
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
    import backup_schedule
    import snippet_sync
    threading.Thread(target=snippet_sync.run, name="snippet-library", daemon=True,
                     args=(backup_ctx(cfg, lambda: LOCK.grant_id(cfg)), stop)).start()
    threading.Thread(target=backup_schedule.run, name="scheduled-backup", daemon=True,
                     args=(backup_ctx(cfg, lambda: LOCK.grant_id(cfg)), cfg, stop)).start()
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
