"""Capy Screenshot: the platform-neutral half of the screenshot tool (Shottr-style).

The Mac app (macos/Sources/CapySpace/Screenshot.swift) and the Windows helper (app/shotwin.py) own the capture
overlay, the editor and pinned shots. They share this module:

* `stitch(frames)` joins the frames of a scrolling capture into one tall image. It finds how far the content moved
  between two frames by matching rows, and keeps a sticky header or footer (rows that never move) only once.
* `render(image, marks)` draws markup (arrows, boxes, highlights, blur, text, numbered steps and measurements) on a
  shot. The Windows editor uses it; the Mac draws the same marks with AppKit.
* `save(...)` writes a finished shot to the Screenshots folder and returns where it went. The hub's
  /api/shots/save route also records the shot in clipboard history.

Everything here is pure image work with Pillow and numpy: no screen, clipboard or window access.
"""
from __future__ import annotations

import io
import math
import os
import re
import struct
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

PNG = b"\x89PNG\r\n\x1a\n"
MAX_SIDE = 32_000             # a scrolling capture may be tall, but not unbounded
MAX_PIXELS = 120_000_000
MAX_FRAMES = 400
MAX_UPLOAD = 200 * 1024 * 1024
SOURCES = ("region", "window", "screen", "scroll", "edit")
DEFAULT_COLOR = "#ff3b30"
MARK_TYPES = ("arrow", "rect", "highlight", "blur", "text", "step", "measure", "line")


# --------------------------------------------------------------------------- colors and measuring


def hex_color(rgb) -> str:
    """"#RRGGBB" for an (r, g, b[, a]) pixel."""
    r, g, b = (int(v) & 255 for v in tuple(rgb)[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def parse_color(text, default=DEFAULT_COLOR) -> tuple[int, int, int]:
    value = str(text or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        value = default.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def measure_label(start, end, scale: float = 1.0) -> str:
    """"240 × 18 px" for a box, or "312 px" along a line, in screen points when `scale` is the display's
    backing scale (2 on a Retina display), so numbers match what designers see in their tools."""
    dx, dy = abs(end[0] - start[0]) / scale, abs(end[1] - start[1]) / scale
    if dx < 1 or dy < 1:
        return f"{round(max(dx, dy))} px"
    return f"{round(dx)} × {round(dy)} px"


def edge_span(image: Image.Image, x: int, y: int, axis: str = "x", tolerance: int = 24) -> tuple[int, int]:
    """Shottr's quick ruler: from (x, y), how far the same color runs left/right (axis "x") or up/down ("y")
    before an edge. Returns the first and last pixel of the run, so the span is `last - first + 1` pixels."""
    gray = np.asarray(image.convert("L"), dtype=np.int16)
    h, w = gray.shape
    x, y = min(max(int(x), 0), w - 1), min(max(int(y), 0), h - 1)
    line = gray[y, :] if axis == "x" else gray[:, x]
    at = x if axis == "x" else y
    edges = np.abs(line - line[at]) > tolerance
    before = np.flatnonzero(edges[:at])
    after = np.flatnonzero(edges[at:])
    first = int(before[-1]) + 1 if before.size else 0
    last = at + int(after[0]) - 1 if after.size else line.size - 1
    return first, last


# --------------------------------------------------------------------------- scrolling capture


def _gray(image: Image.Image) -> np.ndarray:
    """Grayscale pixels without the right edge, where a scroll bar moves (and on a Mac appears) while scrolling."""
    gray = np.asarray(image.convert("L"), dtype=np.uint8)
    edge = min(24, gray.shape[1] // 10)
    return gray[:, :gray.shape[1] - edge] if edge else gray


def _rows(image: Image.Image) -> np.ndarray:
    """One hash per row: grayscale, quantized to 5 bits so tiny anti-aliasing differences don't break a match."""
    gray = _gray(image) >> 3
    h, w = gray.shape
    weights = np.random.default_rng(7).integers(1, 2**31, size=w, dtype=np.int64)
    return (gray.astype(np.int64) * weights).sum(axis=1)


def _informative(image: Image.Image) -> np.ndarray:
    """Rows with something on them. Plain background rows match anywhere, so they can't place a frame."""
    gray = _gray(image).astype(np.int16)
    return (gray.max(axis=1) - gray.min(axis=1)) > 12


def _fixed_bands(a: np.ndarray, b: np.ndarray) -> tuple[int, int]:
    """Rows at the top and bottom that are identical in two frames (a sticky header, a footer, a toolbar)."""
    same = a == b
    if same.all():
        return len(a), 0
    top = int(np.argmin(same))
    bottom = int(np.argmin(same[::-1]))
    return top, bottom


def _offset(a: np.ndarray, b: np.ndarray, info_b: np.ndarray, min_overlap: int) -> int | None:
    """How many rows the content moved up from frame `a` to frame `b` (both cut to the moving band), or None."""
    n = len(a)
    best, best_score = None, 0.0
    for d in range(1, n - min_overlap + 1):
        overlap = n - d
        info = info_b[:overlap]
        count = int(info.sum())
        if count < max(3, min(overlap // 8, 24)):
            continue
        score = float((a[d:] == b[:overlap])[info].mean())
        # Prefer the smallest move that matches: with repeating content a larger one may score as well.
        if score > best_score + 1e-9:
            best, best_score = d, score
        if score >= 0.995:
            break
    return best if best is not None and best_score >= 0.9 else None


class StitchResult:
    def __init__(self, image: Image.Image, used: int, skipped: int):
        self.image, self.used, self.skipped = image, used, skipped


def stitch(frames: list[Image.Image], min_overlap: int = 12) -> StitchResult:
    """Join scrolling-capture frames, top to bottom. Frames that didn't move, moved back up, or moved too far to
    find any overlap (scrolled faster than the capture) are skipped and counted."""
    if not frames:
        raise ValueError("No frames to stitch.")
    if len(frames) > MAX_FRAMES:
        raise ValueError("Too many frames.")
    size = frames[0].size
    if any(f.size != size for f in frames):
        raise ValueError("Frames must all be the same size.")
    frames = [f.convert("RGB") for f in frames]
    hashes = [_rows(f) for f in frames]
    h = size[1]

    # The sticky bands are the rows that stayed put between every pair of frames that moved.
    bands = [band for band in (_fixed_bands(a, b) for a, b in zip(hashes, hashes[1:])) if band[0] < h]
    if not bands:
        return StitchResult(frames[0], 1, len(frames) - 1)
    top = min(min(t for t, _ in bands), h // 3)
    bottom = min(min(b for _, b in bands), h // 3)
    lo, hi = top, h - bottom

    pieces = [frames[0].crop((0, 0, size[0], hi))]
    total = hi
    previous = hashes[0][lo:hi]
    used, skipped = 1, 0
    last = frames[0]
    for frame, rows in zip(frames[1:], hashes[1:]):
        band = rows[lo:hi]
        if (band == previous).all():
            skipped += 1
            continue
        d = _offset(previous, band, _informative(frame.crop((0, lo, size[0], hi))), min(min_overlap, (hi - lo) // 2))
        if d is None:
            skipped += 1
            continue
        if total + d + bottom > MAX_SIDE or (total + d + bottom) * size[0] > MAX_PIXELS:
            break
        pieces.append(frame.crop((0, hi - d, size[0], hi)))
        total += d
        previous, last = band, frame
        used += 1
    if bottom:  # the footer as the page showed it at the end
        pieces.append(last.crop((0, hi, size[0], h)))
        total += bottom
    out = Image.new("RGB", (size[0], total))
    y = 0
    for piece in pieces:
        out.paste(piece, (0, y))
        y += piece.height
    return StitchResult(out, used, skipped)


def pack_frames(pngs: list[bytes]) -> bytes:
    """The /api/shots/stitch body: each PNG with a 4-byte big-endian length in front."""
    return b"".join(struct.pack(">I", len(p)) + p for p in pngs)


def unpack_frames(body: bytes) -> list[Image.Image]:
    frames: list[Image.Image] = []
    at = 0
    while at < len(body):
        if at + 4 > len(body) or len(frames) >= MAX_FRAMES:
            raise ValueError("Invalid frame list.")
        (n,) = struct.unpack(">I", body[at:at + 4])
        at += 4
        chunk = body[at:at + n]
        if len(chunk) != n or not chunk.startswith(PNG):
            raise ValueError("Invalid frame.")
        at += n
        frames.append(open_png(chunk))
    return frames


def open_png(data: bytes) -> Image.Image:
    if not data.startswith(PNG):
        raise ValueError("Expected a PNG image.")
    with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
        if im.width > MAX_SIDE or im.height > MAX_SIDE or im.width * im.height > MAX_PIXELS:
            raise ValueError("The image is too large.")
        im.load()
        return im.copy()


def png_bytes(image: Image.Image) -> bytes:
    out = io.BytesIO()
    clean = image.copy()
    clean.info.clear()
    clean.save(out, "PNG", compress_level=6)
    return out.getvalue()


# --------------------------------------------------------------------------- markup


def _font(size: int, bold: bool = False):
    names = (["seguisb.ttf", "segoeuib.ttf"] if bold else ["segoeui.ttf"]) + [
        "/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc", "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"]
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _clamp_box(box, size):
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    return max(0, x0), max(0, y0), min(size[0], x1), min(size[1], y1)


def _arrow(draw: ImageDraw.ImageDraw, start, end, color, width):
    (x0, y0), (x1, y1) = start, end
    angle = math.atan2(y1 - y0, x1 - x0)
    length = math.hypot(x1 - x0, y1 - y0)
    head = min(max(width * 4.0, 14.0), length * 0.6)
    spread = math.radians(28)
    base = (x1 - head * 0.8 * math.cos(angle), y1 - head * 0.8 * math.sin(angle))
    draw.line([start, base], fill=color, width=width)
    left = (x1 - head * math.cos(angle - spread), y1 - head * math.sin(angle - spread))
    right = (x1 - head * math.cos(angle + spread), y1 - head * math.sin(angle + spread))
    draw.polygon([end, left, right], fill=color)


def _label(draw, at, text, size, fg=(255, 255, 255), bg=(0, 0, 0, 190)):
    font = _font(size, bold=True)
    x, y = at
    box = draw.textbbox((x, y), text, font=font)
    pad = max(3, size // 4)
    draw.rounded_rectangle((box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad), radius=pad, fill=bg)
    draw.text((x, y), text, font=font, fill=fg)


def render(image: Image.Image, marks: list[dict], scale: float = 1.0) -> Image.Image:
    """The shot with its marks drawn on, at full resolution. `scale` is pixels per screen point: line widths and
    text sizes are given in points so marks look the same on a Retina and a standard display."""
    base = image.convert("RGB")
    out = base.copy()
    # Blur and highlight first so arrows, text and steps drawn later stay crisp on top of them.
    for mark in marks:
        kind = mark.get("type")
        if kind == "blur":
            x0, y0, x1, y1 = _clamp_box(mark["box"], out.size)
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            region = out.crop((x0, y0, x1, y1))
            block = max(6, int(10 * scale))
            small = region.resize((max(1, region.width // block), max(1, region.height // block)), Image.Resampling.BOX)
            region = small.resize(region.size, Image.Resampling.NEAREST).filter(ImageFilter.GaussianBlur(block / 3))
            out.paste(region, (x0, y0))
    layer = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for mark in marks:
        kind = mark.get("type")
        color = parse_color(mark.get("color"))
        width = max(1, int(round(float(mark.get("width", 4)) * scale)))
        if kind == "highlight":
            draw.rectangle(_clamp_box(mark["box"], out.size), fill=(*parse_color(mark.get("color"), "#FFD60A"), 110))
        elif kind == "rect":
            x0, y0, x1, y1 = _clamp_box(mark["box"], out.size)
            draw.rounded_rectangle((x0, y0, x1, y1), radius=int(4 * scale), outline=color, width=width)
        elif kind in ("arrow", "line"):
            start, end = tuple(mark["from"]), tuple(mark["to"])
            if kind == "arrow" and math.dist(start, end) > 2:
                _arrow(draw, start, end, color, width)
            else:
                draw.line([start, end], fill=color, width=width)
        elif kind == "text":
            size = max(8, int(round(float(mark.get("size", 20)) * scale)))
            font = _font(size, bold=True)
            x, y = mark["at"]
            text = str(mark.get("text", ""))[:2000]
            # A dark or light halo keeps the text readable on any background.
            halo = (0, 0, 0, 160) if sum(color) > 380 else (255, 255, 255, 200)
            draw.multiline_text((x, y), text, font=font, fill=color, stroke_width=max(1, size // 10), stroke_fill=halo)
        elif kind == "step":
            radius = int(round(float(mark.get("size", 14)) * scale))
            x, y = mark["at"]
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color,
                         outline=(255, 255, 255), width=max(1, int(2 * scale)))
            label = str(int(mark.get("n", 1)))
            font = _font(int(radius * (1.15 if len(label) == 1 else 0.95)), bold=True)
            draw.text((x, y), label, font=font, fill=(255, 255, 255), anchor="mm")
        elif kind == "measure":
            start, end = tuple(mark["from"]), tuple(mark["to"])
            if abs(end[0] - start[0]) > 1 and abs(end[1] - start[1]) > 1:
                draw.rectangle(_clamp_box((*start, *end), out.size), outline=color, width=max(1, int(scale)))
            else:
                draw.line([start, end], fill=color, width=max(1, int(scale)))
            _label(draw, (max(start[0], end[0]) + 6 * scale, max(start[1], end[1]) + 4 * scale),
                   measure_label(start, end, scale), int(12 * scale))
    out = Image.alpha_composite(out.convert("RGBA"), layer).convert("RGB")
    return out


def valid_marks(marks) -> list[dict]:
    """Marks from another process, checked: known types and numeric coordinates only."""
    if not isinstance(marks, list) or len(marks) > 500:
        raise ValueError("Invalid marks.")
    out = []
    for mark in marks:
        if not isinstance(mark, dict) or mark.get("type") not in MARK_TYPES:
            raise ValueError("Invalid mark.")
        for key in ("box", "from", "to", "at"):
            if key in mark:
                value = mark[key]
                if (not isinstance(value, (list, tuple)) or len(value) != (4 if key == "box" else 2)
                        or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in value)):
                    raise ValueError("Invalid mark position.")
        out.append(mark)
    return out


# --------------------------------------------------------------------------- saving


def default_folder() -> Path:
    return Path.home() / "Pictures" / "Capy Screenshots"


def folder(cfg: dict) -> Path:
    custom = str(cfg.get("screenshot_folder") or "").strip()
    return Path(os.path.expanduser(custom)) if custom else default_folder()


def file_name(when: float | None = None, source: str = "region") -> str:
    stamp = time.strftime("%Y-%m-%d at %H.%M.%S", time.localtime(when or time.time()))
    return f"Capy {'Scroll ' if source == 'scroll' else ''}{stamp}.png"


def save(png: bytes, cfg: dict, source: str = "region", when: float | None = None) -> Path | None:
    """Write the shot to the Screenshots folder (unless saving is off) and return its path."""
    if not cfg.get("screenshot_save", True):
        return None
    target = folder(cfg)
    target.mkdir(parents=True, exist_ok=True)
    path = target / file_name(when, source)
    stem, n = path.stem, 2
    while path.exists():
        path = target / f"{stem} ({n}).png"
        n += 1
    tmp = path.with_suffix(".png.part")
    tmp.write_bytes(png)
    os.replace(tmp, path)
    return path


def history_label(image: Image.Image) -> str:
    """The clipboard-history label every image clip uses (clipboard._image_label)."""
    return f"Image · {image.width} × {image.height}"
