"""Direct, socket-verified model HTTP for the hub and its Python helpers."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import time

from osenv import EXE, bin_dir, data_root
import shieldpolicy
import trustedlocal


ROOT = Path(__file__).absolute().parents[1]
CPU = bin_dir(ROOT) / f"llama-server{EXE}"  # on macOS: the Metal build (llmbackend)
GPU_DIRS = ("llama-vulkan", "llama-cuda", "llama-opencl")
GPU = tuple(CPU.parent / variant / CPU.name for variant in GPU_DIRS)
GENIE = Path(os.environ["LOCALAPPDATA"]) / "GenieX CLI" / "geniex.exe"
CHAT, EMBED, DEEP, VISION = 18181, 18190, 18192, 18193  # VISION: EmbeddingGemma 2 (photos + words, one space)
ENGINES = {CHAT: (CPU, *GPU, GENIE), EMBED: (CPU,), DEEP: (CPU,), VISION: (CPU,)}
BASE = re.compile(r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})(/[^?#]*)")
LOCAL_MODEL = re.compile(r"local/[a-zA-Z0-9][a-zA-Z0-9._-]*(?::[a-zA-Z0-9][a-zA-Z0-9._-]*)?")
INLINE_IMAGE = re.compile(r"data:image/(?:png|jpeg|webp|gif);base64,[a-zA-Z0-9+/]+={0,2}")
CHAT_PATH = "/v1/chat/completions"
EMBED_PATH = "/v1/embeddings"
LOADING_WAIT = 180  # seconds to wait for a model that is still loading (a cold chat model: a few to ~60 s)
PROPS_PATH = "/props"  # VISION only: read the server's per-start media marker
MEDIA_MARKER = re.compile(r"<__media_[A-Za-z0-9]{8,64}__>")
B64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")
MAX_IMAGE_B64 = 12 * 1024 * 1024


# llama-server's two refusals of a text with too many tokens: over the batch size (HTTP 500), over the context (400).
TOO_LONG = re.compile(rb'exceed_context_size_error|tokens\) is (?:too large to process|larger than the max context size)')


class TooLong(ValueError):
    """The local model refused a text because it has more tokens than fit."""


def endpoint(url):
    match = BASE.fullmatch(url) if isinstance(url, str) else None
    if not match or int(match[1]) not in ENGINES:
        raise PermissionError("Model inference requires an installed Capy loopback endpoint.")
    return int(match[1]), match[2]


def chat_config(cfg):
    """Validate before a port check, backend selection or model-cache lookup."""
    port, path = endpoint(cfg["llm_url"])
    model = cfg.get("llm_model")
    if port != CHAT or path not in ("/v1", "/v1/") or not isinstance(model, str) or not LOCAL_MODEL.fullmatch(model):
        raise PermissionError("Chat requires a local model at the installed chat endpoint.")
    return port


def launch_inputs(cfg):
    """Validate user-controlled paths before llmbackend probes the filesystem."""
    if Path(cfg.get("geniex_exe") or GENIE) != GENIE:
        raise PermissionError("The configured model executable is not an installed Capy engine.")
    dirs = cfg.get("llama_gpu_dirs")
    if dirs is not None and (not isinstance(dirs, list) or any(d not in GPU_DIRS for d in dirs)):
        raise PermissionError("Unknown llama.cpp build directory.")
    for exe in ENGINES[CHAT]:
        shieldpolicy.require_local_path(exe)
    for field in ("llm_gguf", "llm_mmproj"):
        if cfg.get(field):
            model_file(cfg[field])
    spec = cfg.get("llm_spec", "ngram-simple")
    if not isinstance(spec, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", spec):
        raise PermissionError("Invalid speculative decoding mode.")
    if not str(cfg.get("llm_keepalive", 14400)).isdecimal():
        raise PermissionError("Invalid engine keepalive.")
    if shieldpolicy.enabled():
        cached = Path.home() / ".cache" / "geniex" / "models" / cfg["llm_model"].split(":")[0]
        for directory in (cached, data_root(ROOT) / "models"):
            shieldpolicy.require_local_path(directory)
            for candidate in directory.glob("*.gguf"):
                shieldpolicy.require_local_path(candidate)


def model_file(path):
    shieldpolicy.require_local_path(path)
    if Path(path).suffix.lower() != ".gguf":
        raise PermissionError("The engine requires a local GGUF file.")


def engine(executable, port):
    if Path(executable) not in ENGINES.get(port, ()):
        raise PermissionError("The connected or selected executable is not the installed Capy engine.")
    shieldpolicy.require_local_path(executable)
    if not Path(executable).is_file():
        raise PermissionError("The installed engine executable is unavailable.")


def messages(history, limit=None, *, roles=("user", "assistant")):
    """Rebuild model messages using text and inline raster images only."""
    result = []
    for item in history:
        if not isinstance(item, dict) or item.get("role") not in roles:
            continue
        content = item.get("content")
        if isinstance(content, str):
            clean = content[:limit]
        elif isinstance(content, list):
            clean = []
            for part in content[:4]:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    clean.append({"type": "text", "text": part["text"][:limit]})
                if part.get("type") == "image_url" and isinstance(part.get("image_url"), dict):
                    url = part["image_url"].get("url")
                    if isinstance(url, str) and INLINE_IMAGE.fullmatch(url):
                        clean.append({"type": "image_url", "image_url": {"url": url}})
        else:
            continue
        result.append({"role": item["role"], "content": clean})
    return result


CUT = "\n\n[… the middle of this text was left out because it is too long …]\n\n"


def fit_text(entry, room):
    """Shorten a message's longest text to `room` UTF-8 bytes, keeping its start and its end. True if it was cut."""
    content = entry["content"]
    parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
    texts = [p for p in parts if p["type"] == "text"]
    sizes = [len(p["text"].encode("utf-8", errors="replace")) for p in texts]
    room = max(4000, room - 3000 * (len(parts) - len(texts)))
    if sum(sizes) <= room:
        return False
    longest = sizes.index(max(sizes))
    keep = max(0, room - (sum(sizes) - sizes[longest]) - len(CUT.encode()))
    raw = texts[longest]["text"].encode("utf-8", errors="replace")
    half = keep // 2
    text = raw[:half].decode("utf-8", "ignore") + CUT + raw[len(raw) - half:].decode("utf-8", "ignore")
    if isinstance(content, list):
        texts[longest]["text"] = text
    else:
        entry["content"] = text
    return True


def bytes_per_token(content) -> int:
    """A cautious guess. Plain prose runs above 4 bytes a token; code, numbers and other scripts can need one for every 2."""
    text = content if isinstance(content, str) else " ".join(p.get("text", "") for p in content)
    prose = len(re.findall(r"[A-Za-z\s.,;:'!?-]", text))
    return 3 if text and prose >= 0.95 * len(text) and len(text.split()) >= 0.12 * len(text) else 2


def was_cut(chat) -> bool:
    """True if fit_text left out part of the latest message."""
    content = chat[-1]["content"] if chat else ""
    return CUT in content if isinstance(content, str) else any(CUT in p.get("text", "") for p in content)


def recent_chat(history, context, answer_tokens):
    """Bound conversation history while retaining the latest question and its image."""
    budget = max(0, (context - answer_tokens - 2400) * 2)
    kept = []
    recent = messages(history, 4000)
    if recent and recent[-1]["role"] == "user":  # the question itself, often with pasted text, gets all the room there is
        recent[-1] = messages(history)[-1]
        rate = bytes_per_token(recent[-1]["content"])
        fit_text(recent[-1], budget * rate // 2 - 24)
    for entry in reversed(recent):
        content = entry["content"]
        parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
        size = sum(len(p["text"].encode("utf-8", errors="replace")) if p["type"] == "text" else 3000
                   for p in parts) + 24
        if not kept:
            size = size * 2 // bytes_per_token(content)
        if kept and size > budget:
            break
        kept.append(entry)
        budget -= size
    while len(kept) > 1 and kept[-1]["role"] == "assistant":
        kept.pop()
    return kept[::-1]


def _body(port, raw):
    source = json.loads(raw)
    if not isinstance(source, dict):
        raise ValueError("Expected a JSON model request.")
    if port == VISION:  # words, or exactly one JPEG/PNG behind the server's media marker - nothing else
        import base64
        values = source.get("input")
        if not isinstance(values, list) or not 0 < len(values) <= 64:
            raise ValueError("Expected 1-64 texts or images to embed.")
        clean = []
        for v in values:
            if isinstance(v, str):
                clean.append(v)
                continue
            data = v.get("multimodal_data") if isinstance(v, dict) else None
            if not (isinstance(v, dict) and set(v) == {"prompt_string", "multimodal_data"} and isinstance(v["prompt_string"], str)
                    and MEDIA_MARKER.fullmatch(v["prompt_string"]) and isinstance(data, list) and len(data) == 1
                    and isinstance(data[0], str) and len(data[0]) <= MAX_IMAGE_B64 and B64.fullmatch(data[0])):
                raise ValueError("Expected one image per embedding request item.")
            head = base64.b64decode(data[0][:24])
            if not (head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG\r\n\x1a\n")):
                raise ValueError("Only JPEG or PNG images can be embedded.")
            clean.append({"prompt_string": v["prompt_string"], "multimodal_data": [data[0]]})
        return {"input": clean}
    if port == EMBED:
        values = source.get("input")
        if not isinstance(values, list) or not all(isinstance(s, str) for s in values):
            raise ValueError("Expected a list of texts to embed.")
        return {"input": values}
    model = source.get("model")
    if not isinstance(model, str) or not (model == "inkling-2-mini" if port == DEEP else LOCAL_MODEL.fullmatch(model)):
        raise PermissionError("The model must be an installed local model.")
    if not isinstance(source.get("messages"), list):
        raise ValueError("Expected chat messages.")
    body = {"model": model, "messages": messages(source["messages"], roles=("system", "user", "assistant"))}
    for key in ("temperature", "max_tokens", "stream"):
        if key in source and type(source[key]) in (bool, int, float):
            body[key] = source[key]
    effort = source.get("chat_template_kwargs", {}).get("reasoning_effort")
    if port == DEEP and effort in ("low", "medium", "high"):
        body["chat_template_kwargs"] = {"reasoning_effort": effort}
    elif port != DEEP and source.get("chat_template_kwargs", {}).get("enable_thinking") is True:
        body["chat_template_kwargs"] = {"enable_thinking": True}
    if "response_format" in source:
        # The grounded decider only needs a bounded integer choice. Construct a
        # closed schema here so no schema URI or engine extension is forwarded.
        import llmbackend
        choices = source["response_format"]["json_schema"]["schema"]["properties"]["choice"]["enum"]
        if not isinstance(choices, list) or not 1 <= len(choices) <= 64 or any(type(v) is not int for v in choices):
            raise ValueError("Invalid local decision schema.")
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "decision", "strict": True, "schema": llmbackend._schema(choices)}}
    return body


@contextmanager
def open_model(req, timeout):
    """Yield a readable/iterable HTTPResponse. Works without a parent Popen handle."""
    port, path = endpoint(req.full_url)
    method = req.get_method()
    if method == "POST" and path == (EMBED_PATH if port in (EMBED, VISION) else CHAT_PATH):
        data = json.dumps(_body(port, req.data), allow_nan=False).encode("utf-8")
    elif method == "GET" and req.data is None and ((port == DEEP and path == "/health") or (port == VISION and path == PROPS_PATH)):
        data = None
    else:
        raise PermissionError("Unsupported model operation.")

    # llama-server opens its port before the model has loaded and answers 503 until it has. A model Capy just
    # started (first question, or after an idle unload) must not turn "hi" into an error: wait for it, on a fresh
    # verified connection each time, for up to LOADING_WAIT seconds.
    deadline = time.monotonic() + min(timeout, LOADING_WAIT)
    delay = 0.25
    while True:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.connect()
            conn.auto_open = False
            _, executable = trustedlocal._server_identity(conn.sock)
            engine(executable, port)
            # Never copy request headers, proxy settings or redirect locations.
            conn.request(method, path, data, {"Content-Type": "application/json", "Connection": "close"})
            response = conn.getresponse()
        except BaseException:
            conn.close()
            raise
        if response.status == 503 and time.monotonic() + delay < deadline:
            response.close()
            conn.close()
            time.sleep(delay)
            delay = min(delay * 2, 2.0)
            continue
        break
    try:
        with response:
            if response.status != 200:
                # The reply is only matched, never repeated in the error: errors are logged.
                if response.status in (400, 500) and TOO_LONG.search(response.read(65536)):
                    raise TooLong("The text is too long for the local model.")
                raise ValueError(f"Local model returned HTTP {response.status}.")
            yield response
    finally:
        conn.close()
