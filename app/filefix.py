"""Quick file fixes: shrink, resize and convert images, videos and PDFs, and batch-rename files with AI suggestions.

Everything runs on this computer. Originals are never changed: each fix writes a new file beside the original
("photo (smaller).jpg"), and a rename can be undone from the same panel.

* Images use Pillow. HEIC photos are read through macOS's `sips` on a Mac.
* PDFs use pypdf: content streams are compressed and large embedded pictures are scaled down and re-encoded.
* Videos use ffmpeg when it is installed (bundled `bin/ffmpeg` first, then PATH). A Mac without ffmpeg can still
  shrink and convert to MP4 or MOV with Apple's built-in `avconvert`.
* AI rename asks the local chat model for short descriptive names from each file's name, dates and a text snippet.

Entry points: the Tools page ("Quick file fixes"), Finder's Quick Actions, Explorer's right-click menu
(`pythonw filefix.py stage <file>`), the drop shelf and the launcher. The HTTP routes live under /api/filefix/.
"""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv"}
PDF_EXT = {".pdf"}
IMAGE_TARGETS = ("jpg", "png", "webp", "pdf", "heic")
VIDEO_TARGETS = ("mp4", "mov", "gif", "m4a")
LEVELS: dict[str, dict[str, Any]] = {
    # JPEG/WebP quality, longest edge (None keeps it), whether PNGs may be reduced to 256 colours,
    # ffmpeg CRF, video longest edge, PDF picture longest edge.
    "light": {"quality": 85, "edge": None, "quantize": False, "crf": 23, "video_edge": 2160, "pdf_edge": 2400},
    "balanced": {"quality": 75, "edge": None, "quantize": True, "crf": 28, "video_edge": 1920, "pdf_edge": 1600},
    "small": {"quality": 60, "edge": 2048, "quantize": True, "crf": 32, "video_edge": 1280, "pdf_edge": 1100},
}
MAX_FILES = 200
MAX_AI_FILES = 40
MAX_NAME = 80
_INVALID = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def kind(path) -> str:
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in PDF_EXT:
        return "pdf"
    return "other"


def check_paths(paths, limit: int = MAX_FILES) -> list[Path]:
    """Absolute paths to existing regular files, duplicates removed, order kept."""
    if not isinstance(paths, list) or not paths:
        raise ValueError("Choose at least one file.")
    if len(paths) > limit:
        raise ValueError(f"Choose up to {limit} files at a time.")
    out: list[Path] = []
    seen = set()
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Each file needs a full path.")
        p = Path(raw.strip().strip('"'))
        if not p.is_absolute():
            raise ValueError(f"Use the full path for {p.name}.")
        try:
            import shieldpolicy
            shieldpolicy.require_local_path(p)
        except ImportError:
            pass
        if not p.is_file():
            raise LookupError(f"{p.name} is not a file that Capy can reach.")
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def unique_path(folder: Path, stem: str, ext: str) -> Path:
    """`folder/stem.ext`, or `stem 2.ext`, `stem 3.ext`… so nothing is ever overwritten."""
    candidate = folder / f"{stem}{ext}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem} {n}{ext}"
        n += 1
    return candidate


def output_for(src: Path, label: str, ext: str | None = None, folder: Path | None = None) -> Path:
    ext = ext if ext is not None else src.suffix
    return unique_path(folder or src.parent, f"{src.stem} ({label})", ext)


def _tool(name: str) -> str | None:
    here = Path(__file__).resolve().parent.parent / "bin"
    exe = name + (".exe" if sys.platform == "win32" else "")
    for candidate in (here / exe, here / "ffmpeg" / exe):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def ffmpeg() -> str | None:
    return _tool("ffmpeg")


def avconvert() -> str | None:
    return "/usr/bin/avconvert" if sys.platform == "darwin" and os.path.exists("/usr/bin/avconvert") else None


def capabilities() -> dict:
    """What this computer can do, for the panel to show or grey out."""
    video = bool(ffmpeg() or avconvert())
    hint = ""
    if not video:
        hint = ("Install ffmpeg to shrink and convert videos: winget install Gyan.FFmpeg" if sys.platform == "win32"
                else "Install ffmpeg to shrink and convert videos: brew install ffmpeg")
    targets = {"image": [t for t in IMAGE_TARGETS if t != "heic" or sys.platform == "darwin"],
               "video": [t for t in VIDEO_TARGETS if ffmpeg() or t in ("mp4", "mov")] if video else [],
               "pdf": []}
    return {"video": video, "video_hint": hint, "gif": bool(ffmpeg()), "targets": targets,
            "levels": list(LEVELS), "image_ext": sorted(IMAGE_EXT), "video_ext": sorted(VIDEO_EXT)}


# ---------------------------------------------------------------- images

def open_image(src: Path):
    from PIL import Image, ImageOps
    if src.suffix.lower() in (".heic", ".heif"):
        try:
            img = Image.open(src)  # works when a HEIF plugin is installed
            img.load()
        except Exception:
            if sys.platform != "darwin":
                raise ValueError(f"{src.name}: HEIC photos need a Mac, or convert them on the phone first.") from None
            tmp = Path(tempfile.mkdtemp(prefix="capy-heic-")) / "photo.png"
            run = subprocess.run(["/usr/bin/sips", "-s", "format", "png", str(src), "--out", str(tmp)],
                                 capture_output=True, timeout=120)
            if run.returncode != 0 or not tmp.exists():
                raise ValueError(f"{src.name}: macOS could not read this photo.") from None
            img = Image.open(tmp)
            img.load()
            shutil.rmtree(tmp.parent, ignore_errors=True)
    else:
        img = Image.open(src)
        img.load()
    return ImageOps.exif_transpose(img) or img


def _fit(img, edge: int | None = None, percent: float | None = None):
    from PIL import Image
    w, h = img.size
    if percent:
        scale = max(0.01, min(float(percent), 100.0)) / 100.0
    elif edge and max(w, h) > edge:
        scale = edge / max(w, h)
    else:
        return img
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return img.resize(size, Image.Resampling.LANCZOS)


def _save_image(img, dst: Path, quality: int, quantize: bool = False, icc: bytes | None = None):
    ext = dst.suffix.lower()
    extra = {"icc_profile": icc} if icc else {}
    if ext in (".jpg", ".jpeg"):
        if img.mode not in ("RGB", "L"):
            img = _flatten(img)
        img.save(dst, "JPEG", quality=quality, optimize=True, progressive=True, **extra)
    elif ext == ".webp":
        img.save(dst, "WEBP", quality=quality, method=6, **extra)
    elif ext == ".png":
        if quantize and img.mode in ("RGB", "RGBA", "L", "LA"):
            src = img.convert("RGBA") if img.mode in ("LA", "RGBA") else img.convert("RGB")
            method = 2 if src.mode == "RGBA" else 0  # FASTOCTREE handles alpha; MEDIANCUT looks best otherwise
            img = src.quantize(colors=256, method=method, dither=1)
        img.save(dst, "PNG", optimize=True, **extra)
    elif ext == ".pdf":
        _flatten(img).save(dst, "PDF", resolution=144.0, quality=quality)
    elif ext == ".gif":
        img.save(dst, "GIF", optimize=True)
    elif ext in (".tif", ".tiff"):
        img.save(dst, "TIFF", compression="tiff_lzw", **extra)
    elif ext == ".bmp":
        _flatten(img).save(dst, "BMP")
    elif ext in (".heic", ".heif"):
        _save_heic(img, dst, quality)
    else:
        raise ValueError(f"Capy can't write {ext} images.")


def _flatten(img):
    from PIL import Image
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB") if img.mode != "RGB" else img


def _save_heic(img, dst: Path, quality: int):
    if sys.platform != "darwin":
        raise ValueError("Saving HEIC needs a Mac.")
    tmp = Path(tempfile.mkdtemp(prefix="capy-heic-")) / "photo.png"
    try:
        img.save(tmp, "PNG")
        run = subprocess.run(["/usr/bin/sips", "-s", "format", "heic", "-s", "formatOptions", str(quality),
                              str(tmp), "--out", str(dst)], capture_output=True, timeout=120)
        if run.returncode != 0 or not dst.exists():
            raise ValueError("macOS could not save this photo as HEIC.")
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def shrink_image(src: Path, level: str = "balanced", folder: Path | None = None) -> Path:
    opts = LEVELS[level]
    img = open_image(src)
    icc = img.info.get("icc_profile")
    img = _fit(img, opts["edge"])
    ext = src.suffix.lower()
    # Formats that only get bigger or that Pillow can't write well are saved as JPEG (or PNG with transparency).
    if ext in (".bmp", ".tif", ".tiff", ".heic", ".heif"):
        ext = ".png" if img.mode in ("RGBA", "LA", "P") and ext != ".heic" else ".jpg"
    dst = output_for(src, "smaller", ext, folder)
    _save_image(img, dst, opts["quality"], opts["quantize"], icc)
    return dst


def resize_image(src: Path, edge: int | None = None, percent: float | None = None, folder: Path | None = None) -> Path:
    if not edge and not percent:
        raise ValueError("Choose a size: the longest side in pixels, or a percentage.")
    if edge is not None and not 16 <= int(edge) <= 20000:
        raise ValueError("Choose a longest side between 16 and 20,000 pixels.")
    img = open_image(src)
    icc = img.info.get("icc_profile")
    out = _fit(img, int(edge) if edge else None, percent)
    ext = src.suffix.lower()
    if ext in (".heic", ".heif"):
        ext = ".jpg"
    dst = output_for(src, f"{out.size[0]}×{out.size[1]}", ext, folder)
    _save_image(out, dst, 88, False, icc)
    return dst


def convert_image(src: Path, target: str, folder: Path | None = None) -> Path:
    target = target.lower().lstrip(".")
    if target not in IMAGE_TARGETS:
        raise ValueError("Choose JPG, PNG, WebP, PDF or HEIC.")
    ext = ".jpg" if target == "jpg" else f".{target}"
    if src.suffix.lower() == ext or (ext == ".jpg" and src.suffix.lower() == ".jpeg"):
        raise ValueError(f"{src.name} is already {target.upper()}.")
    img = open_image(src)
    dst = unique_path(folder or src.parent, src.stem, ext)
    _save_image(img, dst, 90, False, img.info.get("icc_profile"))
    return dst


def images_to_pdf(paths: list[Path], folder: Path | None = None) -> Path:
    pages = [_flatten(open_image(p)) for p in paths]
    first = paths[0]
    dst = unique_path(folder or first.parent, first.stem if len(paths) == 1 else f"{first.stem} and {len(paths) - 1} more", ".pdf")
    pages[0].save(dst, "PDF", resolution=144.0, save_all=True, append_images=pages[1:], quality=88)
    return dst


# ---------------------------------------------------------------- PDFs

def shrink_pdf(src: Path, level: str = "balanced", folder: Path | None = None) -> Path:
    from pypdf import PdfReader, PdfWriter
    from PIL import Image
    opts = LEVELS[level]
    reader = PdfReader(src)
    if reader.is_encrypted:
        raise ValueError(f"{src.name} is password-protected. Open it, remove the password, then try again.")
    writer = PdfWriter(clone_from=reader)
    for page in writer.pages:
        try:
            images = list(page.images)
        except Exception:
            images = []
        for image in images:
            try:
                pic = image.image
                if pic is None or max(pic.size) < 300:
                    continue
                if pic.mode not in ("RGB", "L"):
                    pic = _flatten(pic)
                if max(pic.size) > opts["pdf_edge"]:
                    pic.thumbnail((opts["pdf_edge"], opts["pdf_edge"]), Image.Resampling.LANCZOS)
                image.replace(pic, quality=opts["quality"])
            except Exception:
                continue  # masks, JBIG2 and other pictures Pillow can't re-encode stay as they are
        try:
            page.compress_content_streams()
        except Exception:
            pass
    try:
        writer.compress_identical_objects()
    except Exception:
        pass
    if reader.metadata:
        writer.add_metadata({k: v for k, v in reader.metadata.items() if isinstance(v, str)})
    dst = output_for(src, "smaller", ".pdf", folder)
    with open(dst, "wb") as fh:
        writer.write(fh)
    return dst


def merge_pdfs(paths: list[Path], folder: Path | None = None) -> Path:
    from pypdf import PdfWriter
    writer = PdfWriter()
    for p in paths:
        writer.append(str(p))
    dst = unique_path(folder or paths[0].parent, f"{paths[0].stem} (combined)", ".pdf")
    with open(dst, "wb") as fh:
        writer.write(fh)
    return dst


# ---------------------------------------------------------------- videos

def video_command(src: Path, dst: Path, mode: str, level: str = "balanced") -> list[str]:
    """The ffmpeg (or avconvert) command for one video job. Pure, for tests."""
    opts = LEVELS[level]
    edge = opts["video_edge"]
    target = dst.suffix.lower()
    exe = ffmpeg()
    if exe:
        base = [exe, "-hide_banner", "-nostdin", "-y", "-i", str(src)]
        if target == ".gif":
            return base + ["-vf", "fps=12,scale='min(720,iw)':-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
                           "-loop", "0", str(dst)]
        if target == ".m4a":
            return base + ["-vn", "-c:a", "aac", "-b:a", "160k", str(dst)]
        scale = f"scale='if(gte(iw,ih),min({edge},iw),-2)':'if(gte(iw,ih),-2,min({edge},ih))'"
        crf = str(opts["crf"] if mode == "shrink" else 20)
        return base + ["-vf", scale, "-c:v", "libx264", "-preset", "veryfast", "-crf", crf, "-pix_fmt", "yuv420p",
                       "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)]
    av = avconvert()
    if av and target in (".mp4", ".mov"):
        preset = {"light": "PresetHEVCHighestQuality", "balanced": "PresetHEVC1920x1080",
                  "small": "Preset1280x720"}[level] if mode == "shrink" else "PresetHighestQuality"
        return [av, "--source", str(src), "--output", str(dst), "--preset", preset, "--replace"]
    raise ValueError(capabilities()["video_hint"] or "This computer can't convert videos.")


def run_video(src: Path, dst: Path, mode: str, level: str, job: "Job") -> Path:
    cmd = video_command(src, dst, mode, level)
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags)
    job.proc = proc
    try:
        _, err = proc.communicate()
    finally:
        job.proc = None
    if job.cancelled:
        dst.unlink(missing_ok=True)
        raise InterruptedError("Stopped.")
    if proc.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        dst.unlink(missing_ok=True)
        tail = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["unknown error"]
        raise ValueError(f"{src.name}: the video could not be converted ({tail[0][:160]}).")
    return dst


# ---------------------------------------------------------------- jobs

class Job:
    def __init__(self, op: str, paths: list[Path], opts: dict):
        self.id = uuid.uuid4().hex[:12]
        self.op, self.paths, self.opts = op, paths, opts
        self.results: list[dict] = []
        self.state = "queued"
        self.current = ""
        self.cancelled = False
        self.proc: subprocess.Popen | None = None
        self.started = time.time()

    def view(self) -> dict:
        before = sum(r.get("before", 0) for r in self.results if r.get("out"))
        after = sum(r.get("after", 0) for r in self.results if r.get("out"))
        return {"id": self.id, "op": self.op, "state": self.state, "current": self.current, "total": len(self.paths),
                "done": len(self.results), "results": self.results, "before": before, "after": after}

    def cancel(self):
        self.cancelled = True
        if self.proc is not None:
            try:
                self.proc.terminate()
            except OSError:
                pass


JOBS: dict[str, Job] = {}
_jobs_lock = threading.Lock()
_worker = threading.Semaphore(1)  # one heavy job at a time keeps the computer responsive


def _one(job: Job, src: Path) -> list[Path]:
    op, opts = job.op, job.opts
    level = opts.get("level", "balanced")
    if level not in LEVELS:
        raise ValueError("Choose light, balanced or small.")
    folder = None
    k = kind(src)
    if op == "shrink":
        if k == "image":
            return [shrink_image(src, level, folder)]
        if k == "pdf":
            return [shrink_pdf(src, level, folder)]
        if k == "video":
            # ffmpeg writes MP4; avconvert keeps a MOV a MOV.
            ext = src.suffix.lower() if not ffmpeg() and src.suffix.lower() in (".mp4", ".mov") else ".mp4"
            return [run_video(src, output_for(src, "smaller", ext, folder), "shrink", level, job)]
        raise ValueError(f"{src.name}: Capy can shrink pictures, PDFs and videos.")
    if op == "resize":
        if k != "image":
            raise ValueError(f"{src.name}: only pictures can be resized here. Use Shrink for videos and PDFs.")
        return [resize_image(src, opts.get("edge"), opts.get("percent"), folder)]
    if op == "convert":
        target = str(opts.get("to", "")).lower()
        if k == "image":
            return [convert_image(src, target, folder)]
        if k == "video":
            if target not in VIDEO_TARGETS:
                raise ValueError("Choose MP4, MOV, GIF or M4A for videos.")
            ext = f".{target}"
            if src.suffix.lower() == ext:
                raise ValueError(f"{src.name} is already {target.upper()}.")
            return [run_video(src, unique_path(src.parent, src.stem, ext), "convert", level, job)]
        raise ValueError(f"{src.name}: Capy converts pictures and videos. Use Combine for PDFs.")
    raise ValueError("Unknown file fix.")


def _run(job: Job):
    with _worker:
        job.state = "running"
        try:
            if job.op in ("pdf", "combine"):
                job.current = job.paths[0].name
                if job.op == "pdf":
                    if any(kind(p) != "image" for p in job.paths):
                        raise ValueError("Choose only pictures to make a PDF.")
                    out = images_to_pdf(job.paths)
                else:
                    if any(kind(p) != "pdf" for p in job.paths):
                        raise ValueError("Choose only PDFs to combine.")
                    if len(job.paths) < 2:
                        raise ValueError("Choose two or more PDFs to combine.")
                    out = merge_pdfs(job.paths)
                job.results.append({"src": str(job.paths[0]), "out": str(out), "before": sum(p.stat().st_size for p in job.paths),
                                    "after": out.stat().st_size})
            else:
                for src in job.paths:
                    if job.cancelled:
                        break
                    job.current = src.name
                    before = src.stat().st_size
                    try:
                        outs = _one(job, src)
                        out = outs[0]
                        after = out.stat().st_size
                        result = {"src": str(src), "out": str(out), "before": before, "after": after}
                        if job.op == "shrink" and after >= before:
                            out.unlink(missing_ok=True)  # never leave a "smaller" copy that's bigger
                            result = {"src": str(src), "before": before, "note": "Already as small as Capy can make it."}
                        job.results.append(result)
                    except InterruptedError:
                        break
                    except Exception as exc:  # one bad file shouldn't stop the batch
                        job.results.append({"src": str(src), "before": before, "error": _plain(exc, src)})
        except Exception as exc:
            job.results.append({"src": str(job.paths[0]), "error": _plain(exc, job.paths[0])})
        job.current = ""
        job.state = "cancelled" if job.cancelled else "done"


def _plain(exc: Exception, src: Path) -> str:
    text = str(exc).strip()
    if isinstance(exc, (ValueError, LookupError)) and text:
        return text
    if isinstance(exc, PermissionError):
        return f"{src.name}: Capy isn't allowed to write in this folder."
    if isinstance(exc, OSError):
        return f"{src.name}: {exc.strerror or 'the file could not be read or written'}."
    return f"{src.name}: this file could not be fixed ({type(exc).__name__})."


def start(op: str, paths: Any, opts: dict | None = None) -> dict:
    if op not in ("shrink", "resize", "convert", "pdf", "combine"):
        raise ValueError("Unknown file fix.")
    files = check_paths(paths)
    job = Job(op, files, dict(opts or {}))
    with _jobs_lock:
        for old in [k for k, j in JOBS.items() if j.state in ("done", "cancelled") and time.time() - j.started > 3600]:
            JOBS.pop(old, None)
        JOBS[job.id] = job
    threading.Thread(target=_run, args=(job,), daemon=True, name=f"filefix-{job.id}").start()
    return job.view()


def run_now(op: str, paths: list, opts: dict | None = None, timeout: float = 3600) -> dict:
    """Start a job and wait for it (the command line and tests)."""
    view = start(op, paths, opts)
    job = JOBS[view["id"]]
    deadline = time.time() + timeout
    while job.state in ("queued", "running") and time.time() < deadline:
        time.sleep(0.05)
    return job.view()


# ---------------------------------------------------------------- rename

def clean_name(name: str) -> str:
    """A safe filename stem: no path separators, reserved names or trailing dots, at most MAX_NAME characters."""
    name = _INVALID.sub(" ", str(name or ""))
    name = re.sub(r"\s+", " ", name).strip().strip(".").strip()
    name = name[:MAX_NAME].rstrip(" .")
    if name.lower() in _RESERVED:
        name = f"{name} file"
    return name


def _fmt_date(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")


def _case(text: str, style: str) -> str:
    if style == "lower":
        return text.lower()
    if style == "upper":
        return text.upper()
    if style == "title":
        return " ".join(w[:1].upper() + w[1:] for w in text.split(" "))
    if style == "kebab":
        return re.sub(r"[\s_]+", "-", text.strip()).lower()
    if style == "snake":
        return re.sub(r"[\s-]+", "_", text.strip()).lower()
    return text


def pattern_names(paths: list[Path], pattern: str = "{name}", find: str = "", replace: str = "",
                  case: str = "", start: int = 1, regex: bool = False) -> list[str]:
    """New stems for a batch. Tokens: {name} {n} {n:03} {date} {ext} {parent}."""
    if not pattern or len(pattern) > 200:
        raise ValueError("Write a name pattern, for example {name} or Trip {n:02}.")
    out = []
    digits = len(str(start + len(paths) - 1))
    for i, p in enumerate(paths):
        stem = p.stem
        if find:
            if regex:
                try:
                    stem = re.sub(find, replace, stem)
                except re.error as exc:
                    raise ValueError(f"The search pattern isn't valid: {exc}.") from None
            else:
                stem = stem.replace(find, replace)

        def token(m):
            key, spec = m.group(1), m.group(2)
            if key == "name":
                return stem
            if key == "n":
                n = start + i
                if spec and re.fullmatch(r"0\d", spec):
                    return f"{n:0{int(spec[1])}d}"
                return f"{n:0{digits}d}" if spec == "auto" else str(n)
            if key == "date":
                return _fmt_date(p)
            if key == "ext":
                return p.suffix.lstrip(".").lower()
            if key == "parent":
                return p.parent.name
            return m.group(0)

        new = re.sub(r"\{(name|n|date|ext|parent)(?::([0-9a-z]+))?\}", token, pattern)
        out.append(clean_name(_case(new, case)))
    return out


def plan_renames(paths: list[Path], stems: list[str]) -> list[dict]:
    """[{src, new, name, status}] with clashes marked. A file keeps its extension."""
    if len(paths) != len(stems):
        raise ValueError("Each file needs one new name.")
    taken = {os.path.normcase(str(p)) for p in paths}
    planned: dict[str, int] = {}
    rows: list[dict] = []
    for p, stem in zip(paths, stems):
        stem = clean_name(stem)
        name = f"{stem}{p.suffix}"
        target = p.with_name(name)
        key = os.path.normcase(str(target))
        status = "ok"
        if not stem:
            status, name, target = "empty", p.name, p
        elif target == p:
            status = "same"
        elif key in planned:
            status = "duplicate"
        elif target.exists() and key not in taken:
            status = "exists"
        elif target.exists() and os.path.normcase(target.name) == os.path.normcase(p.name):
            status = "ok"  # a change of capitals only
        planned.setdefault(key, len(rows))
        rows.append({"src": str(p), "new": str(target), "name": name, "status": status})
    return rows


def _undo_file(data_dir: Path) -> Path:
    return Path(data_dir) / "filefix-renames.json"


def _move_all(todo: list[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """Rename every (src, new) through temporary names first, so swaps and capital-only changes work.
    On any failure everything is put back and ValueError is raised."""
    moved: list[tuple[Path, Path]] = []
    temps: list[tuple[Path, Path, Path]] = []
    try:
        for src, new in todo:
            tmp = src.with_name(f".capy-rename-{uuid.uuid4().hex[:8]}{src.suffix}")
            os.rename(src, tmp)
            temps.append((src, tmp, new))
        for src, tmp, new in temps:
            if new.exists():
                raise FileExistsError(errno.EEXIST, "a file with that name appeared", new.name)
            os.rename(tmp, new)
            moved.append((src, new))
    except OSError as exc:
        for src, new in reversed(moved):
            try:
                os.rename(new, src)
            except OSError:
                pass
        done = {s for s, _ in moved}
        for src, tmp, _ in temps:
            if src not in done and tmp.exists():
                try:
                    os.rename(tmp, src)
                except OSError:
                    pass
        raise ValueError(f"Nothing was renamed: {exc.strerror or exc}.") from None
    return moved


def apply_renames(rows: list[dict], data_dir: Path) -> dict:
    """Rename every "ok" row. Two passes through temporary names, so swaps and capital-only changes work."""
    todo = [(Path(r["src"]), Path(r["new"])) for r in rows if r.get("status") == "ok"]
    if not todo:
        raise ValueError("No files need a new name.")
    check_paths([str(s) for s, _ in todo])
    for src, new in todo:
        if new.parent != src.parent:
            raise ValueError("Renaming keeps each file in its folder.")
    sources = {os.path.normcase(str(s)) for s, _ in todo}
    for _, new in todo:
        if new.exists() and os.path.normcase(str(new)) not in sources:
            raise ValueError(f"{new.name} already exists. Preview again.")
    moved = _move_all(todo)
    record = {"t": time.time(), "pairs": [[str(s), str(n)] for s, n in moved]}
    try:
        _undo_file(data_dir).write_text(json.dumps(record), encoding="utf-8")
    except OSError:
        pass
    return {"renamed": len(moved), "undo": True}


def undo_renames(data_dir: Path) -> dict:
    f = _undo_file(data_dir)
    try:
        record = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise LookupError("There's no rename to undo.") from None
    todo, problems = [], []
    for old, new in record.get("pairs", []):
        old_p, new_p = Path(old), Path(new)
        if new_p.exists():
            todo.append((new_p, old_p))
        else:
            problems.append(new_p.name)
    names = {os.path.normcase(str(s)) for s, _ in todo}
    for _, target in todo:
        if target.exists() and os.path.normcase(str(target)) not in names:
            raise ValueError(f"{target.name} exists again, so Capy left the names as they are.")
    back = len(_move_all(todo)) if todo else 0
    f.unlink(missing_ok=True)
    return {"restored": back, "skipped": problems}


def file_hint(p: Path, limit: int = 500) -> dict:
    """What the model may know about a file: name, type, date and a short text snippet (stays on this computer)."""
    info = {"name": p.name, "type": kind(p) if kind(p) != "other" else (p.suffix.lstrip(".").lower() or "file"),
            "modified": _fmt_date(p)}
    try:
        if kind(p) == "image":
            from PIL import Image
            with Image.open(p) as img:
                exif = img.getexif()
                when = exif.get(36867) or exif.get(306)
                if when:
                    info["taken"] = str(when)[:10].replace(":", "-")
                model = exif.get(272)
                if model:
                    info["camera"] = str(model)[:40]
                info["size"] = f"{img.width}x{img.height}"
        elif kind(p) == "pdf":
            from pypdf import PdfReader
            reader = PdfReader(p)
            title = reader.metadata.get("/Title") if reader.metadata else None
            if title:
                info["title"] = str(title)[:120]
            text = (reader.pages[0].extract_text() or "") if reader.pages else ""
            info["text"] = re.sub(r"\s+", " ", text).strip()[:limit]
        elif p.suffix.lower() in (".txt", ".md", ".csv", ".json", ".html", ".py", ".js", ".log", ".rtf"):
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                info["text"] = re.sub(r"\s+", " ", fh.read(limit * 2)).strip()[:limit]
        elif p.suffix.lower() == ".docx":
            import zipfile
            with zipfile.ZipFile(p) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            info["text"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", xml)).strip()[:limit]
    except Exception:
        pass
    return info


AI_PROMPT = """Suggest a short, descriptive filename for each file below, the kind a tidy person would choose.
Rules: 2 to 6 words, no file extension, no dates unless the content is about a specific date, keep useful
existing names, use the same style for every file{style}. Answer with JSON only:
[{{"i": 0, "name": "..."}}, ...]

Files:
{files}"""


def ai_prompt(hints: list[dict], style: str = "") -> str:
    styles = {"kebab": " (lowercase words joined with hyphens)", "snake": " (lowercase words joined with underscores)",
              "title": " (Title Case words separated by spaces)", "lower": " (lowercase words separated by spaces)"}
    lines = [f"{i}. " + json.dumps(h, ensure_ascii=False) for i, h in enumerate(hints)]
    return AI_PROMPT.format(style=styles.get(style, " (words separated by spaces, sentence case)"), files="\n".join(lines))


def parse_ai(reply: str, count: int) -> list[str | None]:
    """Names from the model's JSON reply, by index. Missing or unusable entries are None."""
    names: list[str | None] = [None] * count
    match = re.search(r"\[.*\]", reply or "", re.S)
    if not match:
        return names
    try:
        items = json.loads(match.group(0))
    except ValueError:
        return names
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        i, name = item.get("i"), item.get("name")
        if isinstance(i, int) and 0 <= i < count and isinstance(name, str):
            stem = clean_name(re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.strip()))
            names[i] = stem or None
    return names


def ai_names(paths: list[Path], llm, style: str = "") -> list[str]:
    if len(paths) > MAX_AI_FILES:
        raise ValueError(f"Ask for AI names for up to {MAX_AI_FILES} files at a time.")
    hints = [file_hint(p) for p in paths]
    names: list[str | None] = [None] * len(paths)
    for lo in range(0, len(paths), 10):  # small batches keep the local model's answers accurate
        chunk = hints[lo:lo + 10]
        try:
            reply = llm(ai_prompt(chunk, style))
        except PermissionError:
            raise
        except Exception as exc:
            raise ValueError("The local model isn't ready. Try again in a moment, or use a name pattern.") from exc
        for j, name in enumerate(parse_ai(reply, len(chunk))):
            names[lo + j] = _case(name, style) if name and style else name
    return [n or p.stem for n, p in zip(names, paths)]


# ---------------------------------------------------------------- staging (Finder, Explorer, the drop shelf)

STAGED: dict = {"paths": [], "t": 0.0, "op": ""}
_stage_lock = threading.Lock()
STAGE_WINDOW = 1.5  # Explorer starts one process per selected file: gather the ones that arrive together


def stage(paths: Any, op: str = "") -> dict:
    files = check_paths(paths)
    with _stage_lock:
        now = time.time()
        if now - STAGED["t"] > STAGE_WINDOW:
            STAGED["paths"] = []
        known = {os.path.normcase(p) for p in STAGED["paths"]}
        STAGED["paths"].extend(str(p) for p in files if os.path.normcase(str(p)) not in known)
        del STAGED["paths"][MAX_FILES:]
        STAGED["t"] = now
        STAGED["op"] = op if op in ("shrink", "resize", "convert", "rename", "pdf", "combine") else STAGED["op"] or ""
        return {"staged": len(STAGED["paths"])}


def preselect(op: str) -> None:
    """The launcher's "Shrink files", "Rename files in bulk"…: the panel opens on that fix."""
    if op in ("shrink", "resize", "convert", "rename", "pdf", "combine"):
        with _stage_lock:
            STAGED["op"] = op


def show_panel(cfg: dict) -> dict:
    """Bring up Capy on the Quick file fixes page (Explorer's right-click menu; Finder goes through the Mac app).
    Explorer starts one process per selected file, so repeats within a moment are dropped."""
    with _stage_lock:
        if time.time() - _LAST.get("shown", 0.0) < STAGE_WINDOW:
            return {"ok": True}
        _LAST["shown"] = time.time()
    for name in ("__main__", "myrecall"):
        inbox = getattr(sys.modules.get(name), "HUB_INBOX", None)
        if isinstance(inbox, list):  # an open hub window switches to the page on its next poll
            inbox.append({"nav": "filefix", "t": time.time()})
            del inbox[:-10]
            break
    if sys.platform == "win32":
        import hubwin
        threading.Thread(target=hubwin.show_hub, args=(cfg, "filefix"), daemon=True).start()
    elif sys.platform == "darwin":
        import hubmac
        threading.Thread(target=hubmac.overlay_cmd, args=("show filefix",), daemon=True).start()
    return {"ok": True}


def take_staged() -> dict:
    """The files waiting for the panel. A second read within a few seconds gets the same files, because the page
    can be opened twice for one hand-off (the window's show message and its inbox)."""
    with _stage_lock:
        now = time.time()
        if not STAGED["paths"] and not STAGED["op"] and now - _LAST["t"] < 5:
            return dict(_LAST["view"])
        out = {"paths": list(STAGED["paths"]), "op": STAGED["op"]}
        STAGED.update(paths=[], t=0.0, op="")
        _LAST.update(t=now if out["paths"] else 0.0, view=out)
        return dict(out)


_LAST: dict = {"t": 0.0, "view": {"paths": [], "op": ""}, "shown": 0.0}


# ---------------------------------------------------------------- native file picker

_picking = threading.Lock()


def pick_files() -> list[str]:
    """The platform's own multi-file picker. Returns [] when cancelled."""
    if sys.platform == "darwin":
        script = ('const app = Application.currentApplication(); app.includeStandardAdditions = true; '
                  'app.chooseFile({withPrompt: "Choose files to fix", multipleSelectionsAllowed: true})'
                  '.map(f => f.toString()).join("\\n");')
        try:
            run = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
                                 capture_output=True, text=True, encoding="utf-8", timeout=600)
        except subprocess.TimeoutExpired:
            return []
        if run.returncode != 0:
            if "(-128)" in run.stderr:
                return []
            raise ValueError("macOS could not open the file picker.")
        return [line for line in run.stdout.splitlines() if line]
    if sys.platform == "win32":
        ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); Add-Type -AssemblyName System.Windows.Forms; "
                  "$o = New-Object System.Windows.Forms.Form; $o.TopMost = $true; "
                  "$d = New-Object System.Windows.Forms.OpenFileDialog; $d.Title = 'Choose files to fix'; $d.Multiselect = $true; "
                  "if ($d.ShowDialog($o) -eq 'OK') { $d.FileNames -join \"`n\" }")
        run = subprocess.run([str(ps), "-NoProfile", "-STA", "-Command", script], capture_output=True, text=True,
                             encoding="utf-8", timeout=600, creationflags=0x08000000)
        return [line.strip() for line in run.stdout.splitlines() if line.strip()]
    raise ValueError("Paste the full paths of the files to fix.")


# ---------------------------------------------------------------- HTTP

MAX_BODY = 512 * 1024


def handle(h, path: str, ctx: dict):
    """POST /api/filefix/<action>. File work needs no unlock; AI names use the private local model, which does."""
    action = path.removeprefix("/api/filefix/")
    try:
        length = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        return h._json({"error": "A valid content length is required."}, 400)
    if h.headers.get("Transfer-Encoding") or not 0 <= length <= MAX_BODY:
        return h._json({"error": "Request size is outside the permitted range."}, 413)
    try:
        raw = h.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError("Invalid JSON request.") from None
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object.")
        return h._json(dispatch(action, body, ctx))
    except PermissionError as exc:
        return h._json({"error": str(exc) or "This action is unavailable."}, 403)
    except LookupError as exc:
        return h._json({"error": str(exc) or "Not found."}, 404)
    except ValueError as exc:
        return h._json({"error": str(exc) or "Invalid request."}, 400)
    except Exception:
        return h._json({"error": "Capy could not finish this file fix."}, 500)


def dispatch(action: str, body: dict, ctx: dict) -> dict:
    data_dir = Path(ctx.get("data") or tempfile.gettempdir())
    if action == "capabilities":
        return capabilities()
    if action == "stage":
        return stage(body.get("paths"), str(body.get("op", "")))
    if action == "staged":
        return take_staged()
    if action == "show":
        return show_panel(ctx.get("cfg") or {})
    if action == "pick":
        if not _picking.acquire(blocking=False):
            raise ValueError("A file picker is already open.")
        try:
            return {"paths": (ctx.get("pick_files") or pick_files)()}
        finally:
            _picking.release()
    if action == "start":
        return start(str(body.get("op", "")), body.get("paths"), body.get("opts") if isinstance(body.get("opts"), dict) else {})
    if action == "job":
        job = JOBS.get(str(body.get("id", "")))
        if not job:
            raise LookupError("That job has finished and been cleared.")
        return job.view()
    if action == "cancel":
        job = JOBS.get(str(body.get("id", "")))
        if job:
            job.cancel()
        return {"ok": True}
    if action == "reveal":
        target = Path(str(body.get("path", "")))
        if not target.is_absolute() or not target.exists():
            raise LookupError("That file has moved.")
        __import__("capyplatform").reveal(str(target))
        return {"ok": True}
    if action == "rename-preview":
        files = check_paths(body.get("paths"))
        if body.get("ai"):
            unlocked = ctx.get("unlocked") or (lambda: True)
            if not unlocked():
                raise PermissionError("Unlock Capy to get AI names. Name patterns work while it's locked.")
            llm = ctx.get("local_llm")
            if not llm:
                raise ValueError("AI names need Capy's local model.")
            stems = ai_names(files, llm, str(body.get("case", "")))
        elif isinstance(body.get("names"), list):
            stems = [str(n) for n in body["names"]]
        else:
            stems = pattern_names(files, str(body.get("pattern") or "{name}"), str(body.get("find", "")),
                                  str(body.get("replace", "")), str(body.get("case", "")),
                                  int(body.get("start", 1) or 1), bool(body.get("regex")))
        return {"rows": plan_renames(files, stems)}
    if action == "rename-apply":
        rows = body.get("rows")
        if not isinstance(rows, list) or not rows or len(rows) > MAX_FILES:
            raise ValueError("Preview the new names first.")
        files = check_paths([str(r.get("src", "")) for r in rows if isinstance(r, dict)])
        stems = [Path(str(r.get("name", ""))).stem if Path(str(r.get("name", ""))).suffix.lower() == f.suffix.lower()
                 else str(r.get("name", "")) for r, f in zip(rows, files)]
        return apply_renames(plan_renames(files, stems), data_dir)
    if action == "rename-undo":
        return undo_renames(data_dir)
    raise LookupError("Unknown file fix.")


# ---------------------------------------------------------------- command line (Explorer's right-click menu)

def _post(path: str, body: dict) -> dict:
    import urllib.request
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import hubipc
    import osenv
    root = osenv.profile_root()
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    token = (root / "data" / "token.txt").read_text().strip()
    req = urllib.request.Request(f"http://127.0.0.1:{int(cfg['web_port'])}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "X-MyRecall-Token": token, "X-MyRecall": "1"})
    with hubipc.open_request(req, timeout=30) as r:
        return json.loads(r.read())


def main(argv: list[str]) -> int:
    """`filefix.py stage [op] <file>…` hands files to the open panel. `filefix.py shrink <file>…` works in place."""
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "stage":
        op = rest[0] if rest and rest[0] in ("shrink", "resize", "convert", "rename", "pdf", "combine") else ""
        files = rest[1:] if op else rest
        _post("/api/filefix/stage", {"paths": [os.path.abspath(f) for f in files], "op": op})
        time.sleep(STAGE_WINDOW / 2)  # let the other selected files arrive, then open the panel once
        _post("/api/filefix/show", {})
        return 0
    if cmd in ("shrink", "pdf", "combine"):
        view = run_now(cmd, [os.path.abspath(f) for f in rest], {"level": "balanced"})
        for r in view["results"]:
            print(r.get("out") or r.get("error") or r.get("note"))
        return 0 if all(not r.get("error") for r in view["results"]) else 1
    print(f"Unknown command {cmd}.")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
