"""Past chats: conversation text, protected by Capy's data key.

Ask Capy keeps each regular chat here as it goes (Temporary chat never is), so the chat sidebar can list, search, pin,
rename and reopen them. Only the text of each turn is kept: no images, window captures or sources. When the list is
full, the oldest chat that isn't pinned makes room for a new one.
"""

import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time


MAX_REQUEST = 256 * 1024
MAX_ARCHIVES = 200
MAX_MESSAGES = 200
MAX_MESSAGE_CHARS = 32_000
TITLE_CHARS = 100
MAX_STORED = 2 * MAX_REQUEST + 4096  # encryption makes the text on disk up to about 4/3 its size
_ID = re.compile(r"[0-9a-f]{32}")
_lock = threading.Lock()


def _path(data, chat_id):
    if not isinstance(chat_id, str) or not _ID.fullmatch(chat_id):
        raise ValueError("Invalid saved chat.")
    return data / "saved-chats" / (chat_id + ".chat")


def _read(path, decrypt):
    with path.open("rb") as source:
        blob = source.read(MAX_STORED)
        if source.read(1):
            raise ValueError("Saved chat is too large.")
    return json.loads(decrypt(blob))


def list_chats(data, decrypt, check, query=""):
    folder = data / "saved-chats"
    rows = []
    terms = query[:200].casefold().split()
    for path in folder.glob("*.chat"):
        check()
        if not _ID.fullmatch(path.stem):
            continue
        try:
            entry = _read(path, decrypt)
        except FileNotFoundError:
            continue
        if terms:
            text = "\n".join([entry["title"], *(m["content"] for m in entry["messages"])]).casefold()
            if not all(term in text for term in terms):
                continue
        rows.append(_row(path.stem, entry))
    check()
    rows.sort(key=lambda entry: entry["saved_at"], reverse=True)
    return sorted(rows, key=lambda entry: not entry["pinned"])


def _row(chat_id, entry):
    return {"id": chat_id, "title": entry["title"], "saved_at": entry["saved_at"], "pinned": bool(entry.get("pinned"))}


def get_chat(data, chat_id, decrypt, check):
    check()
    entry = _read(_path(data, chat_id), decrypt)
    check()
    return entry


def save_chat(data, title, messages, encrypt, check):
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
        raise ValueError("Enter a title between 1 and 100 characters.")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 200:
        raise ValueError("Choose a conversation with up to 200 messages.")
    clean = []
    for message in messages:
        if (not isinstance(message, dict) or message.get("role") not in ("user", "assistant")
                or not isinstance(message.get("content"), str)):
            raise ValueError("Only conversation text can be saved.")
        clean.append({"role": message["role"], "content": message["content"]})
    now = time.time()
    entry = {"title": title.strip(), "saved_at": now, "messages": clean}
    payload = json.dumps(entry, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_REQUEST:
        raise ValueError("This conversation is too large to save.")
    chat_id = secrets.token_hex(16)
    path = _path(data, chat_id)
    with _lock:
        check()
        path.parent.mkdir(mode=0o700, exist_ok=True)
        if sum(1 for p in path.parent.glob("*.chat") if _ID.fullmatch(p.stem)) >= MAX_ARCHIVES:
            raise ValueError("Delete a saved chat before saving another.")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-", delete=False) as file:
            staging = Path(file.name)
            try:
                file.write(encrypt(payload))
                file.flush()
                os.fsync(file.fileno())
                file.close()
                check()
                os.link(staging, path)
            finally:
                staging.unlink(missing_ok=True)
    return _row(chat_id, entry)


def delete_chat(data, chat_id, check):
    with _lock:
        check()
        _path(data, chat_id).unlink()


def _clean_messages(messages):
    """The newest turns that fit: role and text only, at most MAX_MESSAGES of them and MAX_REQUEST bytes in all."""
    if not isinstance(messages, list) or not messages:
        raise ValueError("Choose a conversation to keep.")
    clean = []
    for message in messages[-MAX_MESSAGES:]:
        if (not isinstance(message, dict) or message.get("role") not in ("user", "assistant")
                or not isinstance(message.get("content"), str)):
            raise ValueError("Only conversation text can be saved.")
        clean.append({"role": message["role"], "content": message["content"][:MAX_MESSAGE_CHARS]})
    while len(clean) > 1 and len(json.dumps(clean, ensure_ascii=False).encode("utf-8")) > MAX_REQUEST - 4096:
        del clean[:2 if len(clean) > 2 else 1]
    return clean


def _title(title):
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Enter a title between 1 and 100 characters.")
    return " ".join(title.split())[:TITLE_CHARS]


def _write(path, entry, encrypt, check):
    """Replace one chat file atomically; a lock that lands while encrypting leaves the old file as it was."""
    payload = json.dumps(entry, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_REQUEST:
        raise ValueError("This conversation is too large to save.")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-", delete=False) as file:
        staging = Path(file.name)
        try:
            file.write(encrypt(payload))
            file.flush()
            os.fsync(file.fileno())
            file.close()
            check()
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)


def _make_room(folder, decrypt, check):
    """At the limit, remove the oldest chats that aren't pinned until one more fits."""
    found = []
    for path in folder.glob("*.chat"):
        if not _ID.fullmatch(path.stem):
            continue
        check()
        try:
            entry = _read(path, decrypt)
        except FileNotFoundError:
            continue
        found.append((bool(entry.get("pinned")), entry.get("saved_at", 0), path))
    spare = sorted((saved_at, path) for pinned, saved_at, path in found if not pinned)
    excess = len(found) - MAX_ARCHIVES + 1
    if excess > 0 and len(spare) < excess:
        raise ValueError("Unpin a chat so Capy can keep new ones.")
    for _saved_at, path in spare[:max(0, excess)]:
        path.unlink(missing_ok=True)


def keep_chat(data, chat_id, title, messages, encrypt, decrypt, check):
    """Create or update one chat as Ask Capy goes. A title you gave it (rename) is kept; until then the title follows
    the first question. A chat that was deleted meanwhile comes back under a new ID."""
    clean = _clean_messages(messages)
    title = _title(title)
    now = time.time()
    with _lock:
        check()
        folder = data / "saved-chats"
        existing = None
        if chat_id is not None:
            path = _path(data, chat_id)
            try:
                existing = _read(path, decrypt)
            except FileNotFoundError:
                existing = None
        if existing is None:
            if folder.is_dir():
                _make_room(folder, decrypt, check)
            chat_id = secrets.token_hex(16)
            path = _path(data, chat_id)
            existing = {"created_at": now, "pinned": False, "auto_title": True}
        entry = {"title": title if existing.get("auto_title", False) else existing["title"], "saved_at": now,
                 "created_at": existing.get("created_at", existing.get("saved_at", now)),
                 "pinned": bool(existing.get("pinned")), "auto_title": bool(existing.get("auto_title", False)),
                 "messages": clean}
        _write(path, entry, encrypt, check)
    return _row(chat_id, entry)


def _update(data, chat_id, change, encrypt, decrypt, check):
    with _lock:
        check()
        path = _path(data, chat_id)
        entry = _read(path, decrypt)
        change(entry)
        _write(path, entry, encrypt, check)
    return _row(chat_id, entry)


def rename_chat(data, chat_id, title, encrypt, decrypt, check):
    title = _title(title)
    return _update(data, chat_id, lambda entry: entry.update(title=title, auto_title=False), encrypt, decrypt, check)


def pin_chat(data, chat_id, pinned, encrypt, decrypt, check):
    if not isinstance(pinned, bool):
        raise ValueError("Choose pin or unpin.")
    return _update(data, chat_id, lambda entry: entry.update(pinned=pinned), encrypt, decrypt, check)
