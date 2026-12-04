"""C ABI bridge for compatible, non-streaming Gemma requests on the calling thread."""
import base64
import binascii
import ctypes as ct
from functools import lru_cache
import json
import os
from pathlib import Path

_DLL = Path(__file__).resolve().parent.parent / "bin" / "capy_model.dll"
_MODEL = "local/capy-chat-vl:Q4_0"
_MAX_REPLY = 2_000_000
_IMAGE = 2 * 1024 * 1024
_ROLES = {"system": 0, "user": 1, "assistant": 2}
_GRANT = ct.CFUNCTYPE(ct.c_uint8, ct.c_void_p)


class _Part(ct.Structure):
    _fields_ = [("kind", ct.c_uint32), ("data", ct.c_char_p), ("length", ct.c_size_t)]


class _Message(ct.Structure):
    _fields_ = [("role", ct.c_uint32), ("multipart", ct.c_uint32),
                ("parts", ct.POINTER(_Part)), ("count", ct.c_size_t)]


@lru_cache(maxsize=1)
def _load(path):
    # Only a missing optional binary is a migration fallback. A broken shipped DLL is terminal.
    dll = ct.CDLL(str(path), winmode=0x100 | 0x800)
    call = dll.capy_private_chat_v1
    call.argtypes = (ct.c_void_p, ct.c_uint32, ct.c_uint16, ct.c_char_p, ct.c_size_t,
                     ct.POINTER(_Message), ct.c_size_t, ct.c_uint32, _GRANT, ct.c_void_p,
                     ct.c_void_p, ct.c_size_t)
    call.restype = ct.c_int32
    return call


def _parts(messages):
    if type(messages) is not list or not 1 <= len(messages) <= 12:
        return None
    result = []
    images = image_bytes = text_bytes = 0
    for msg in messages:
        if type(msg) is not dict or msg.keys() != {"role", "content"} or type(msg["role"]) is not str:
            return None
        role = _ROLES.get(msg["role"])
        if role is None:
            return None
        content = msg["content"]
        multipart = type(content) is list
        if not multipart:
            if type(content) is not str:
                return None
            content = [{"type": "text", "text": content}]
        if not 1 <= len(content) <= 8:
            return None
        parts = []
        for p in content:
            if type(p) is not dict:
                return None
            if p.get("type") == "text" and p.keys() == {"type", "text"}:
                text = p["text"]
                if type(text) is not str or not 0 < len(text) <= 65_536:
                    return None
                try:
                    raw = text.encode("utf-8")
                except UnicodeEncodeError:
                    return None
                text_bytes += len(raw)
                if len(raw) > 65_536 or text_bytes > 131_072:
                    return None
                kind = 0
            elif p.get("type") == "image_url" and p.keys() == {"type", "image_url"} and role == 1:
                image = p["image_url"]
                if type(image) is not dict or image.keys() != {"url"} or type(image["url"]) is not str:
                    return None
                url = image["url"]
                if images >= 4 or len(url) > 32 + 4 * ((_IMAGE + 2) // 3):
                    return None
                prefix, _, encoded = url.partition(",")
                kind = {"data:image/png;base64": 1, "data:image/jpeg;base64": 2}.get(prefix)
                if kind is None:
                    return None
                try:
                    raw = base64.b64decode(encoded, validate=True)
                except (ValueError, binascii.Error):
                    return None
                images += 1
                image_bytes += len(raw)
                if not 0 < len(raw) <= _IMAGE or image_bytes > 2 * _IMAGE:
                    return None
                if base64.b64encode(raw).decode("ascii") != encoded:
                    return None
            else:
                return None
            parts.append(_Part(kind, raw, len(raw)))
        array = (_Part * len(parts))(*parts)
        # ctypes retains the nested arrays and byte strings for the duration of the call.
        result.append(_Message(role, multipart, array, len(parts)))
    return (_Message * len(result))(*result)


def try_chat(port, payload, engines, unlocked, owner):
    """Return None only for a compatibility decision made before dispatch."""
    if (os.name != "nt" or payload.keys() != {"model", "temperature", "stream", "max_tokens", "messages"}
            or payload["model"] != _MODEL or payload["stream"] is not False or payload["temperature"] != 0.2
            or type(payload["max_tokens"]) is not int or not 1 <= payload["max_tokens"] <= 4096):
        return None
    try:
        _DLL.stat()
    except FileNotFoundError:
        return None
    messages = _parts(payload["messages"])
    if messages is None:
        return None
    try:
        call = _load(_DLL)
    except (OSError, AttributeError):
        raise PermissionError("The installed private model transport is unavailable.") from None
    if owner is None or owner.poll() is not None or not unlocked():
        raise PermissionError("Private model authorization expired.")
    # Popen owns this Windows HANDLE. Keep the Popen object alive until Rust returns.
    handle = getattr(owner, "_handle", None)
    if not isinstance(handle, int) or handle <= 0 or type(owner.pid) is not int or not 0 < owner.pid <= 0xffffffff:
        raise PermissionError("The spawned local model process could not be verified.")
    paths = json.dumps([str(p.absolute()) for p in engines], ensure_ascii=True).encode("ascii")
    errors = []

    @_GRANT
    def grant(_):
        if errors:
            return 0
        try:
            return int(bool(unlocked()))
        except BaseException as exc:
            # ctypes must never swallow a policy exception and return an undefined byte.
            errors.append(exc)
            return 0

    out = ct.create_string_buffer(_MAX_REPLY)
    count = call(handle, owner.pid, port, paths, len(paths), messages, len(messages),
                 payload["max_tokens"], grant, None, out, len(out))
    if errors:
        raise errors[0]
    if count == -2 or not unlocked():
        raise PermissionError("Private model authorization expired.")
    if count == -1:
        return None
    if count == -3:
        raise TimeoutError("The local model request timed out.")
    if not 0 < count <= len(out):
        raise ValueError("The local model could not complete this request.")
    text = ct.string_at(out, count).decode("utf-8")
    if not unlocked():
        raise PermissionError("Private model authorization expired.")
    return text
