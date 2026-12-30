"""Swap personal details for labels such as [NAME_1] before text goes to a cloud model or another AI app.

A label keeps the text useful ("Write to [NAME_1] about the lease") and the same detail always gets the same label, so
Capy can put the real words back in the reply on this computer. Finding most details is shieldredaction's job. This
module adds two kinds only you can know: people Capy has met in your meetings, and your own "Always hide" list.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

LABEL = re.compile(r"\[(?:NAME|EMAIL|PHONE|ADDRESS|CARD|ACCOUNT|ID|KEY|PASSWORD|LINK|FOLDER|IP|APP|PRIVATE)_(\d{1,5})\]")
_SECRETS = {"card number": "CARD", "IBAN": "ACCOUNT", "ID number": "ID", "key": "KEY", "password": "PASSWORD",
            "app name": "APP"}
MAX_TERMS = 100
MAX_TERM = 100
_START, _END = r"(?<![^\W_])", r"(?![^\W_])"  # word edges that also treat "_" as a separator, as in file names


def _words(value):
    return re.findall(r"[^\W_]+", value)


def _key(value):
    return " ".join(_words(value)).casefold() or value.casefold()


def _loose(value):
    """The words of value with any short separator between them: "Dana Lee" also matches dana_lee and Dana-Lee."""
    words = _words(value)
    return _START + r"[\W_]{1,3}".join(map(re.escape, words)) + _END if words else re.escape(value)


def _kind(value):
    """A readable label for a detail found without one. It only changes the label's wording, never what is hidden."""
    if "PRIVATE KEY" in value or re.match(r"(?i)(?:bearer|basic)\s", value):
        return "KEY"
    if re.match(r"(?i)[a-z][a-z+.-]*://|\\\\|[?#]", value):
        return "LINK"
    if re.match(r"(?i)[a-z]:[\\/]|/(?:users|home)/", value):
        return "FOLDER"
    if "@" in value or re.search(r"(?i)\sat\s.*\bdot\b|\sat\s\S+\.\w", value):
        return "EMAIL"
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", value):
        return "IP"
    if re.fullmatch(r"\+?[\d\s().-]{7,}", value):
        return "PHONE"
    if re.match(r"\d+[A-Za-z]?(?:-\d+)?\s+\D", value):
        return "ADDRESS"
    words = value.split()
    if 1 < len(words) <= 5 and not re.search(r"\d", value) and words[0][0].isupper() and words[-1][0].isupper():
        return "NAME"
    return "PRIVATE"


class Labeler:
    """Replaces spans with labels. One instance covers one request, so a detail keeps its label throughout."""

    def __init__(self, text="", names=()):
        self.replaced = {}  # label -> the words it stands for; stays on this computer
        self._labels = {}   # (kind, key) -> label
        self._next = 1 + max((int(m[1]) for m in LABEL.finditer(text)), default=0)
        self._counts = {}
        self._people, self._names = {}, None
        self._learn(names)

    def _learn(self, names):
        """Full names match in any case. A first or last name alone has to be written exactly as it is in the name."""
        full, parts = [], []
        for name in names:
            words = _words(name)
            if not words or len("".join(words)) < 3:
                continue
            person = _key(name)
            if len(words) > 1:
                self._people[person] = person
                full.append(_loose(name))
            for word in words:
                if len(word) >= 3:
                    self._people.setdefault(word.casefold(), person)
                    parts.append(_START + re.escape(word) + _END)
        full.sort(key=len, reverse=True)
        patterns = ([f"(?i:{'|'.join(full)})"] if full else []) + sorted(set(parts), key=len, reverse=True)
        if patterns:
            self._names = re.compile("|".join(patterns))

    def name_spans(self, text):
        return [(*m.span(), "NAME") for m in self._names.finditer(text)] if self._names else []

    def _label(self, kind, value):
        key = _key(value)
        if kind == "NAME":
            key = self._people.get(key, key)
        label = self._labels.get((kind, key))
        if label is None:
            number = self._counts.get(kind, self._next)
            self._counts[kind] = number + 1
            label = self._labels[kind, key] = f"[{kind}_{number}]"
            self.replaced[label] = value
        return label

    def mask(self, text, spans):
        """(text with labels, how many details were hidden). Labels already in the text are left alone."""
        merged = []
        for start, end, kind in sorted(((s[0], s[1], s[2] if len(s) > 2 else None) for s in spans),
                                       key=lambda s: (s[0], -s[1])):
            if end <= start:
                continue
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(end, merged[-1][1])
            else:
                merged.append([start, end, kind])
        parts, pos, count = [], 0, 0
        for start, end, kind in merged:
            edges = [start, *(edge for m in LABEL.finditer(text) if m.start() < end and m.end() > start
                              for edge in m.span()), end]
            for a, b in zip(edges[::2], edges[1::2]):
                value = text[a:b].strip() if a < b else ""
                if not any(ch.isalnum() for ch in value):
                    continue
                a = text.index(value, a)
                parts += [text[pos:a], self._label(_SECRETS.get(kind, kind) or _kind(value), value)]
                pos = a + len(value)
                count += 1
        return "".join(parts) + text[pos:], count


# --------------------------------------------------------------------------- the "Always hide" list
# Your own words: your name, an employer, a project, a street. Encrypted like the rest of your data.
_lock = threading.Lock()
_store = None  # (path, encrypt, decrypt)


def configure(data, encrypt=lambda b: b, decrypt=lambda b: b):
    global _store
    _store = Path(data) / "shield-always-hide.bin", encrypt, decrypt


def always_hide():
    """The saved list. A list that exists but can't be read raises, so nothing is sent without it."""
    if _store is None:
        return []
    path, _, decrypt = _store
    with _lock:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError:
            raise ValueError("Your Always hide list couldn't be read, so nothing was prepared.") from None
    try:
        terms = json.loads(decrypt(raw))
        if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
            raise ValueError
        return terms
    except Exception:
        raise ValueError("Your Always hide list couldn't be read, so nothing was prepared.") from None


def save_always_hide(terms):
    if _store is None:
        raise ValueError("The Always hide list is unavailable.")
    if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
        raise ValueError("Enter one word or phrase per line.")
    unique = {}
    for term in (" ".join(t.split()) for t in terms):
        if term:
            unique.setdefault(_key(term), term)
    cleaned = list(unique.values())
    if len(cleaned) > MAX_TERMS or any(not 2 <= len(t) <= MAX_TERM for t in cleaned):
        raise ValueError("Use up to 100 lines of 2 to 100 characters each.")
    path, encrypt, _ = _store
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(encrypt(json.dumps(cleaned).encode()))
        os.replace(tmp, path)
    return cleaned


def always_hide_spans(text):
    terms = always_hide()
    if not terms:
        return []
    pattern = re.compile("|".join(map(_loose, sorted(terms, key=len, reverse=True))), re.I)
    return [(*m.span(), "PRIVATE") for m in pattern.finditer(text)]
