"""Capy Space file index - semantic search over your documents and images, fully on-device.

Runs as a low-priority background process. Every few minutes it scans the configured folders, and for new or
changed files it:
  * extracts text (txt/code/html, PDF, Word, PowerPoint, Excel) and splits it into chunks
  * embeds chunks with nomic-embed-text (the local llama-server Capy Space already runs)
  * embeds images with nomic-embed-vision (same meaning space, so typed queries find pictures) and reads any
    text inside them with Windows OCR
Online-only cloud placeholders are skipped so indexing never triggers downloads.
The index lives in MyRecall\\data\\files.db; search is served by myrecall.py.
"""
from __future__ import annotations

import shieldlocal
import shieldpolicy

import ctypes
import hashlib
import html
import io
from itertools import islice
import json
import logging
import os
import re
import sqlite3
import capydb
import macpool
import stat
import sys
import time
import threading
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import myrecall as mr  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

log = logging.getLogger("fileindex")
FILES_DB = mr.DATA / "files.db"
STATUS = mr.DATA / "fileindex_status.json"
CAPTION_BUDGET = mr.DATA / "caption_budget.json"

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log", ".py", ".js",
            ".ts", ".tsx", ".jsx", ".ps1", ".psm1", ".psd1", ".java", ".c", ".h", ".cpp", ".cs", ".go", ".rs",
            ".rb", ".php", ".yaml", ".yml", ".ini", ".toml", ".sql", ".sh", ".bat", ".css", ".rtf", ".tex", ".srt"}
DOC_EXT = {".pdf", ".docx", ".pptx", ".xlsx"}
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
SKIP_DIRS = re.compile(r"\\(node_modules|\.git|\.svn|\.venv|venv|__pycache__|AppData|\$Recycle\.Bin|site-packages|"
                       r"\.cache|\.idea|\.vs|bin\\Debug|obj)(\\|$)", re.I)
# Folders that are one thing to the user (an app, a Photos library) or that tools regenerate (build output): their
# insides are never what someone searches for, and coding tools rewrite thousands of them a day, each one a re-index.
BUNDLE_DIR = re.compile(r"\.(app|framework|bundle|plugin|appex|xpc|kext|dsym|xcarchive|photoslibrary|musiclibrary|"
                        r"tvlibrary|pkg|mpkg)$", re.I)
GENERATED_DIRS = {"dist", "build", "target", "out", ".next", ".nuxt", ".svelte-kit", "deriveddata", "coverage", "pods",
                  ".gradle", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".turbo", ".parcel-cache",
                  ".build", ".swiftpm", "vendor"}
# A folder holding one of these is a code project. Its source files churn all day under editors and coding agents;
# only its documents are indexed unless files_index_code is on. Its build output is never indexed.
PROJECT_MARKERS = (".git", "package.json", "Cargo.toml", "pyproject.toml", "setup.py", "go.mod", "Package.swift",
                   "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "composer.json", "CMakeLists.txt",
                   "Makefile", "requirements.txt")
PROJECT_DOC_EXT = {".md", ".markdown", ".txt", ".rtf", ".pdf", ".docx", ".pptx", ".xlsx"}
CLOUD_ONLY = 0x400000 | 0x40000 | 0x1000  # RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN | OFFLINE
HIDDEN_SYSTEM = 0x2 | 0x4
CHUNK, OVERLAP, MAX_CHUNKS = 1200, 200, 250  # 250 chunks ~ 250 KB of text, enough for long PDFs
INDEX_VERSION = 3  # v2: PDF page markers "[p. N]" and more chunks per file; v3: OCR for scanned PDF pages
OFFICE_PART_LIMIT = 4 * 1024 * 1024
OFFICE_TOTAL_LIMIT = 12 * 1024 * 1024
OFFICE_MAX_PARTS = 256

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT, ext TEXT, kind TEXT,
  size INTEGER, mtime REAL, indexed_at REAL, status TEXT);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, idx INTEGER, space TEXT, text TEXT, emb BLOB);
CREATE INDEX IF NOT EXISTS chunks_file ON chunks(file_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  text, name, content='', contentless_delete=1, tokenize='unicode61 remove_diacritics 2');
"""


def default_roots() -> list[str]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    roots = [home / "Documents", home / "Desktop", home / "Downloads", home / "Pictures"]
    shieldpolicy.require_local_path(home)
    roots += [p for p in home.glob("OneDrive*") if _accessible(p) and p.is_dir()]
    return [str(p) for p in roots if _accessible(p) and p.exists()]


def configured_roots(cfg):
    roots = cfg.get("files_roots")
    if roots == [] and sys.platform == "darwin":
        return []
    return roots or default_roots()


def files_db() -> sqlite3.Connection:
    return capydb.connect(FILES_DB, rows=True, timeout=30, check_same_thread=False)


def init_files_db():
    with files_db() as c:
        c.executescript(SCHEMA)
        if "sha" not in {row[1] for row in c.execute("PRAGMA table_info(files)")}:
            c.execute("ALTER TABLE files ADD COLUMN sha TEXT")  # the bytes last indexed: a touched file isn't re-read
        v = c.execute("PRAGMA user_version").fetchone()[0]
        if v < INDEX_VERSION:
            # re-read on the next scan only what the new version reads differently (images keep their vectors)
            kinds = "('pdf','word','slides','sheet','text')" if v < 2 else "('pdf')"
            c.execute(f"UPDATE files SET mtime=0, sha=NULL WHERE kind IN {kinds}")
            c.execute(f"PRAGMA user_version={INDEX_VERSION}")


# --------------------------------------------------------------------------- text extraction


def _decode(b: bytes) -> str:
    if b.startswith(b"\xff\xfe") or b.startswith(b"\xfe\xff"):
        return b.decode("utf-16", "ignore")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp1252", "ignore")


def _xml_text(xml: bytes, tag: str) -> str:
    # pulls text runs like <w:t>..</w:t> / <a:t>..</a:t>; paragraph ends become newlines
    s = xml.decode("utf-8", "ignore")
    s = re.sub(r"</(w|a):p>", "\n", s)
    parts = re.findall(rf"<{tag}(?:\s[^>]*)?>([^<]*)</{tag}>", s)
    return html.unescape(" ".join(parts)) if parts else ""


def _office_text(p: Path | io.BytesIO, ext: str) -> str:
    tag, separator = {".docx": ("w:t", "\n"), ".pptx": ("a:t", "\n\n"), ".xlsx": ("t", " ")}[ext]
    with zipfile.ZipFile(p) as archive:
        if ext == ".docx":
            parts = [part for part in archive.infolist()
                     if re.fullmatch(r"word/(document|header\d*|footer\d*|footnotes)\.xml", part.filename)]
        elif ext == ".pptx":
            slides = [(int(match[1]), part) for part in archive.infolist()
                      if (match := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", part.filename))]
            parts = [part for _, part in sorted(slides, key=lambda slide: slide[0])]
        else:
            parts = [part for part in archive.infolist()
                     if re.fullmatch(r"xl/(sharedStrings|worksheets/sheet\d+)\.xml", part.filename)]
            parts.sort(key=lambda part: part.filename != "xl/sharedStrings.xml")
        remaining = OFFICE_TOTAL_LIMIT
        out = []
        for part in parts[:OFFICE_MAX_PARTS]:
            if not remaining:
                break
            # Use a bounded read of the actual expanded content. The ZIP metadata is untrusted.
            with archive.open(part) as member:
                raw = member.read(min(remaining, OFFICE_PART_LIMIT))
            remaining -= len(raw)
            if part.filename.startswith("xl/worksheets/"):
                cells = re.finditer(r"<v>([^<]*)</v>", raw.decode("utf-8", "ignore"))
                out.append(" ".join(cell[1] for cell in islice(cells, 5000)))
            else:
                out.append(_xml_text(raw, tag))
    return separator.join(out)


def extract_text(p: Path) -> str:
    ext = p.suffix.lower()
    if ext in TEXT_EXT:
        if p.stat().st_size > 5_000_000:
            return ""
        t = _decode(p.read_bytes())
        if ext in (".html", ".htm", ".xml"):
            t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", t)
            t = html.unescape(re.sub(r"<[^>]+>", " ", t))
        if ext == ".rtf":
            t = re.sub(r"\\[a-z]+-?\d* ?|[{}]", " ", t)
        return t
    if ext == ".pdf":
        from pypdf import PdfReader
        r = PdfReader(str(p))
        out, scanned = [], 0
        for i, page in enumerate(r.pages[:200]):
            try:
                t = page.extract_text() or ""
            except Exception:
                t = ""
            if len(t.strip()) < 20 and scanned < OCR_PAGES:  # no text layer: a scan or photo of paper
                scanned += 1
                o = ocr_pdf_page(page)
                if o:
                    t = o
            if t.strip():
                out.append(f"[p. {i + 1}] {t}")  # page marker: Ask my files cites and opens the right page
        if scanned:
            log.info("read %d scanned page(s) of %s with OCR", scanned, p.name)
        return "\n".join(out)
    if ext in (".docx", ".pptx", ".xlsx"):
        return _office_text(p, ext)
    return ""


OCR_PAGES = 120  # scanned pages read per PDF (~0.15 s each with Windows OCR)


def _words(t: str) -> int:
    return len(re.findall(r"[A-Za-z]{3,}", t))


def ocr_pdf_page(page) -> str:
    """Text of a page that has no text layer: OCR the page's scanned image(s) with Windows OCR (on this PC).

    Uses the images embedded in the PDF (no renderer needed), turned upright with the page's /Rotate. If that
    still reads poorly (a page scanned sideways), the other three orientations are tried and the best kept."""
    try:
        imgs = [im.image for im in page.images if im.image is not None]
    except Exception as e:
        log.info("pdf page images unreadable: %s", e)
        return ""
    imgs = sorted((im for im in imgs if im.width * im.height >= 200_000), key=lambda im: -im.width * im.height)[:3]
    rot = int(page.get("/Rotate", 0) or 0) % 360
    texts = []
    for im in imgs:
        im = im.convert("RGB")
        if max(im.size) > 6000:
            im.thumbnail((6000, 6000))
        best = mr.ocr(im.rotate(-rot, expand=True) if rot else im)
        if _words(best) < 15:
            for extra in (90, 180, 270):
                t = mr.ocr(im.rotate(-(rot + extra) % 360, expand=True))
                if _words(t) > _words(best):
                    best = t
        if best.strip():
            texts.append(best)
    return "\n".join(texts)


def chunks_of(text: str) -> list[str]:
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    out, i = [], 0
    while i < len(text) and len(out) < MAX_CHUNKS:
        end = min(len(text), i + CHUNK)
        if end < len(text):  # prefer to break at a paragraph or sentence
            brk = max(text.rfind("\n\n", i + CHUNK // 2, end), text.rfind(". ", i + CHUNK // 2, end))
            if brk > 0:
                end = brk + 1
        out.append(text[i:end].strip())
        i = max(end - OVERLAP, i + 1) if end < len(text) else end
    return [c for c in out if len(c) > 20]


# --------------------------------------------------------------------------- embeddings


class ModelUnavailable(OSError):
    """The embedding server can't be reached or verified: every file would fail the same way."""


def embed_texts(cfg, texts: list[str]) -> np.ndarray:
    import embedfmt
    body = json.dumps({"input": embedfmt.adapt(texts, cfg.get("embed_model", ""))}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{cfg['embed_port']}/v1/embeddings", body,
                                 {"Content-Type": "application/json"})
    try:
        with shieldlocal.open_model(req, timeout=300) as r:
            data = json.loads(r.read())["data"]
    except OSError as e:  # PermissionError (unverified engine), URLError, ConnectionError, TimeoutError
        raise ModelUnavailable(str(e) or e.__class__.__name__) from e
    v = np.array([d["embedding"] for d in sorted(data, key=lambda d: d["index"])], dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)


class VisionEmbedder:
    MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
    STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)

    def __init__(self):
        import onnxruntime as ort
        ort.disable_telemetry_events()
        so = ort.SessionOptions()
        so.intra_op_num_threads = 3
        model = mr.ROOT / "models" / "nomic-embed-vision-v1.5" / "model_int8.onnx"
        shieldpolicy.require_local_path(model)
        self.sess = ort.InferenceSession(str(model), so, providers=["CPUExecutionProvider"])

    def prep(self, img: Image.Image) -> np.ndarray:
        img = img.convert("RGB")
        s = 224 / min(img.size)
        img = img.resize((max(224, round(img.width * s)), max(224, round(img.height * s))), Image.BICUBIC)
        l, t = (img.width - 224) // 2, (img.height - 224) // 2
        a = np.asarray(img.crop((l, t, l + 224, t + 224)), dtype=np.float32) / 255.0
        return ((a - self.MEAN) / self.STD).transpose(2, 0, 1)

    def embed(self, imgs: list[Image.Image]) -> np.ndarray:
        x = np.stack([self.prep(i) for i in imgs])
        v = self.sess.run(None, {"pixel_values": x})[0][:, 0, :]
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)


# --------------------------------------------------------------------------- indexing


def kind_of(ext: str) -> str:
    if ext in IMG_EXT:
        return "image"
    if ext == ".pdf":
        return "pdf"
    if ext in (".docx", ".pptx", ".xlsx"):
        return {"docx": "word", "pptx": "slides", "xlsx": "sheet"}[ext[1:]]
    if ext in TEXT_EXT:
        return "text"
    return "other"


def _accessible(path):
    try:
        shieldpolicy.require_local_path(path)
    except OSError:
        return False
    return True


def _is_project(dirpath: str, filenames, dirnames) -> bool:
    names = set(filenames) | set(dirnames)
    return any(marker in names for marker in PROJECT_MARKERS)


def scan(roots: list[str], max_mb: int, index_code: bool = False, inside_project: bool = False):
    """Every indexable file under roots. inside_project: the roots are folders inside a code project."""
    for root in roots:
        if not _accessible(root):
            continue
        # how deep the outermost code project starts, while inside one
        project_depth = root.rstrip("/\\").count(os.sep) - 1 if inside_project else None
        for dirpath, dirnames, filenames in os.walk(root):
            normalized_dir = dirpath.replace("/", "\\") + "\\"
            if not _accessible(dirpath) or SKIP_DIRS.search(normalized_dir):
                dirnames[:] = []
                continue
            depth = dirpath.rstrip("/\\").count(os.sep)
            if project_depth is not None and depth <= project_depth:
                project_depth = None  # walked back out of the project
            if project_depth is None and dirpath != root and _is_project(dirpath, filenames, dirnames):
                project_depth = depth
            in_project = project_depth is not None
            code_only_docs = in_project and not index_code
            dirnames[:] = [d for d in dirnames if not d.startswith(".")
                           and not SKIP_DIRS.search(normalized_dir + d + "\\")
                           and not BUNDLE_DIR.search(d)
                           and not (in_project and d.lower() in GENERATED_DIRS)
                           and _accessible(os.path.join(dirpath, d))]
            for fn in filenames:
                if code_only_docs and os.path.splitext(fn)[1].lower() not in PROJECT_DOC_EXT:
                    continue
                p = os.path.join(dirpath, fn)
                try:
                    shieldpolicy.require_local_path(p)
                    st = os.stat(p)
                except OSError:
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                if not stat.S_ISREG(st.st_mode) or attrs & (CLOUD_ONLY | HIDDEN_SYSTEM) or st.st_size > max_mb * 1_000_000:
                    continue
                yield p, st.st_size, st.st_mtime


def digest(path: str) -> str | None:
    """A fingerprint of the file's bytes. Copies, checkouts, syncs and "touch" change a file's time without changing
    it; re-reading and re-embedding it then costs GPU time for nothing."""
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def index_file(c, cfg, vision, path: str, size: int, mtime: float):
    shieldpolicy.require_local_path(path)
    p = Path(path)
    ext = p.suffix.lower()
    kind = kind_of(ext)
    sha = digest(path)
    c.execute("INSERT INTO files(path, name, ext, kind, size, mtime, status) VALUES (?,?,?,?,?,?, 'pending') "
              "ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, kind=excluded.kind",
              (path, p.name, ext, kind, size, mtime))
    fid = c.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()[0]
    for (cid,) in c.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchall():
        c.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
    c.execute("DELETE FROM chunks WHERE file_id=?", (fid,))
    folder = p.parent.name
    texts: list[str] = []
    status = "ok"
    try:
        if kind == "image":
            with Image.open(p) as im:
                im.load()
                img = ImageOps.exif_transpose(im).convert("RGB")  # phone photos of paper: upright before OCR
            if vision is not None:
                v = vision.embed([img])[0]
                c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,?,?,?,?)",
                          (fid, -1, "image", p.name, v.tobytes()))
            if img.width * img.height > 60_000:
                ocr = mr.ocr(img if max(img.size) <= 4000 else img.resize((img.width // 2, img.height // 2)))
                if len(ocr.strip()) > 20:
                    texts = chunks_of(ocr)[:10]
        elif kind in ("text", "pdf", "word", "slides", "sheet"):
            texts = chunks_of(extract_text(p))
    except Exception as e:
        status = f"error: {type(e).__name__}"
        # A file that vanished between the scan and now (build output, temp files) is routine: one line per such
        # file filled a 72 MB log in 12 days. The next scan drops it.
        (log.debug if isinstance(e, FileNotFoundError) else log.info)("could not read %s: %s", path, e)
    # every file is findable by name/folder, even with no readable content
    texts = [f"{p.stem} (in {folder})"] + texts
    for i in range(0, len(texts), 16):
        batch = texts[i:i + 16]
        vecs = embed_texts(cfg, [f"search_document: {p.stem}: {t[:3000]}" for t in batch])
        for j, (t, v) in enumerate(zip(batch, vecs)):
            cur = c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,?,?,?,?)",
                            (fid, i + j, "text", t, v.tobytes()))
            c.execute("INSERT INTO chunks_fts(rowid, text, name) VALUES (?,?,?)", (cur.lastrowid, t, p.name))
    c.execute("UPDATE files SET indexed_at=?, status=?, sha=? WHERE id=?",
              (time.time(), status, sha if status == "ok" else None, fid))
    c.commit()


def refresh_image_vectors(c, cfg, vision, stop, batch: int = 8) -> int:
    """Photo vectors from different models can't be compared: when the photo model changes, drop the old ones
    (all at once) and rebuild them in the background, resuming after restarts. Returns how many were made."""
    import imagesearch
    name = getattr(vision, "name", "") or ""
    if imagesearch.indexed_with() != name:
        c.execute("DELETE FROM chunks WHERE space='image'")
        c.commit()
        imagesearch.MARK.write_text(name, encoding="utf-8")
        log.info("photo model is now %s: re-embedding photos", name or "nomic-embed-vision")
    done = 0
    last_id = 0
    while True:
        rows = c.execute("SELECT f.id, f.path, f.name FROM files f WHERE f.id>? AND f.kind='image' AND NOT EXISTS "
                         "(SELECT 1 FROM chunks ch WHERE ch.file_id=f.id AND ch.space='image') ORDER BY f.id LIMIT ?",
                         (last_id, batch)).fetchall()
        if not rows:
            return done
        last_id = rows[-1]["id"]
        if not wait_for_power(cfg, stop, done=done, total=done + len(rows), current="", roots=configured_roots(cfg)):
            return done
        write_status(state="re-indexing photos", done=done, total=done + len(rows), current=rows[0]["name"],
                     roots=configured_roots(cfg))
        imgs, keep = [], []
        for r in rows:
            try:
                shieldpolicy.require_local_path(r["path"])
                if not Path(r["path"]).is_file():
                    raise OSError("This image is no longer an ordinary file.")
                with Image.open(r["path"]) as im:
                    im.load()
                    imgs.append(ImageOps.exif_transpose(im).convert("RGB"))
                keep.append(r)
            except PermissionError:
                continue  # Keep this image pending in case its source becomes available later.
            except Exception:  # unreadable now: a placeholder so it isn't retried forever (rescans replace it)
                c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,?,?,?,NULL)", (r["id"], -1, "image", r["name"]))
        if imgs:
            for r, v in zip(keep, vision.embed(imgs)):
                c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,?,?,?,?)",
                          (r["id"], -1, "image", r["name"], v.astype(np.float32).tobytes()))
        c.commit()
        done += len(keep)
        write_status(state="idle", done=done, total=done, current="", roots=configured_roots(cfg))


CAPTION_PROMPT = ("Describe this image in one or two sentences for a search index: the main subject, people or "
                  "objects, setting, style (photo, screenshot, diagram, drawing) and any important visible text.")


def _user_away(cfg) -> bool:
    """Captioning runs the chat model flat out on the GPU (measured +25-35 W on an M3 Pro): only while nobody is using
    the computer, so it never competes with them or heats the laptop on their lap."""
    need = cfg.get("files_captions_idle_seconds", 600)
    if not need:
        return True
    try:
        return mr.idle_seconds() >= need
    except Exception:
        return False


def _caption_budget_left(cfg, today: str | None = None) -> int:
    per_day = cfg.get("files_captions_per_day", 1000)
    if not per_day:
        return 1 << 30
    today = today or time.strftime("%Y-%m-%d")
    try:
        st = json.loads(CAPTION_BUDGET.read_text())
    except (OSError, ValueError):
        st = {}
    return max(0, per_day - (st.get("n", 0) if st.get("day") == today else 0))


def _spend_caption_budget(n: int, today: str | None = None):
    if not n:
        return
    today = today or time.strftime("%Y-%m-%d")
    try:
        st = json.loads(CAPTION_BUDGET.read_text())
    except (OSError, ValueError):
        st = {}
    used = st.get("n", 0) if st.get("day") == today else 0
    try:
        CAPTION_BUDGET.write_text(json.dumps({"day": today, "n": used + n}))
    except OSError:
        pass


def caption_images(c, cfg, stop, limit: int = 500) -> int:
    """Background: describe each indexed image with the local vision model (Gemma 4 + projector on the NPU) and
    index the description as text, so photos are findable by what they show. idx=-2 marks 'captioned'.
    Only while the user is away, and at most files_captions_per_day a day: the rest waits for the next pass."""
    import base64
    import io as _io
    limit = min(limit, _caption_budget_left(cfg))
    if not limit or not _user_away(cfg):
        return 0
    rows = c.execute("SELECT f.id, f.path, f.name FROM files f WHERE f.kind='image' AND NOT EXISTS "
                     "(SELECT 1 FROM chunks ch WHERE ch.file_id=f.id AND ch.idx=-2) ORDER BY f.mtime DESC LIMIT ?",
                     (limit,)).fetchall()
    if not rows:
        return 0
    last_use = mr._llm_last[0]
    if mr.ensure_llm(cfg):
        return 0
    ours = mr._llm_last[0]
    try:
        return _caption_rows(c, cfg, stop, rows, base64, _io)
    finally:
        # Background work isn't "using" the chat model: once the pass ends, its idle timer counts from the last
        # real question, so a model loaded only for captions unloads on schedule.
        if mr._llm_last[0] == ours:  # nobody asked a question meanwhile
            mr._llm_last[0] = last_use


def _caption_rows(c, cfg, stop, rows, base64, _io) -> int:
    done = 0
    for n, r in enumerate(rows, 1):
        if not wait_for_power(cfg, stop, done=n - 1, total=len(rows), current="", roots=configured_roots(cfg)):
            return done
        if not _user_away(cfg):  # they're back: stop and give the GPU back; the next pass resumes
            write_status(state="idle", done=n - 1, total=len(rows), current="", roots=configured_roots(cfg))
            return done
        write_status(state="describing images", done=n - 1, total=len(rows), current=r["name"],
                     roots=configured_roots(cfg))
        text = ""
        try:
            shieldpolicy.require_local_path(r["path"])
            with Image.open(r["path"]) as im:
                im = im.convert("RGB")
                im.thumbnail((768, 768))
                buf = _io.BytesIO()
                im.save(buf, "JPEG", quality=85)
            url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
            body = json.dumps({"model": cfg["llm_model"], "max_tokens": 90, "temperature": 0.1, "messages": [
                {"role": "user", "content": [{"type": "text", "text": CAPTION_PROMPT}, {"type": "image_url", "image_url": {"url": url}}]}]}).encode()
            req = urllib.request.Request(cfg["llm_url"].rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
            with shieldlocal.open_model(req, timeout=180) as resp:
                text = json.loads(resp.read())["choices"][0]["message"]["content"].strip().replace("**", "")
        except PermissionError:
            continue  # retry when the source or model is permitted
        except Exception as e:
            log.info("caption failed for %s: %s", r["path"], e)
        if text:
            v = embed_texts(cfg, [f"search_document: {Path(r['path']).stem}: {text}"])[0]
            cur = c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,?,?,?,?)",
                            (r["id"], -2, "text", f"Image description: {text}", v.tobytes()))
            c.execute("INSERT INTO chunks_fts(rowid, text, name) VALUES (?,?,?)", (cur.lastrowid, text, r["name"]))
            done += 1
        else:  # remember the attempt so a broken image isn't retried forever
            c.execute("INSERT INTO chunks(file_id, idx, space, text, emb) VALUES (?,?,?,?,NULL)", (r["id"], -2, "none", ""))
        c.commit()
        _spend_caption_budget(1)
    write_status(state="idle", done=len(rows), total=len(rows), current="", roots=configured_roots(cfg))
    return done


def remove_file(c, fid: int):
    for (cid,) in c.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchall():
        c.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
    c.execute("DELETE FROM chunks WHERE file_id=?", (fid,))
    c.execute("DELETE FROM files WHERE id=?", (fid,))


def write_status(**kw):
    try:
        STATUS.write_text(json.dumps({**kw, "updated": time.time()}))
    except OSError:
        pass


def wait_for_power(cfg, stop, **progress):
    """Wait for indexing power mode, with a prompt exit on shutdown or opt-out."""
    import power
    if stop.is_set() or not cfg.get("fileindex", True):
        return False
    if power.mode(cfg) == "full":
        return True
    log.info("File indexing paused for the power setting")
    write_status(state="paused", reason="Waiting for a power setting that allows indexing", **progress)
    while power.mode(cfg) != "full":
        if stop.wait(5) or not cfg.get("fileindex", True):
            return False
    return not stop.is_set() and cfg.get("fileindex", True)


def run_once(c, cfg, vision, stop):
    roots = configured_roots(cfg)
    known = {r["path"]: (r["id"], r["size"], r["mtime"], r["sha"])
             for r in c.execute("SELECT id, path, size, mtime, sha FROM files")}
    seen, todo = set(), []
    for path, size, mtime in scan(roots, cfg.get("files_max_mb", 200), cfg.get("files_index_code", False)):
        if stop.is_set() or not cfg.get("fileindex", True):
            _PASS_COMPLETE[0] = False
            return 0, 0  # A partial scan cannot determine which files are gone.
        seen.add(path)
        k = known.get(path)
        if not k or k[1] != size or abs(k[2] - mtime) > 1:
            todo.append((path, size, mtime))
    if stop.is_set() or not cfg.get("fileindex", True):
        _PASS_COMPLETE[0] = False
        return 0, 0
    # Keep existing records for sources excluded while protected.
    gone = [known[path][0] for path in known.keys() - seen if _accessible(path)]
    return _apply(c, cfg, vision, stop, roots, known, todo, gone, len(seen))


_PASS_COMPLETE = [False]  # whether the last pass got through all its files (a stopped one is retried by a full walk)


def _apply(c, cfg, vision, stop, roots, known, todo, gone, total):
    """Drop the files that are gone and (re)index the ones in todo. Returns (indexed, removed)."""
    _PASS_COMPLETE[0] = False
    for fid in gone:
        remove_file(c, fid)
    c.commit()
    model_failures = 0
    unchanged = 0
    for n, (path, size, mtime) in enumerate(todo, 1):
        if not wait_for_power(cfg, stop, done=total - len(todo) + n - 1, total=total, current="", roots=roots):
            return n - 1, len(gone)
        write_status(state="indexing", done=total - len(todo) + n - 1, total=total, current=Path(path).name, roots=roots)
        k = known.get(path)
        if k and k[3] and k[1] == size and digest(path) == k[3]:
            with c:  # only its time changed: keep its text, vectors and photo description
                c.execute("UPDATE files SET mtime=? WHERE id=?", (mtime, k[0]))
            unchanged += 1
            continue
        try:
            with c, macpool.pool():  # Vision OCR of a photo autoreleases its image: free it per file
                index_file(c, cfg, vision, path, size, mtime)
            model_failures = 0
        except ModelUnavailable as e:
            # Don't grind through (and log a traceback for) thousands of files that can't be embedded: stop this
            # pass; the files stay unindexed and the next pass tries again.
            model_failures += 1
            if model_failures >= 3:
                log.warning("embedding model unavailable (%s): pausing file indexing until the next pass", e)
                write_status(state="waiting", done=total - len(todo) + n - 1, total=total, current="", roots=roots)
                return n - 1, len(gone)
        except Exception:
            log.exception("index %s", path)
    write_status(state="idle", done=total, total=total, current="", roots=roots, last_scan=time.time())
    _PASS_COMPLETE[0] = True
    if unchanged:
        log.info("%d files had a new time but the same contents: kept as indexed", unchanged)
    return len(todo) - unchanged, len(gone)


# --------------------------------------------------------------------------- macOS: rescan only what changed

FULL_RESCAN_HOURS = 24  # a full walk now and then still catches anything the event stream missed


def _excluded_dir(root: str, d: str) -> bool:
    """Whether scan() would never enter d (hidden, development, bundle or protected) on its way down from root."""
    rel = os.path.relpath(d, root)
    if rel == "." :
        return False
    if rel.startswith(".."):
        return True
    path = root
    for part in rel.split(os.sep):
        path = os.path.join(path, part)
        if (part.startswith(".") or BUNDLE_DIR.search(part)
                or SKIP_DIRS.search(path.replace("/", "\\") + "\\") or not _accessible(path)):
            return True
    return False


def _project_context(root: str, d: str) -> tuple[bool, bool]:
    """(inside a code project, inside its build output) for folder d under root, judged from d's parents."""
    rel = os.path.relpath(d, root)
    parts = [] if rel == "." else rel.split(os.sep)
    path, project = root, False
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        if project:
            if part.lower() in GENERATED_DIRS:
                return True, True
            continue
        try:
            names = os.listdir(path) if i < len(parts) else []
        except OSError:
            names = []
        if any(m in names for m in PROJECT_MARKERS):
            project = True
    return project, False


def _known_under(c, folder: str) -> bool:
    lo = folder.rstrip(os.sep) + os.sep
    return c.execute("SELECT 1 FROM files WHERE path>=? AND path<? LIMIT 1", (lo, lo[:-1] + chr(ord(os.sep) + 1))).fetchone() is not None


def scan_changed(c, roots: list[str], folders, max_mb: int, index_code: bool = False):
    """The indexable files in the changed folders, as scan() would list them: each folder's own files, plus the whole
    of any subfolder the index has never seen (a folder copied or moved in). Returns (files, scopes): scopes are the
    (folder, recursive) pairs whose known files are absent if they aren't in files."""
    files, scopes = [], []
    for folder in sorted(set(folders)):
        root = next((r for r in roots if folder == r or folder.startswith(r.rstrip(os.sep) + os.sep)), None)
        if root is None or _excluded_dir(root, folder):
            continue
        in_project, in_build = _project_context(root, folder)
        if in_build:
            continue
        if not os.path.isdir(folder):
            scopes.append((folder, True))  # deleted or moved away: everything it held is gone
            continue
        scopes.append((folder, False))
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        names = [e.name for e in entries]
        project_here = in_project or (folder != root and any(m in names for m in PROJECT_MARKERS))
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    sub = e.path
                    if (not _known_under(c, sub) and not e.name.startswith(".") and not BUNDLE_DIR.search(e.name)
                            and not SKIP_DIRS.search(sub.replace("/", "\\") + "\\")
                            and not (project_here and e.name.lower() in GENERATED_DIRS)):
                        files += scan([sub], max_mb, index_code, inside_project=project_here)
                    continue
            except OSError:
                continue
            for row in scan_files(folder, [e.name], max_mb, project_here and not index_code):
                files.append(row)
    return files, scopes


def scan_files(folder: str, names, max_mb: int, docs_only: bool):
    for fn in names:
        if docs_only and os.path.splitext(fn)[1].lower() not in PROJECT_DOC_EXT:
            continue
        p = os.path.join(folder, fn)
        try:
            shieldpolicy.require_local_path(p)
            st = os.stat(p)
        except OSError:
            continue
        attrs = getattr(st, "st_file_attributes", 0)
        if not stat.S_ISREG(st.st_mode) or attrs & (CLOUD_ONLY | HIDDEN_SYSTEM) or st.st_size > max_mb * 1_000_000:
            continue
        yield p, st.st_size, st.st_mtime


def run_changed(c, cfg, vision, stop, folders):
    """A pass over only the folders the event stream named."""
    roots = configured_roots(cfg)
    listed, scopes = scan_changed(c, roots, folders, cfg.get("files_max_mb", 200), cfg.get("files_index_code", False))
    if stop.is_set() or not cfg.get("fileindex", True):
        _PASS_COMPLETE[0] = False
        return 0, 0
    known = {}
    for folder, recursive in scopes:
        lo = folder.rstrip(os.sep) + os.sep
        for r in c.execute("SELECT id, path, size, mtime, sha FROM files WHERE path>=? AND path<?",
                           (lo, lo[:-1] + chr(ord(os.sep) + 1))):
            if recursive or os.path.dirname(r["path"]) == folder:
                known[r["path"]] = (r["id"], r["size"], r["mtime"], r["sha"])
    for path, *_ in listed:
        if path not in known:
            r = c.execute("SELECT id, path, size, mtime, sha FROM files WHERE path=?", (path,)).fetchone()
            if r:
                known[path] = (r["id"], r["size"], r["mtime"], r["sha"])
    seen = {path for path, _, _ in listed}
    todo = [(path, size, mtime) for path, size, mtime in listed
            if not known.get(path) or known[path][1] != size or abs(known[path][2] - mtime) > 1]
    gone = [known[path][0] for path in known.keys() - seen if _accessible(path)]
    total = c.execute("SELECT COUNT(*) FROM files").fetchone()[0] + len(todo)
    return _apply(c, cfg, vision, stop, roots, known, todo, gone, total)


class ChangeWatch:
    """Folders changed under the index roots since the last read(), from macOS FSEvents. read() returns None when
    a full walk is needed (events dropped, too many folders, a root moved, or the stream isn't running)."""
    MAX_FOLDERS = 4096

    def __init__(self, roots):
        from findwatch_mac import MacFindWatch

        outer = self

        class Watch(MacFindWatch):
            def _receive(self, _stream, _info, count, paths, flags, _ids):
                outer._receive(self, count, paths, flags)

        self.roots = list(roots)
        self._lock = threading.Lock()
        self._folders, self._overflow = set(), False
        self._watches = []
        try:
            for root in self.roots:
                self._watches.append(Watch(root, None))
        except Exception:
            self.close()
            raise

    def _receive(self, watch, count, paths, flags):
        from findwatch_mac import _REPLACED, _RESCAN
        with self._lock:
            for i in range(count):
                if flags[i] & (_RESCAN | _REPLACED) or not paths[i]:
                    self._overflow = True
                    continue
                p = os.fsdecode(paths[i])
                is_dir = flags[i] & 0x20000  # kFSEventStreamEventFlagItemIsDir
                folder = p if is_dir else os.path.dirname(p)
                # Cheap filter by name so build churn in hidden or development folders never fills the set.
                if any(part.startswith(".") or BUNDLE_DIR.search(part) for part in folder.split(os.sep)):
                    continue
                if SKIP_DIRS.search(folder.replace("/", "\\") + "\\"):
                    continue
                if is_dir:  # a folder created, removed or renamed: its parent's listing changed too
                    self._folders.add(os.path.dirname(p))
                self._folders.add(folder)
                if len(self._folders) > self.MAX_FOLDERS:
                    self._overflow = True
                    self._folders = set()

    def read(self):
        with self._lock:
            folders, self._folders = self._folders, set()
            if self._overflow:
                self._overflow = False
                return None
            return folders

    def close(self):
        for w in self._watches:
            try:
                w.close()
            except Exception:
                pass
        self._watches = []


def _start_watch(roots):
    if sys.platform != "darwin" or not roots:
        return None
    try:
        return ChangeWatch(roots)
    except Exception as e:
        log.info("file changes can't be watched (%s): walking every folder on each pass", e)
        return None


def main():
    if sys.platform == "darwin":
        raise SystemExit("The Mac service runs the file indexer with access to its protected database.")
    shieldpolicy.install()
    mr.DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=mr.DATA / "fileindex.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)  # below normal
    else:
        os.nice(5)  # the same "below normal" on macOS / Linux
    import socket
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 18203))  # single instance
    except OSError:
        return
    run(mr.load_config(), threading.Event(), once="--once" in sys.argv)


def run(cfg, stop, *, once=False, start_model=None):
    while not stop.is_set() and not cfg.get("fileindex", True):
        if once or stop.wait(2):
            return
    if stop.is_set():
        return
    init_files_db()
    c = files_db()
    try:
        _scan_loop(c, cfg, stop, once, start_model)
    finally:
        c.close()


def _scan_loop(c, cfg, stop, once, start_model):
    import imagesearch
    vision = None
    tried_legacy_vision = False
    # macOS: after one full walk, a pass looks only at the folders FSEvents named (none changed: no walk at all), and
    # walks everything again once a day or whenever events were dropped or a pass didn't finish.
    watch, last_full, full_done = None, 0.0, False
    try:
        while not stop.is_set():
            if not cfg.get("fileindex", True):
                if once or stop.wait(2):
                    return
                continue
            roots = configured_roots(cfg)
            if start_model and roots:
                if not wait_for_power(cfg, stop, current="", roots=roots):
                    continue
                try:
                    start_model()
                except (OSError, ValueError):
                    log.info("File indexing is waiting for the embedding model.")
                    if once or stop.wait(30):
                        return
                    continue
            for _ in range(60 if roots else 0):  # wait for Capy Space's embedding server
                if mr._port_open(cfg["embed_port"]):
                    break
                if stop.wait(2) or not cfg.get("fileindex", True):
                    break
            if stop.is_set() or not cfg.get("fileindex", True):
                continue
            try:
                st = json.loads(STATUS.read_text()) if STATUS.exists() else {}
                if not wait_for_power(cfg, stop, done=st.get("done", 0), total=st.get("total", 0), current="", roots=roots):
                    continue
                if roots:
                    vision = imagesearch.vision() or vision
                    if vision is None and not tried_legacy_vision:
                        tried_legacy_vision = True
                        try:
                            vision = VisionEmbedder()
                        except Exception:
                            log.exception("vision model unavailable; images indexed by name and text only")
                    if vision is not None:
                        refresh_image_vectors(c, cfg, vision, stop)  # a new photo model re-embeds every photo once
                t = time.time()
                folders = None
                if (watch is not None and watch.roots == roots and full_done
                        and time.monotonic() - last_full < FULL_RESCAN_HOURS * 3600):
                    folders = watch.read()  # None: events were dropped, walk everything
                if folders is not None:
                    new, gone = run_changed(c, cfg, vision, stop, folders) if folders else (0, 0)
                    full_done = _PASS_COMPLETE[0] or not folders
                else:
                    if watch is None or watch.roots != roots:
                        if watch is not None:
                            watch.close()
                        watch = _start_watch(roots)  # before the walk, so nothing that changes during it is missed
                    elif watch is not None:
                        watch.read()  # the walk covers whatever it held
                    new, gone = run_once(c, cfg, vision, stop)
                    full_done = _PASS_COMPLETE[0]
                    if full_done:
                        last_full = time.monotonic()
                if new or gone:
                    log.info("indexed %d files, removed %d, in %.0fs%s", new, gone, time.time() - t,
                             "" if folders is None else f" ({len(folders)} changed folders)")
                if roots and not stop.is_set() and cfg.get("fileindex", True) and cfg.get("files_captions", True):
                    t = time.time()
                    n = caption_images(c, cfg, stop)
                    if n:
                        log.info("described %d images in %.0fs", n, time.time() - t)
            except Exception:
                log.exception("scan")
            if once:
                break
            due = time.monotonic() + cfg.get("files_rescan_minutes", 10) * 60
            roots = cfg.get("files_roots")
            while time.monotonic() < due and cfg.get("fileindex", True):
                if stop.wait(2) or cfg.get("files_roots") != roots:
                    break
    finally:
        if watch is not None:
            watch.close()


if __name__ == "__main__":
    main()
