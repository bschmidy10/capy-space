"""Explicitly saved conversation text, protected by Capy's data key."""

import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time


MAX_REQUEST = 256 * 1024
MAX_ARCHIVES = 40
_ID = re.compile(r"[0-9a-f]{32}")
_lock = threading.Lock()


def _path(data, chat_id):
    if not isinstance(chat_id, str) or not _ID.fullmatch(chat_id):
        raise ValueError("Invalid saved chat.")
    return data / "saved-chats" / (chat_id + ".chat")


def _read(path, decrypt):
    with path.open("rb") as source:
        blob = source.read(MAX_REQUEST + 4096)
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
        rows.append({"id": path.stem, "title": entry["title"], "saved_at": entry["saved_at"]})
    check()
    return sorted(rows, key=lambda entry: entry["saved_at"], reverse=True)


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
    return {"id": chat_id, "title": entry["title"], "saved_at": now}


def delete_chat(data, chat_id, check):
    with _lock:
        check()
        _path(data, chat_id).unlink()
