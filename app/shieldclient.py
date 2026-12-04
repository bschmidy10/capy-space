"""An opt-in, text-only OpenAI-compatible endpoint for Capy's on-device model."""
import hashlib
import hmac
import http.client
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

MODEL = "capy-private"
BASE = "/shield/v1"
MAX_BODY = 128 * 1024


class ClientAccess:
    def __init__(self):
        self.lock = threading.Lock()
        self.digest = None
        self.slot = threading.BoundedSemaphore(1)

    def manage(self, action, body):
        if body:
            raise ValueError("This action takes no parameters.")
        with self.lock:
            if action == "client-key":
                key = "capy-client-" + secrets.token_urlsafe(32)
                self.digest = hashlib.sha256(key.encode()).digest()
                return {"key": key, "model": MODEL}
            if action == "client-revoke":
                self.digest = None
            elif action != "client-status":
                raise LookupError("Unknown client action.")
            return {"enabled": self.digest is not None, "model": MODEL}

    def authorized(self, header):
        if not header.startswith("Bearer capy-client-") or len(header) > 150:
            return False
        trial = hashlib.sha256(header[7:].encode()).digest()
        with self.lock:
            return self.digest is not None and hmac.compare_digest(self.digest, trial)


ACCESS = ClientAccess()


def parse_request(body):
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object.")
    fields = {"model", "messages", "stream", "max_tokens", "max_completion_tokens", "temperature",
              "top_p", "stream_options"}
    if set(body) - fields or body.get("model") != MODEL or type(body.get("stream", False)) is not bool:
        raise ValueError("Select capy-private and use text chat with tools disabled.")
    rows = body.get("messages")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 48:
        raise ValueError("Supply between one and 48 text messages.")
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"role", "content"}
                or row["role"] not in ("system", "developer", "user", "assistant") or not isinstance(row["content"], str)):
            raise ValueError("Only plain text messages are accepted.")
    limit = body.get("max_completion_tokens", body.get("max_tokens", 650))
    if type(limit) is not int or limit < 1:
        raise ValueError("The token limit must be a positive integer.")
    if sum(len(m["content"]) for m in rows) > 24000:
        raise ValueError("The local chat context is limited to 24000 characters.")
    messages = [{"role": "system" if r["role"] == "developer" else r["role"], "content": r["content"]} for r in rows]
    return messages, min(limit, 1500), body.get("stream", False)


def handle(handler, method, unlocked, chat):
    def fail(code, message):
        return handler._json({"error": {"message": message, "type": "invalid_request_error"}}, code)

    if (handler.client_address[0] != "127.0.0.1"
            or handler.headers.get("Host", "").partition(":")[0] not in ("127.0.0.1", "localhost")
            or handler.headers.get("Origin") or not ACCESS.authorized(handler.headers.get("Authorization", ""))):
        return fail(401, "A dedicated local client key is required.")
    if not unlocked():
        return fail(423, "Unlock Capy with Windows Hello.")
    path = urlsplit(handler.path)
    if path.query:
        return fail(400, "Query parameters are not supported.")
    if method == "GET" and path.path == BASE + "/models":
        return handler._json({"object": "list", "data": [{"id": MODEL, "object": "model", "created": 0, "owned_by": "capy"}]})
    if method != "POST" or path.path != BASE + "/chat/completions":
        return fail(404, "Unknown local client endpoint.")
    try:
        length = int(handler.headers.get("Content-Length", 0))
    except ValueError:
        return fail(400, "Invalid length.")
    if not 0 < length <= MAX_BODY or handler.headers.get("Transfer-Encoding"):
        return fail(413, "Supply a bounded text request.")
    if handler.headers.get_content_type() != "application/json":
        return fail(415, "Use application/json.")
    try:
        messages, limit, stream = parse_request(json.loads(handler.rfile.read(length)))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return fail(400, "Invalid private text chat. Disable tools and image inputs.")
    if not ACCESS.slot.acquire(blocking=False):
        return fail(429, "The local client is busy.")
    def allowed():
        return unlocked() and ACCESS.authorized(handler.headers.get("Authorization", ""))
    try:
        if not allowed():
            return fail(403, "Local access ended.")
        answer = chat(messages, limit, allowed)
        if not allowed():
            return fail(403, "Local access ended.")
    except (ValueError, OSError, http.client.HTTPException, KeyError, TypeError, IndexError):
        return fail(503, "The verified local engine is unavailable.")
    finally:
        ACCESS.slot.release()
    base = {"id": "chatcmpl-" + secrets.token_hex(10), "created": int(time.time()), "model": MODEL}
    if stream:
        data = dict(base, object="chat.completion.chunk")
        chunks = [dict(data, choices=[{"index": 0, "delta": {"role": "assistant", "content": answer},
                                       "finish_reason": None}]),
                  dict(data, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])]
        content = "".join("data: " + json.dumps(r) + "\n\n" for r in chunks) + "data: [DONE]\n\n"
        return handler._send(200, content.encode(), "text/event-stream; charset=utf-8")
    return handler._json(dict(base, object="chat.completion", choices=[{"index": 0,
                              "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}]))
