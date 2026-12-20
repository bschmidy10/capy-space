"""Blank out secrets in a screenshot before it is saved: card numbers, IBANs, US SSNs, API keys/tokens, private
keys and the value after "password:". Works on the OCR words, so the black boxes land exactly on the characters;
the stored text gets "[redacted …]" instead. Everything happens in memory before encryption and saving.
"""
from __future__ import annotations

import re

from PIL import Image, ImageDraw

from branding import DISPLAY_NAMES


def _luhn(d: str) -> bool:
    s, alt = 0, False
    for ch in reversed(d):
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        s += n
        alt = not alt
    return s % 10 == 0


def _iban_ok(s: str) -> bool:
    s = s.replace(" ", "").upper()
    if not 15 <= len(s) <= 34:
        return False
    r = s[4:] + s[:4]
    num = "".join(str(int(c, 36)) for c in r)
    return int(num) % 97 == 1


CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
TOKENS = re.compile(r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"
                    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z_\-]{35}|glpat-[A-Za-z0-9_\-]{20}"
                    r"|eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})")
APP_LABEL = re.compile(r"\b(?:" + "|".join(map(re.escape, DISPLAY_NAMES)) + r")\b", re.I)
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
PASSWORD = re.compile(r"(?i)\b(?:password|passwd|pwd|passcode|pass\s?phrase|secret|api[\s_-]?key|access[\s_-]?token)\s*[:=]\s*(\S+)")


def find(text: str) -> list[tuple[int, int, str]]:
    """(start, end, kind) spans to hide in one OCR line."""
    out = []
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits) and len(set(digits)) > 1:  # skip 0000… style fillers
            out.append((m.start(), m.end(), "card number"))
    for m in IBAN.finditer(text):
        if _iban_ok(m.group()):
            out.append((m.start(), m.end(), "IBAN"))
    for m in SSN.finditer(text):
        out.append((m.start(), m.end(), "ID number"))
    for m in TOKENS.finditer(text):
        out.append((m.start(), m.end(), "key"))
    for m in PASSWORD.finditer(text):
        if len(m.group(1)) >= 4 and not re.fullmatch(r"[•●*·.]+", m.group(1)):
            out.append((m.start(1), m.end(1), "password"))
    for match in APP_LABEL.finditer(text):
        # For "password: Capy Space", mask the entire name as well as the credential.
        start, end = match.span()
        kind = "app name"
        for span in out.copy():
            if span[0] < end and start < span[1]:
                start = min(start, span[0])
                end = max(end, span[1])
                kind = span[2]
                out.remove(span)
        out.append((start, end, kind))
    return out


def redact(img: Image.Image, lines: list[dict]) -> tuple[Image.Image, str, int]:
    """Returns (image with secrets covered, text with secrets replaced, number of secrets)."""
    draw = None
    texts, count = [], 0
    key_block = False
    for line in lines:
        words = line["words"]
        joined, offs = "", []
        for w in words:
            if joined:
                joined += " "
            offs.append((len(joined), len(joined) + len(w["text"])))
            joined += w["text"]
        spans = find(joined)
        up = joined.upper()
        if PRIVATE_KEY.search(joined):
            key_block = True
        if key_block:  # every line from BEGIN … PRIVATE KEY to END … PRIVATE KEY
            spans = [(0, len(joined), "private key")]
            if "END" in up and "PRIVATE KEY" in up:
                key_block = False
        if not spans:
            texts.append(line["text"])
            continue
        count += len(spans)
        if draw is None:
            img = img.copy()
            draw = ImageDraw.Draw(img)
        for (a, b), w in zip(offs, words):
            if any(a < e and b > s for s, e, _ in spans):
                pad = max(2, int(w["h"] * 0.15))
                draw.rectangle([w["x"] - pad, w["y"] - pad, w["x"] + w["w"] + pad, w["y"] + w["h"] + pad], fill=(32, 34, 40))
        t = joined
        for s, e, kind in sorted(spans, reverse=True):
            t = t[:s] + f"[redacted {kind}]" + t[e:]
        texts.append(t)
    return img, "\n".join(texts), count


# Clipboard copies often lack the "password:" prefix that appears in a screenshot.
# Keep this stricter policy local to the clipboard to avoid masking invoice IDs in documents.
def unsafe_copy(text: str) -> bool:
    if PRIVATE_KEY.search(text):
        return True
    for line in text.splitlines():
        if find(line):
            return True
        s = line.strip()
        if re.fullmatch(r"(?:\d[ -]?){4,8}", s):
            return True
        if re.search(r"(?i)\b(?:otp|verification code|security code|one.time (?:code|password)|backup code|recovery code)\b\W{0,12}[a-z\d-]{4,}", s):
            return True
        if re.fullmatch(r"(?:[A-Za-z0-9]{4,8}[- ]){2,11}[A-Za-z0-9]{4,8}", s) and sum(c.isdigit() for c in s) >= 3:
            return True
        if not 8 <= len(s) <= 160 or any(ch.isspace() for ch in s) or "://" in s:
            continue
        kinds = sum(bool(re.search(pattern, s)) for pattern in (r"[A-Z]", r"[a-z]", r"\d", r"[^\w]|_"))
        if kinds == 4 or (kinds == 3 and len(s) >= 12 and len(set(s)) >= 8 and "." not in s):
            return True
    return False
