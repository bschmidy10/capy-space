"""Bounded, local OCR views. All returned word boxes use the input raster's axes."""
import math
import re

import numpy as np
from PIL import Image, ImageFilter, ImageOps


def _deskew(gray):
    # Text baselines concentrate local contrast in a few rows when horizontal.
    # Use an edge image so a photograph or a solid page margin has less influence.
    probe = gray.copy()
    probe.thumbnail((620, 620))
    a = np.asarray(probe, dtype=np.int16)
    blurred = np.asarray(probe.filter(ImageFilter.GaussianBlur(2)), dtype=np.int16)
    edges = Image.fromarray((np.abs(a - blurred) >= 12).astype(np.uint8))
    def score(angle):
        rotated = np.asarray(edges.rotate(angle, expand=True))
        rows = rotated.sum(axis=1, dtype=float)
        cols = rotated.sum(axis=0, dtype=float)
        return max(np.dot(rows, rows), np.dot(cols, cols))
    baseline = score(0)
    coarse = max(range(-15, 16, 3), key=score)
    angle = max(range(coarse-1, coarse+2), key=score)
    return angle if abs(angle) >= 2 and score(angle) > baseline * 1.08 else 0


def text_score(lines):
    if not isinstance(lines, (list, tuple)) or len(lines) > 8192:
        raise ValueError("Invalid OCR result")
    score = words = characters = 0
    for line in lines:
        row = line["words"]
        if not isinstance(row, (list, tuple)) or (not row and line.get("text")):
            raise ValueError("Invalid OCR row")
        words += len(row)
        if words > 32768:
            raise ValueError("Too many OCR words")
        for word in row:
            token = word["text"]
            if not isinstance(token, str) or not 0 < len(token) <= 16384:
                raise ValueError("Invalid OCR word")
            characters += len(token)
            if characters > 128000:
                raise ValueError("OCR text exceeds the document review limit")
            # Reward contiguous runs of letters/digits over isolated punctuation.
            score += sum(min(len(run), 24) for run in re.findall(r"[^\W_]{2,}", token))
    return score


_LABEL = re.compile(r"^(?:full name|employee id|badge id|pass id|api key|name|holder|owner|visitor|"
                    r"ticket|pass|api_key|password|email|e-mail)\b", re.I)


_EMPTY_API_FIELD = re.compile(r"api[ _-]?key\s*[:=]", re.I)
_VERSION_FIELD = re.compile(r"version(?:\s+[:=]\s*|[:=]\s+|\s+)v?\d{1,4}(?:\.\d{1,4}){1,3}", re.I)


def _mark_fields(lines):
    # WinRT can split label and value into separate OCR lines/columns. Reconstruct
    # nearby baselines in the upright working view, before mapping back to source.
    words = [w for line in lines for w in line["words"]]
    rows = []
    for w in sorted(words, key=lambda t: t["y"] + t["h"]/2):
        middle = w["y"] + w["h"]/2
        if not rows or abs(middle - rows[-1][0]) > max(2, .55 * w["h"]):
            rows.append((middle, []))
        rows[-1][1].append(w)
    ordered = []
    for _, row in rows:
        row.sort(key=lambda w: w["x"])
        text = " ".join(w["text"] for w in row)
        ordered.append({"text":text, "words":row})
        label = _LABEL.match(text)
        if not label:
            continue
        count = len(label[0].split())
        if count >= len(row):
            continue
        last = row[count-1]
        tail = last["text"].rstrip(":=").casefold()
        if tail != label[0].split()[-1].casefold():
            continue
        if row[count]["text"] in (":", "="):
            last = row[count]
            count += 1
            if count == len(row):
                continue
        gap = row[count]["x"] - last["x"] - last["w"]
        if not last["text"].endswith((":", "=")) and gap < .45 * last["h"]:
            continue
        for word in row[count:]:
            gap = word["x"] - last["x"] - last["w"]
            if gap > max(14 * last["h"] if last is row[count-1] else 3 * last["h"], 12):
                break
            word["shield_field"] = True
            last = word
    # Resolve a dangling key label in upright coordinates, before mapping the boxes
    # back to the screenshot. A release field occupies the label column and has
    # an entire, recognizable version row. Ambiguous or indented rows are values.
    for field, following in zip(ordered, ordered[1:]):
        if not _EMPTY_API_FIELD.fullmatch(field["text"]):
            continue
        label, tokens = field["words"][0], following["words"]
        first = tokens[0]
        aligned = abs(first["x"] - label["x"]) <= .5 * min(first["h"], label["h"])
        # OCR sometimes inserts a token boundary inside a single credential.
        # Require an actual printed gap before the version number as well.
        spaced = len(tokens) >= 2 and tokens[-1]["x"] - (tokens[-2]["x"] + tokens[-2]["w"]) >= .45 * first["h"]
        if aligned and spaced and _VERSION_FIELD.fullmatch(following["text"]):
            first["shield_version_heading"] = True
        else:
            for token in tokens:
                token["shield_field"] = True
    return ordered


def _map_lines(lines, source_size, scaled_size, view_size, angle):
    """Invert Pillow's expand=True rotation about the center of the pixel edges."""
    sw, sh = source_size
    rw, rh = scaled_size
    vw, vh = view_size
    cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    mapped = []
    for line in lines:
        row = []
        for w in line["words"]:
            x, y, width, height = (w[k] for k in ("x","y","w","h"))
            if not all(type(v) in (int,float) and math.isfinite(v) for v in (x,y,width,height)):
                raise ValueError("Invalid OCR coordinates")
            if width <= 0 or height <= 0 or x >= vw or y >= vh or x+width <= 0 or y+height <= 0:
                raise ValueError("Invalid OCR coordinates")
            def bounds(x1,y1,x2,y2):
                corners = [(u-vw/2,v-vh/2) for u in (x1,x2) for v in (y1,y2)]
                xs = [(cos*u-sin*v+rw/2)*sw/rw for u,v in corners]
                ys = [(sin*u+cos*v+rh/2)*sh/rh for u,v in corners]
                return max(0,min(xs)), max(0,min(ys)), min(sw,max(xs)), min(sh,max(ys))
            left, top, right, bottom = bounds(x,y,x+width,y+height)
            if left >= right or top >= bottom:
                continue  # Entirely in the triangular padding of the rotated view.
            # Split a long tilted word so its enclosing rectangle doesn't cover
            # public text on the next row. Pad in upright OCR coordinates.
            count = min(24,max(1, math.ceil(width / (2*height)))) if angle % 90 else 1
            pad = max(2*rw/sw, height*.16)
            strips = []
            for i in range(count):
                l,t,r,b = bounds(x+width*i/count-pad, y-pad, x+width*(i+1)/count+pad, y+height+pad)
                if r>l and b>t:
                    strips.append((math.floor(l),math.floor(t),math.ceil(r),math.ceil(b)))
            row.append(dict(w,x=left,y=top,w=right-left,h=bottom-top,shield_boxes=strips))
        if row:
            mapped.append({"text":" ".join(w["text"] for w in row),"words":row})
    return mapped


def read(image, recognize):
    """Keep the native read; compare four bounded, contrast-normalized OCR views."""
    original = recognize(image)
    best_score = text_score(original)
    if max(image.size) < 128 or all(lo == hi for lo,hi in image.getextrema()):
        return original
    gray = ImageOps.autocontrast(image.convert("L"))
    angle = _deskew(gray)
    scale = min(2.5, 1660 / max(image.size))
    size = tuple(max(1,round(edge*scale)) for edge in image.size)
    gray = gray.resize(size, Image.Resampling.LANCZOS)
    best, view_size, best_angle, scaled = original, image.size, 0, image.size
    for turn in (0, 90, -90, 180):
        rotation = angle + turn
        view = gray.rotate(rotation, Image.Resampling.BICUBIC, expand=True, fillcolor=gray.getpixel((0,0)))
        lines = recognize(view.convert("RGB"))
        rank = text_score(lines)
        # Native WinRT sometimes reports deskewed boxes against tilted pixels.
        # Prefer the explicitly rectified view when its text coverage is comparable.
        if rank and (rank > best_score or (turn == 0 and angle and rank >= .85 * best_score)):
            best, best_score, view_size, best_angle, scaled = lines, rank, view.size, rotation, size
    # Preserve callers' OCR records (including cached/test callbacks).
    best = [dict(line, words=[dict(w) for w in line["words"]]) for line in best]
    best = _mark_fields(best)
    if best_angle == 0 and scaled == image.size:
        return best
    return _map_lines(best, image.size, scaled, view_size, best_angle)
