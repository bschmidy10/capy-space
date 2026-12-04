"""In-memory still-image inspection for the local Shield editor."""
from __future__ import annotations

import base64
import math
import re
from bisect import bisect_left, bisect_right
from io import BytesIO

from PIL import Image, ImageDraw, ImageOps

if __package__:
    from . import redact, shieldocr
else:
    import redact
    import shieldocr


MAX_BYTES = 8 * 1024 * 1024
MAX_EDGE = 4096
MAX_PIXELS = 4 * 1024 * 1024
_FORMATS = ("PNG", "JPEG", "WEBP")
_INVALID = "Choose a readable still PNG, JPEG, or WebP image."
_SIZE = "Choose an image up to 8 MiB, 4096 pixels per side and 4194304 pixels total."
_OCR = "Automatic masking could not finish. Please try again."
_EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]{1,64}\s*@\s*[\w-]+(?:\s*\.\s*[\w-]+)+")
_PHONE = re.compile(
    r"(?<!\w)(?:\+?1[ .-]?)?(?:\(\s*\d{3}\s*\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\w)"
    r"|(?<!\w)\+\d{1,3}(?:[ .()-]*\d){6,14}(?!\w)"
)


class ShieldImageError(ValueError):
    """Safe, fixed message suitable for display by the local HTTP handler."""


def _check_size(width, height):
    if min(width, height) < 1 or max(width, height) > MAX_EDGE or width * height > MAX_PIXELS:
        raise ShieldImageError(_SIZE)


def _check_webp_header(raw):
    # libwebp allocates its canvas during Image.open, before Pillow returns its size.
    tag = raw[12:16]
    if len(raw) >= 30 and tag == b"VP8X":
        if raw[20] & 2:  # animation
            raise ShieldImageError(_INVALID)
        width = int.from_bytes(raw[24:27], "little") + 1
        height = int.from_bytes(raw[27:30], "little") + 1
    elif len(raw) >= 25 and tag == b"VP8L" and raw[20] == 0x2F:
        bits = int.from_bytes(raw[21:25], "little")
        width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    elif len(raw) >= 30 and tag == b"VP8 " and raw[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(raw[26:28], "little") & 0x3FFF
        height = int.from_bytes(raw[28:30], "little") & 0x3FFF
    else:
        raise ShieldImageError(_INVALID)
    _check_size(width, height)


def _rgba(image, png_depth):
    # Pillow expands packed grayscale and reduces 16-bit RGB to 8-bit channels
    # on load, but keeps the PNG transparency key in its original bit depth.
    key = image.info.get("transparency")
    if image.mode == "I;16":
        shades = bytearray(value >> 8 for value in range(65536))
        if key is not None:
            shades[key] = 255  # flatten this exact 16-bit sample onto white
        gray = image.convert("I").point(shades, "L")
        gray.info.clear()
        return gray.convert("RGBA")
    if key is not None:
        if image.mode == "L" and png_depth in (2, 4):
            image.info["transparency"] = key * 255 // ((1 << png_depth) - 1)
        elif image.mode == "RGB" and png_depth == 16:
            # Mask the entire quantized color when multiple original samples coincide.
            image.info["transparency"] = tuple(channel >> 8 for channel in key)
    return image.convert("RGBA")


def _opaque_pixels(raw, *, max_bytes=MAX_BYTES):
    if not isinstance(raw, bytes) or not raw:
        raise ShieldImageError(_INVALID)
    if len(raw) > max_bytes:
        raise ShieldImageError(_SIZE)
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        _check_webp_header(raw)
    try:
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            _check_size(int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big"))
            with Image.open(BytesIO(raw), formats=("PNG",)) as probe:
                probe.verify()
        with Image.open(BytesIO(raw), formats=_FORMATS) as source:
            _check_size(*source.size)
            if source.format not in _FORMATS or getattr(source, "n_frames", 1) != 1:
                raise ShieldImageError(_INVALID)
            png_depth = raw[24] if source.format == "PNG" else None
            with ImageOps.exif_transpose(source) as oriented, _rgba(oriented, png_depth) as rgba:
                pixels = Image.new("RGB", rgba.size, "white")
                pixels.paste(rgba, mask=rgba.getchannel("A"))
                return pixels
    except ShieldImageError:
        raise
    except Exception:
        raise ShieldImageError(_INVALID) from None


def _word_box(word, width, height):
    x, y, w, h = (word[key] for key in ("x", "y", "w", "h"))
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (x, y, w, h)):
        raise ValueError
    if w <= 0 or h <= 0 or x >= width or y >= height or x + w <= 0 or y + h <= 0:
        raise ValueError
    pad = max(2, math.ceil(min(h, height) * 0.15))
    return (max(0, math.floor(x) - pad), max(0, math.floor(y) - pad),
            min(width, math.ceil(x + w) + pad), min(height, math.ceil(y + h) + pad))


def _rectangles(lines, width, height, *, extra_spans=None):
    if not isinstance(lines, (list, tuple)) or len(lines) > 8192:
        raise ValueError
    rects = []
    key_block = False
    total_words = 0
    for line in lines:
        words = line["words"]
        if not isinstance(words, (list, tuple)) or (not words and line.get("text")):
            raise ValueError
        total_words += len(words)
        if total_words > 32768:
            raise ValueError
        texts, starts, ends, boxes = [], [], [], []
        pos = 0
        for word in words:
            token = word["text"]
            if not isinstance(token, str) or not token.strip() or pos + len(token) > 16384:
                raise ValueError
            texts.append(token)
            starts.append(pos)
            pos += len(token)
            ends.append(pos)
            pos += 1  # the space inserted by join
            boxes.append(_word_box(word, width, height))
        joined = " ".join(texts)
        def add(box):
            x, y, right, bottom = box
            rects.append(dict(x=x, y=y, w=right-x, h=bottom-y))
            if len(rects) > 16384:
                raise ValueError
        for word, box in zip(words, boxes):
            if word.get("shield_field"):
                for strip in word.get("shield_boxes", [box]):
                    add(strip)
        if redact.PRIVATE_KEY.search(joined):
            key_block = True
        if key_block:
            spans = [(0, len(joined))]
            if "END" in joined.upper() and "PRIVATE KEY" in joined.upper():
                key_block = False
        else:
            spans = [(s, e) for s, e, _ in redact.find(joined)]
            if extra_spans is not None:
                spans.extend(extra_spans(joined))
            for pattern in (_EMAIL, _PHONE):
                spans.extend(m.span() for m in pattern.finditer(joined))
        for start, end in sorted(set(spans)):
            first, last = bisect_right(ends,start), bisect_left(starts,end)
            hit = boxes[first:last]
            if hit and any("shield_boxes" in word for word in words[first:last]):
                for word, box in zip(words[first:last],hit):
                    for strip in word.get("shield_boxes", [box]):
                        add(strip)
            elif hit:
                left, top, right, bottom = zip(*hit)
                add((min(left), min(top), max(right), max(bottom)))
    return rects


def inspect_pixels(raw: bytes, ocr_lines_callable) -> dict:
    """Return an opaque, already auto-masked PNG and its half-open pixel rectangles."""
    with _opaque_pixels(raw) as pixels:
        try:
            rects = _rectangles(shieldocr.read(pixels, ocr_lines_callable), *pixels.size)
            draw = ImageDraw.Draw(pixels)
            for box in rects:
                x, y, w, h = (box[k] for k in ("x", "y", "w", "h"))
                draw.rectangle((x, y, x + w - 1, y + h - 1), fill="black")
            with BytesIO() as stream:
                pixels.save(stream, "PNG")
                encoded = base64.b64encode(stream.getbuffer()).decode("ascii")
        except Exception:
            raise ShieldImageError(_OCR) from None
        return {"width": pixels.width, "height": pixels.height, "rects": rects, "png_b64": encoded}
