"""Screenshot search: find a screenshot by the words in it, from the launcher.

Watches the folders the operating system saves screenshots to (the location set in the macOS Screenshot app, or
Pictures\\Screenshots on Windows), reads each new screenshot with on-device OCR (Vision on a Mac, Windows OCR on a
PC), blanks out recognised secrets in the stored words (redact.py, the same rules as screen history) and keeps the
words in a full-text index, screenshots.db. On a Mac that file is SQLCipher with the Keychain key, like every other
Capy index. Nothing leaves the machine and the screenshots themselves are never copied.

The launcher searches it when a request names a screenshot ("the screenshot with the tracking number").

This is separate from file search on purpose: screenshots are found even when file search is off or does not cover
the Desktop, they need no embedding model, and a pass costs one folder listing when nothing is new.
"""
from __future__ import annotations

from contextlib import contextmanager
import io
import logging
import os
from pathlib import Path
import plistlib
import re
import sys
import threading
import time

from PIL import Image

import capydb
import macpool
from osenv import profile_root

log = logging.getLogger("screenshots")
DATA = profile_root() / "data"
DB_NAME = "screenshots.db"

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
MAX_BYTES = 60 * 1024 * 1024
OCR_SIDE = 4000          # larger shots are halved before OCR (same as the file index)
BATCH = 20               # screenshots read per pass before the next folder listing
INTERVAL = 20            # seconds between folder listings
SAVER_BATCH = 3          # on battery saver, read only a few per pass so a backlog doesn't drain the battery
CLOUD_ONLY = 0x400000 | 0x40000 | 0x1000  # Windows: online-only placeholders are never downloaded to be read
HIDDEN_SYSTEM = 0x2 | 0x4

# Default names of screenshots on macOS, Windows, GNOME, KDE and the common capture apps, in the languages macOS and
# Windows ship. Matched at the start of the file name. A folder named "Screenshots" counts every image in it.
NAME = re.compile(
    r"^(?:screen ?shot|screen ?capture|cleanshot|snip|snagit|shottr|capture d.(?:é|e)cran|bildschirmfoto|"
    r"captura de pantalla|captura de ecr(?:ã|a)|schermata|istantanea|schermafbeelding|skjermbilde|sk(?:ä|a)rmbild|"
    r"sk(?:æ|ae)rmbillede|n(?:ä|a)ytt(?:ö|o)kuva|zrzut ekranu|sn(?:í|i)mek obrazovky|képernyőkép|ekran (?:görüntüsü|resmi)|"
    r"снимок экрана|скриншот|στιγμιότυπο|スクリーンショット|截屏|截图|螢幕截圖|屏幕快照|스크린샷|ภาพหน้าจอ|ảnh chụp màn hình)",
    re.I)
SHOT_DIR = re.compile(r"^(?:screen ?shots?|screen ?captures?|captures d.(?:é|e)cran|bildschirmfotos|"
                      r"capturas de pantalla|スクリーンショット|截图|屏幕截图|스크린샷)$", re.I)

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS shots (
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT NOT NULL, folder TEXT NOT NULL,
  size INTEGER NOT NULL, mtime REAL NOT NULL, width INTEGER, height INTEGER,
  text TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'ok', indexed_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS shots_by_mtime ON shots(mtime);
CREATE VIRTUAL TABLE IF NOT EXISTS shots_fts USING fts5(text, name, content='shots', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS shots_ai AFTER INSERT ON shots BEGIN
  INSERT INTO shots_fts(rowid, text, name) VALUES (new.id, new.text, new.name); END;
CREATE TRIGGER IF NOT EXISTS shots_ad AFTER DELETE ON shots BEGIN
  INSERT INTO shots_fts(shots_fts, rowid, text, name) VALUES ('delete', old.id, old.text, old.name); END;
CREATE TRIGGER IF NOT EXISTS shots_au AFTER UPDATE ON shots BEGIN
  INSERT INTO shots_fts(shots_fts, rowid, text, name) VALUES ('delete', old.id, old.text, old.name);
  INSERT INTO shots_fts(rowid, text, name) VALUES (new.id, new.text, new.name); END;
"""

_status: dict = {"state": "off", "done": 0, "pending": 0, "last_scan": None, "folders": []}
_status_lock = threading.Lock()
_db_lock = threading.Lock()


def enabled(cfg) -> bool:
    return cfg.get("screenshot_search", sys.platform != "darwin") is True and not cfg.get("config_recovery_required")


def _set_status(**changes):
    with _status_lock:
        _status.update(changes)


def status() -> dict:
    with _status_lock:
        out = dict(_status)
    try:
        with connect() as c:
            out["count"] = c.execute("SELECT count(*) FROM shots WHERE status='ok'").fetchone()[0]
    except Exception:
        out["count"] = 0
    return out


# --------------------------------------------------------------------------- where screenshots are saved

def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _mac_location(home: Path) -> Path | None:
    """The folder chosen in the Screenshot app (⇧⌘5 › Options), if one was. macOS saves to the Desktop otherwise."""
    try:
        with (home / "Library" / "Preferences" / "com.apple.screencapture.plist").open("rb") as f:
            loc = plistlib.load(f).get("location")
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    if not isinstance(loc, str) or not loc.strip():
        return None
    return Path(os.path.expanduser(loc.strip()))


def _windows_known_screenshots() -> Path | None:
    """FOLDERID_Screenshots, which follows the folder if the user moved it (to OneDrive, say)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("data", ctypes.c_byte * 16)]

        fid = GUID()
        ctypes.memmove(fid.data, uuid.UUID("b7bede81-df94-4682-a7d8-57a52620b86f").bytes_le, 16)
        out = ctypes.c_wchar_p()
        shell = ctypes.windll.shell32
        if shell.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) != 0:
            return None
        try:
            return Path(out.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(out, wintypes.LPVOID))
    except Exception:
        return None


def folders(home: Path | None = None, platform: str | None = None, cfg: dict | None = None) -> list[tuple[Path, bool]]:
    """[(folder, every_image)] to watch. every_image: a dedicated screenshots folder, where every image counts;
    otherwise only files named like screenshots (the Desktop holds plenty of other pictures). Capy Screenshot's own
    folder (shots.folder: screenshot_folder, or Pictures/Capy Screenshots) always counts."""
    home = home or _home()
    platform = platform or sys.platform
    custom = str((cfg or {}).get("screenshot_folder") or "").strip()
    found: list[tuple[Path, bool]] = [(Path(os.path.expanduser(custom)) if custom else home / "Pictures" / "Capy Screenshots",
                                       True)]
    if platform == "darwin":
        loc = _mac_location(home)
        if loc is not None:
            found.append((loc, bool(SHOT_DIR.match(loc.name))))
        found.append((home / "Desktop", False))
        found += [(home / sub / "Screenshots", True) for sub in ("Desktop", "Pictures", "Documents")]
        found.append((home / "Pictures", False))
    elif platform == "win32":
        known = _windows_known_screenshots()
        if known is not None:
            found.append((known, True))
        found.append((home / "Pictures" / "Screenshots", True))
        for od in sorted(home.glob("OneDrive*")):
            found += [(od / "Pictures" / "Screenshots", True), (od / "Screenshots", True), (od / "Desktop", False)]
        found += [(home / "Desktop", False), (home / "Pictures", False)]
    else:
        found += [(home / "Pictures" / "Screenshots", True), (home / "Pictures", False), (home / "Desktop", False)]
    seen, out = set(), []
    for folder, every in found:
        try:
            key = os.path.normcase(str(folder.resolve()))
        except OSError:
            continue
        if key in seen or not folder.is_dir():
            continue
        seen.add(key)
        out.append((folder, every))
    return out


def is_screenshot(name: str, every_image: bool = False) -> bool:
    if name.startswith(".") or Path(name).suffix.lower() not in IMG_EXT:
        return False
    return every_image or bool(NAME.match(name))


def listing(roots: list[tuple[Path, bool]], listed: set | None = None):
    """(path, size, mtime) of every screenshot in the folders, without descending into subfolders. Adds each folder
    that could be read to `listed`, so a folder that is briefly unreadable doesn't empty its part of the index."""
    import shieldpolicy
    for folder, every in roots:
        try:
            shieldpolicy.require_local_path(folder)
            entries = list(os.scandir(folder))
        except OSError:
            continue
        if listed is not None:
            listed.add(os.path.normcase(str(folder)))
        for e in entries:
            if not is_screenshot(e.name, every):
                continue
            try:
                if not e.is_file(follow_symlinks=False):
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if getattr(st, "st_file_attributes", 0) & (CLOUD_ONLY | HIDDEN_SYSTEM) or not 0 < st.st_size <= MAX_BYTES:
                continue
            yield e.path, st.st_size, st.st_mtime


# --------------------------------------------------------------------------- index

@contextmanager
def connect():
    """A connection that commits on success and is always closed (sqlite3's own `with` only commits)."""
    c = capydb.connect(DATA / DB_NAME, rows=True, timeout=30, check_same_thread=False)
    try:
        with c:
            yield c
    finally:
        c.close()


def init_db():
    DATA.mkdir(parents=True, exist_ok=True)
    with _db_lock, connect() as c:
        c.executescript(SCHEMA)


def _ocr_lines(img):
    import capyplatform
    return capyplatform.current().ocr.lines(img)


def read_text(path: str, cfg: dict, ocr_lines=None) -> tuple[str, int, int]:
    """The words in one screenshot, with recognised secrets replaced, and its size in pixels."""
    import shieldpolicy
    shieldpolicy.require_local_path(path)
    with Image.open(path) as im:
        im.load()
        img = im.convert("RGB")
    w, h = img.size
    if max(w, h) > OCR_SIDE:
        img = img.resize((w // 2, h // 2))
    lines = (ocr_lines or _ocr_lines)(img)
    if cfg.get("redact_secrets", True):
        import redact
        _, text, _ = redact.redact(img, lines)
    else:
        text = "\n".join(line["text"] for line in lines)
    return text.strip(), w, h


def index_one(c, cfg, path: str, size: int, mtime: float, ocr_lines=None):
    p = Path(path)
    try:
        with macpool.pool():  # Vision autoreleases the image it read: free it per screenshot
            text, w, h = read_text(path, cfg, ocr_lines)
        state = "ok"
    except FileNotFoundError:
        return
    except Exception as e:  # unreadable or not really an image: remember it so it isn't retried every pass
        log.info("could not read screenshot %s: %s", p.name, type(e).__name__)
        text, w, h, state = "", None, None, f"error: {type(e).__name__}"
    c.execute("INSERT INTO shots(path, name, folder, size, mtime, width, height, text, status, indexed_at) "
              "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET name=excluded.name, folder=excluded.folder, "
              "size=excluded.size, mtime=excluded.mtime, width=excluded.width, height=excluded.height, "
              "text=excluded.text, status=excluded.status, indexed_at=excluded.indexed_at",
              (path, p.name, str(p.parent), size, mtime, w, h, text, state, time.time()))


def run_once(cfg, stop=None, *, roots=None, ocr_lines=None, batch=None) -> int:
    """One pass: drop screenshots that are gone, then read up to `batch` new or changed ones, newest first.
    Returns how many are still waiting."""
    stop = stop or threading.Event()
    roots = folders(cfg=cfg) if roots is None else roots
    readable: set[str] = set()
    listed = {path: (size, mtime) for path, size, mtime in listing(roots, readable)}
    with _db_lock, connect() as c:
        known = {r["path"]: (r["size"], r["mtime"]) for r in c.execute("SELECT path, size, mtime FROM shots")}
        watched = {os.path.normcase(str(f)) for f, _ in roots}
        # Gone: deleted, renamed out of a screenshot name, or in a folder that is no longer watched. Kept: anything
        # in a watched folder that couldn't be listed this time.
        gone = [p for p in known.keys() - listed.keys()
                if (parent := os.path.normcase(str(Path(p).parent))) in readable or parent not in watched]
        for p in gone:
            c.execute("DELETE FROM shots WHERE path=?", (p,))
    todo = sorted((p for p, v in listed.items() if known.get(p) != v), key=lambda p: listed[p][1], reverse=True)
    _set_status(state="indexing" if todo else "idle", pending=len(todo), folders=[str(f) for f, _ in roots])
    done = 0
    for path in todo[:batch or BATCH]:
        if stop.is_set() or not enabled(cfg):
            break
        size, mtime = listed[path]
        with _db_lock, connect() as c:
            index_one(c, cfg, path, size, mtime, ocr_lines)
        done += 1
    left = len(todo) - done
    with _status_lock:
        _status.update(state="indexing" if left else "idle", pending=left, last_scan=time.time())
        _status["done"] += done
    return left


def clear():
    """Forget every screenshot's words (turning screenshot search off)."""
    path = DATA / DB_NAME
    if not path.exists():
        return
    with _db_lock, connect() as c:
        c.execute("DELETE FROM shots")
        c.execute("INSERT INTO shots_fts(shots_fts) VALUES ('rebuild')")
    with _db_lock, connect() as c:
        c.execute("VACUUM")


def run(cfg, stop: threading.Event):
    """Background loop in the Capy service. Cheap when idle: a listing of two or three folders every INTERVAL s."""
    import power
    initialised = False
    was_on = None
    while not stop.is_set():
        on = enabled(cfg)
        if not on:
            if was_on:
                try:
                    clear()
                except Exception:
                    log.exception("could not clear the screenshot index")
            was_on = False
            _set_status(state="off", pending=0)
            stop.wait(5)
            continue
        was_on = True
        try:
            if not initialised:
                init_db()
                initialised = True
            mode = power.mode(cfg)
            if mode == "saver" and cfg.get("low_power") == "on":
                _set_status(state="paused")
                stop.wait(INTERVAL)
                continue
            left = run_once(cfg, stop, batch=SAVER_BATCH if mode != "full" else BATCH)
        except Exception:
            log.exception("screenshot pass failed")
            left = 0
        stop.wait(1 if left and power.mode(cfg) == "full" else INTERVAL)


# --------------------------------------------------------------------------- search

# The words around what the person is looking for: "find the screenshot with the tracking number from yesterday".
FILLER = set("""a an the of or and for to in on at with from by my me i is are was were be been it its this that these
those some any all find show search look looking looked get give open pull up where wheres which what whats that's
screenshot screenshots screen shot shots screengrab screengrabs grab grabs capture captures snip snips image images
picture pictures pic pics photo photos took take taken saved save had has have having contains containing contained
says say said saying mentions mention mentioning mentioned shows showing shown text word words reading reads read
there about please can you could would do did one latest recent recently newest last most""".split())


DAY = 86400
WHEN = re.compile(r"\b(?:(today|yesterday)|(this|last|past) (week|month)|(?:in the )?(?:last|past) (\d{1,3}) days?)\b",
                  re.I)


def when(q: str, now: float | None = None) -> tuple[float | None, float | None, str]:
    """(since, until, the query without the time words) for "today", "yesterday", "last week", "past 3 days"."""
    m = WHEN.search(q)
    if not m:
        return None, None, q
    now = time.time() if now is None else now
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    day, which, unit, n = m.group(1), m.group(2), m.group(3), m.group(4)
    since = until = None
    if day:
        since, until = (midnight, None) if day.lower() == "today" else (midnight - DAY, midnight)
    elif unit:
        span = 7 if unit.lower() == "week" else 30
        if which.lower() == "this":
            since = midnight - (lt.tm_wday if span == 7 else lt.tm_mday - 1) * DAY
        else:
            since = now - span * DAY
    else:
        since = now - int(n) * DAY
    return since, until, (q[:m.start()] + " " + q[m.end():]).strip()


def terms(q: str) -> tuple[list[str], list[str]]:
    """(phrases in quotes, other words) a query is looking for."""
    phrases = [p.strip() for p in re.findall(r"[\"“”]([^\"“”]{2,80})[\"“”]", q) if p.strip()]
    rest = re.sub(r"[\"“”][^\"“”]*[\"“”]", " ", q)
    words = [w for w in re.findall(r"\w+", rest.lower()) if w not in FILLER and (len(w) > 1 or w.isdigit())]
    return phrases, list(dict.fromkeys(words))[:12]


def _match(phrases, words, joiner):
    parts = ['"' + " ".join(re.findall(r"\w+", p)) + '"' for p in phrases if re.findall(r"\w+", p)]
    parts += [f'"{w}"*' for w in words]
    return f" {joiner} ".join(parts)


def search(q: str, limit: int = 24, now: float | None = None) -> list[dict]:
    """Screenshots whose words (or file name) match, best first. With no words to match ("my latest screenshots")
    the newest screenshots. Each hit: id, name, folder, mtime, width, height, snippet ([[match]] marked), match."""
    if not (DATA / DB_NAME).exists():
        return []
    limit = max(1, min(int(limit), 100))
    since, until, q = when(q, now)
    phrases, words = terms(q)
    cols = "s.id, s.name, s.folder, s.mtime, s.width, s.height"
    span = (since if since is not None else 0, until if until is not None else 1e12)
    with connect() as c:
        if not phrases and not words:
            rows = c.execute(f"SELECT {cols}, substr(s.text, 1, 200) AS snippet, 'recent' AS match FROM shots s "
                             "WHERE s.status='ok' AND s.mtime >= ? AND s.mtime < ? ORDER BY s.mtime DESC LIMIT ?",
                             (*span, limit)).fetchall()
            return [dict(r) for r in rows]
        sql = (f"SELECT {cols}, snippet(shots_fts, 0, '[[', ']]', '…', 18) AS snippet, ? AS match "
               "FROM shots_fts JOIN shots s ON s.id = shots_fts.rowid WHERE shots_fts MATCH ? AND s.status='ok' "
               "AND s.mtime >= ? AND s.mtime < ? ORDER BY bm25(shots_fts, 1.0, 0.4), s.mtime DESC LIMIT ?")
        out: list[dict] = []
        seen: set[int] = set()
        tries = [("all", _match(phrases, words, "AND"))]
        if len(phrases) + len(words) > 1:
            tries.append(("some", _match(phrases, words, "OR")))
        for kind, expr in tries:
            try:
                rows = c.execute(sql, (kind, expr, *span, limit)).fetchall()
            except capydb.errors():
                continue
            for r in rows:
                if r["id"] not in seen and len(out) < limit:
                    seen.add(r["id"])
                    out.append(dict(r))
        return out


def path_of(sid: int) -> str | None:
    if not (DATA / DB_NAME).exists():
        return None
    with connect() as c:
        r = c.execute("SELECT path FROM shots WHERE id=?", (int(sid),)).fetchone()
    return r["path"] if r else None


_thumbs: dict[int, tuple[float, bytes]] = {}


def thumb(sid: int) -> bytes | None:
    import shieldpolicy
    path = path_of(sid)
    if not path:
        return None
    shieldpolicy.require_local_path(path)
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return None
    hit = _thumbs.get(sid)
    if hit and hit[0] == mtime:
        return hit[1]
    with Image.open(path) as im:
        im.thumbnail((560, 560))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "WEBP", quality=72)
    if len(_thumbs) > 200:
        _thumbs.clear()
    _thumbs[sid] = (mtime, buf.getvalue())
    return buf.getvalue()
