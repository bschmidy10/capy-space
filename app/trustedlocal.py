"""Send a request only over an already connected socket owned by an installed local engine."""
import ctypes
from ctypes import wintypes
from functools import lru_cache
import http.client
import json
import os
from pathlib import Path
import socket
import struct
import sys
from urllib.parse import urlsplit

from osenv import EXE, bin_dir


@lru_cache(maxsize=1)
def _peer_probe():
    if os.name != "nt":
        return None
    path = Path(__file__).resolve().parent.parent / "bin" / "capy_runtime.dll"
    if not path.is_file():
        return None
    try:
        function = ctypes.CDLL(str(path), winmode=0x100 | 0x800).capy_loopback_peer_v1
    except (AttributeError, OSError):
        raise PermissionError("The installed model identity verifier is unavailable.") from None
    function.argtypes = (ctypes.c_uint16, ctypes.c_uint16, ctypes.POINTER(ctypes.c_uint32),
                         ctypes.POINTER(ctypes.c_wchar), ctypes.c_size_t)
    function.restype = ctypes.c_size_t
    return function


def _server_identity(sock):
    # Windows reports both ends of a localhost connection. Match the accepted
    # server-side socket, including the ephemeral client port, before writing.
    client_ip, client_port = sock.getsockname()
    server_ip, server_port = sock.getpeername()
    if client_ip != "127.0.0.1" or server_ip != "127.0.0.1":
        raise PermissionError("Private inference requires the local loopback interface.")
    probe = _peer_probe()
    if probe is not None:
        path = ctypes.create_unicode_buffer(32768)
        pid = ctypes.c_uint32()
        length = probe(client_port, server_port, ctypes.byref(pid), path, len(path))
        if not 0 < length < len(path) or pid.value == 0:
            raise PermissionError("Windows could not verify the local inference connection.")
        return pid.value, Path(path.value)
    if os.name != "nt":
        return _posix_server_identity(server_ip, server_port, client_port)
    table = ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = wintypes.DWORD()
    for _ in range(4):
        buf = ctypes.create_string_buffer(size.value) if size.value else None
        status = table(buf, ctypes.byref(size), False, socket.AF_INET, 4, 0)
        if status == 0 and buf:
            break
        if status != 122 or size.value > 64 * 1024 * 1024:
            raise PermissionError("Windows could not verify the local inference connection.")
    else:
        raise PermissionError("Windows could not verify the local inference connection.")
    data = buf.raw
    count, = struct.unpack_from("<I", data)
    loopback = int.from_bytes(socket.inet_aton(server_ip), "little")
    for state, local, port, remote, peer, pid in struct.iter_unpack("<6I", data[4:4 + count * 24]):
        if (state, local, socket.ntohs(port & 0xffff), remote, socket.ntohs(peer & 0xffff)) == (
                5, loopback, server_port, loopback, client_port):
            break
    else:
        raise PermissionError("The local model connection could not be identified.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                  ctypes.POINTER(wintypes.DWORD))
    handle = kernel.OpenProcess(0x1000, False, pid)
    if handle:
        try:
            length = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(length.value)
            if kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
                return pid, Path(path.value)
        finally:
            kernel.CloseHandle(handle)
    raise PermissionError("The local model executable could not be verified.")


def _posix_server_identity(server_ip, server_port, client_port):
    """macOS / Linux: the same check as Windows' TCP table. lsof lists the sockets on server_port; keep the process whose
    socket is server_port -> client_port, or, while the server has not accept()ed yet (the connection still sits in the
    listen backlog, owned by no process), the one process listening on server_port. Then read that process's executable
    path from the kernel (macOS: libproc proc_pidpath, Linux: /proc/<pid>/exe)."""
    import subprocess
    lsof = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if Path(p).is_file()), None)
    if lsof is None:
        raise PermissionError("This system could not verify the local inference connection (lsof is missing).")
    try:
        out = subprocess.run([lsof, "-nP", "-w", f"-iTCP:{server_port}", "-Fpn"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        raise PermissionError("This system could not verify the local inference connection.") from None
    connected = f"{server_ip}:{server_port}->{server_ip}:{client_port}"
    listening = (f"{server_ip}:{server_port}", f"*:{server_port}")
    owners, listeners = set(), set()
    pid = None
    for line in out.splitlines():
        if line.startswith("p") and line[1:].isdecimal():
            pid = int(line[1:])
        elif line.startswith("n") and pid:
            if line[1:] == connected:
                owners.add(pid)
            elif line[1:] in listening:
                listeners.add(pid)
    pids = owners or listeners
    if len(pids) != 1:
        raise PermissionError("The local model connection could not be identified.")
    pid = pids.pop()
    try:
        if sys.platform == "darwin":
            libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            buf = ctypes.create_string_buffer(4096)
            if libproc.proc_pidpath(pid, buf, len(buf)) <= 0:
                raise OSError
            return pid, Path(os.fsdecode(buf.value))
        return pid, Path(os.readlink(f"/proc/{pid}/exe"))
    except OSError:
        raise PermissionError("The local model executable could not be verified.") from None


def endpoint_port(base):
    u = urlsplit(base)
    if (u.scheme != "http" or u.hostname not in ("localhost", "127.0.0.1") or
            u.username is not None or u.password is not None or u.path.rstrip("/") != "/v1"
            or u.query or u.fragment or not u.port):
        raise PermissionError("Private inference requires Capy’s local model endpoint.")
    return u.port


# macOS / Linux: lsof takes 0.1-1 s, so remember a verified (port -> engine process) pair while that process lives.
# A live process's listening socket can't be taken over by another one (llama-server doesn't set SO_REUSEPORT), and
# the cache is dropped as soon as the owner exits or a different process or engine list is passed.
_VERIFIED: dict[int, tuple] = {}


def post(port, path, payload, engines, unlocked, owner, timeout=90, max_bytes=2_000_000):
    if not unlocked():
        raise PermissionError("Capy is locked.")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.connect()
        conn.auto_open = False
        if not (os.name != "nt" and owner is not None and owner.poll() is None
                and _VERIFIED.get(port) == (owner.pid, tuple(engines))):
            pid, executable = _server_identity(conn.sock)
            if (owner is None or owner.poll() is not None or pid != owner.pid
                    or not any(executable == allowed.absolute() for allowed in engines)):
                raise PermissionError("The listening process is not a trusted Capy model engine.")
            if os.name != "nt":
                _VERIFIED[port] = (owner.pid, tuple(engines))
        if not unlocked():
            raise PermissionError("Capy is locked.")
        conn.request("POST", path, json.dumps(payload).encode("utf-8"),
                     {"Content-Type": "application/json", "Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("The local model could not complete this request.")
        raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("The local model response was too large.")
        return json.loads(raw)
    finally:
        conn.close()


def chat(cfg, root, ensure, get_owner, unlocked, messages, max_tokens=650, *, response_schema=None):
    port = endpoint_port(cfg["llm_url"])
    genie = Path(os.environ["LOCALAPPDATA"]) / "GenieX CLI" / "geniex.exe"
    cpu = bin_dir(root) / f"llama-server{EXE}"
    gpu = [bin_dir(root) / variant / f"llama-server{EXE}"
           for variant in ("llama-cuda", "llama-vulkan", "llama-opencl")]
    # Limit launches, too. A custom path or arbitrary forwarding process must
    # never receive the user's private messages.
    dirs = cfg.get("llama_gpu_dirs")
    if (not str(cfg.get("llm_model", "")).startswith("local/")
            or Path(cfg.get("geniex_exe") or genie) != genie or
            (dirs is not None and (not isinstance(dirs, list) or
                                  any(item not in ("llama-cuda", "llama-vulkan", "llama-opencl") for item in dirs)))):
        raise PermissionError("Private chat requires a standard installed Capy engine.")
    if not unlocked() or ensure(cfg):
        raise ValueError("The local inference engine is unavailable.")
    payload = {"model": cfg["llm_model"], "messages": messages, "max_tokens": max_tokens,
               "stream": False, "temperature": 0.2}
    if response_schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "reply", "strict": True, "schema": response_schema}}
    engines = [cpu, genie, *gpu]
    owner = get_owner()
    if response_schema is None:
        import nativemodel
        native_reply = nativemodel.try_chat(port, payload, engines, unlocked, owner)
        if native_reply is not None:
            return native_reply
    result = post(port, "/v1/chat/completions", payload, engines, unlocked, owner)
    reply = result["choices"][0]["message"]["content"]
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("The local model returned an empty reply.")
    return reply
