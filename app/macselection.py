"""Private, expiring drafts for selections explicitly handed over by macOS Services."""
import io
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time

import capyfind
import shieldpolicy

MAX_FILE = 8 * 1024 * 1024
MAX_TEXT = 16_000
LIFETIME = 300


def _identity(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
        raise ValueError("Choose a regular local file up to 8 MB.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class Selections:
    def __init__(self, data):
        self.data = Path(data)
        self._lock = threading.Lock()
        self._drafts = {}

    def _file_info(self, path):
        shieldpolicy.require_local_storage_path(path)
        if path.is_relative_to(self.data):
            raise ValueError("Choose a file outside Capy’s data folder.")
        with capyfind._safe_directory(path.parent, self.data), capyfind._pin(path):
            info = path.lstat()
            if not capyfind._allowed(path, getattr(info, "st_file_attributes", 0), False, self.data):
                raise ValueError("Choose a supported local file.")
            return _identity(info)

    def add(self, body, grant):
        import fileindex
        if not grant or not isinstance(body, dict):
            raise ValueError("Unlock Capy before using Services.")
        text, files = "", ()
        if set(body) == {"text"} and isinstance(body["text"], str):
            text = body["text"].strip()
            if not 0 < len(text) <= MAX_TEXT or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", text):
                raise ValueError("Choose up to 16,000 characters of text.")
        elif set(body) == {"paths"} and isinstance(body["paths"], list) and 1 <= len(body["paths"]) <= 4:
            paths = [capyfind._local_path(value) for value in body["paths"]]
            if len(set(paths)) != len(paths) or any(path.suffix.lower() not in (
                    fileindex.TEXT_EXT | fileindex.DOC_EXT | fileindex.IMG_EXT) for path in paths):
                raise ValueError("Choose up to four distinct text, PDF, Office or image files.")
            files = tuple((path, self._file_info(path)) for path in paths)
        else:
            raise ValueError("Choose text or up to four files.")
        token = secrets.token_hex(16)
        with self._lock:
            now = time.monotonic()
            self._drafts = {key: item for key, item in self._drafts.items() if item[1] > now}
            if len(self._drafts) == 8:
                self._drafts.pop(next(iter(self._drafts)))
            self._drafts[token] = grant, now + LIFETIME, text, files
        return {"id": token, "label": ", ".join(path.name for path, _ in files)[:140],
                "preview": text[:599] + "…" if len(text) > 600 else text}

    def discard(self, token=None):
        with self._lock:
            if token is None:
                self._drafts.clear()
            else:
                self._drafts.pop(token, None)

    def open(self, token, grant_id):
        grant = grant_id()
        with self._lock:
            item = self._drafts.get(token)
            if item and item[1] <= time.monotonic():
                self._drafts.pop(token)
                item = None
            if not item or item[0] != grant:
                return None
            return item[2:]

    def read(self, path, expected):
        if self._file_info(path) != expected:
            raise ValueError("The selected file changed.")
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            if _identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("The selected file changed.")
            raw = stream.read(MAX_FILE + 1)
            if len(raw) != expected[2] or _identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("The selected file changed.")
        return raw


def document_text(raw, extension, limit):
    import fileindex
    if extension in fileindex.TEXT_EXT:
        return fileindex._decode(raw)[:limit]
    if extension == ".pdf":
        from pypdf import PdfReader
        pieces, remaining = [], limit
        for page in PdfReader(io.BytesIO(raw)).pages[:50]:
            text = (page.extract_text() or "")[:remaining]
            pieces.append(text)
            remaining -= len(text)
            if remaining <= 0:
                break
        return "\n".join(pieces)[:limit]
    return fileindex._office_text(io.BytesIO(raw), extension)[:limit]
