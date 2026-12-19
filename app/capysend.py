"""Opt-in HTTPS implementation of the LocalSend v2 upload API.

Wire reference: https://github.com/localsend/protocol#4-file-transfer-http-aka-upload-api
Private IPv4 discovery, register, bounded multicast discovery windows, and regular
files only. No HTTP, v1, reverse downloads, folder paths, or receiver PIN mode.
Only the TLS identity and completed files persist below data/capysend.
"""
import contextlib
import ctypes
from dataclasses import dataclass, field
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import io
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import socket
import stat
import struct
import tempfile
import threading
import time
import unicodedata
from urllib.parse import parse_qs, urlencode, urlsplit

if __package__:
    from . import capysend_tls, nativesend, shieldpolicy
else:
    import capysend_tls
    import nativesend
    import shieldpolicy

PORT = 53317
API = "/api/localsend/v2/"
MAX_BODY = 128 * 1024
MAX_FILE = 256 * 1024**2
MAX_INBOX = 1024**3
MAX_COUNT = 512
MAX_BATCH = 32
BLOCK = 64 * 1024
OFFER_TIME = 90
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")))
_guard = threading.RLock()
_current = None


def address(value):
    text = str(value)
    code = nativesend.address_status(text)
    if code == 0:
        return text
    if code == 1:
        raise ValueError("Enter a numeric private IPv4 address.")
    if code == 2:
        raise ValueError("Choose a private LAN or loopback IPv4 address.")
    try:
        ip = ipaddress.IPv4Address(text)
    except ValueError:
        raise ValueError("Enter a numeric private IPv4 address.") from None
    if not any(ip in net for net in PRIVATE):
        raise ValueError("Choose a private LAN or loopback IPv4 address.")
    return str(ip)


def windows_interfaces(fetch):
    """Decode the documented GetIpAddrTable ABI, including native DWORD alignment."""
    size = ctypes.c_uint32()
    for _ in range(3):
        if size.value > 1024 * 1024:
            break
        buf = ctypes.create_string_buffer(size.value) if size.value else None
        error = fetch(buf, ctypes.byref(size), False)
        if error == 122:  # ERROR_INSUFFICIENT_BUFFER
            continue
        if error or buf is None:
            break
        raw = buf.raw
        row = struct.Struct("=4sI4sIIHH")
        count, = struct.unpack_from("=I", raw)
        if 4 + count * row.size > len(raw):
            break
        result = {}
        for ip, _, mask, _, _, _, flags in row.iter_unpack(raw[4:4 + count * row.size]):
            if flags & (0x08 | 0x40):  # disconnected or deleted
                continue
            with contextlib.suppress(ValueError):
                numeric = address(socket.inet_ntoa(ip))
                if not ipaddress.ip_address(numeric).is_loopback:
                    result[numeric] = str(ipaddress.IPv4Network((numeric, socket.inet_ntoa(mask)), strict=False))
        return result
    return {}


def interfaces():
    if os.name == "nt":
        return windows_interfaces(ctypes.windll.iphlpapi.GetIpAddrTable)
    return {}  # Manual binding is also available.


def port_number(value):
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdigit() or len(str(value)) > 5:
        raise ValueError("Enter a port from 1 to 65535.")
    n = nativesend.port_value(str(value))
    if n is None:
        n = int(value)
    if not 1 <= n <= 65535:
        raise ValueError("Enter a port from 1 to 65535.")
    return n


def safe_name(name):
    if (not isinstance(name, str) or not name or len(name.encode("utf-8")) > 200
            or name[0] == "." or name[-1] in ". " or PureWindowsPath(name).is_reserved()
            or any(c in '<>:"/\\|?*' or unicodedata.category(c).startswith("C") for c in name)):
        raise ValueError("Choose a regular file with a safe, plain filename.")
    return name


def object_body(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key.")
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Invalid JSON.") from None
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value


def peer_info(info):
    if not isinstance(info, dict) or info.get("protocol", "https") != "https":
        raise ValueError("This device must use LocalSend encryption.")
    if not re.fullmatch(r"2\.\d{1,3}", str(info.get("version", ""))):
        raise ValueError("This device must support LocalSend v2.")
    alias = info.get("alias")
    if not isinstance(alias, str) or not alias or len(alias) > 100 or any(unicodedata.category(c).startswith("C") for c in alias):
        raise ValueError("Invalid device name.")
    return alias


def file_specs(files):
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_BATCH:
        raise ValueError("Offer between 1 and 32 files.")
    names, total, specs = set(), 0, {}
    for key, item in files.items():
        if not key or len(key) > 256 or not isinstance(item, dict) or item.get("id") != key:
            raise ValueError("Invalid file identifier.")
        name = safe_name(item.get("fileName"))
        size, digest = item.get("size"), item.get("sha256")
        if type(size) is not int or not 0 <= size <= MAX_FILE:
            raise ValueError("File exceeds the 256 MiB limit.")
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch("[a-fA-F0-9]{64}", digest)):
            raise ValueError("Invalid SHA-256.")
        folded = nativesend.filename_key(name)
        total += size
        if folded in names or total > MAX_FILE:
            raise ValueError("Duplicate name or offer over 256 MiB.")
        names.add(folded)
        specs[key] = {"name": name, "size": size, "sha256": (digest or "").lower()}
    return specs


class WireError(Exception):
    def __init__(self, status):
        self.status = status


@dataclass
class Offer:
    ip: str
    pin: str
    alias: str
    files: dict
    sid: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    event: threading.Event = field(default_factory=threading.Event)
    state: str = "pending"
    tokens: dict = field(default_factory=dict)
    active: dict = field(default_factory=dict)
    done: set = field(default_factory=set)
    expires: float = field(default_factory=lambda: time.monotonic() + OFFER_TIME)


def disconnect(sock):
    with contextlib.suppress(OSError, ValueError):
        sock.shutdown(socket.SHUT_RDWR)


class TransferInterrupt(threading.Event):
    """Checked before each native TLS read/write and after a blocked socket wakes."""
    def __init__(self, revision):
        super().__init__()
        self.revision = revision

    def is_set(self):
        if not super().is_set():
            try:
                shieldpolicy.require_unprotected(self.revision)
            except PermissionError:
                self.set()
        return super().is_set()


class Listener(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, endpoint, runtime):
        self.runtime = runtime
        self.tls = capysend_tls.ServerTLS(runtime.pem)
        self.connections = {}
        self.drained = threading.Event()
        self.drained.set()
        super().__init__(endpoint, Handler, bind_and_activate=False)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.server_bind()
            self.server_activate()
        except BaseException:
            self.server_close()
            raise

    def server_bind(self):
        # HTTPServer's default also performs a reverse DNS lookup.
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()

    def process_request(self, sock, endpoint):
        with self.runtime.mu:
            try:
                address(endpoint[0])
                self.runtime.check()
                if len(self.connections) >= 12:
                    raise ValueError()
            except (ValueError, PermissionError):
                sock.close()
                return
            self.drained.clear()
            self.connections[sock] = [time.monotonic() + 25, TransferInterrupt(self.runtime.policy_revision)]
        super().process_request(sock, endpoint)

    def finish_request(self, sock, endpoint):
        self.runtime.check()
        stream = self.tls.accept(sock, self.connections[sock][1])
        try:
            self.RequestHandlerClass(stream, endpoint, self)
        finally:
            stream.finish_tls()

    def shutdown_request(self, sock):
        with self.runtime.mu:
            self.connections.pop(sock, None)
            if not self.connections:
                self.drained.set()
        super().shutdown_request(sock)

    def handle_error(self, request, client_address):
        # Malformed and interrupted LAN requests must not log URLs or tokens.
        pass


class Handler(BaseHTTPRequestHandler):
    server_version = "CapySend"
    sys_version = ""

    def log_message(self, *args):
        pass

    def blocks(self, limit):
        lengths = self.headers.get_all("Content-Length") or []
        enc = self.headers.get_all("Transfer-Encoding") or []
        if enc:
            if lengths or len(enc) != 1 or enc[0].lower() != "chunked":
                raise WireError(400)
            left = limit
            while True:
                line = self.rfile.readline(129)
                size, _, _ext = line[:-2].partition(b";")
                if not line.endswith(b"\r\n") or len(line) > 128 or not re.fullmatch(b"[0-9a-fA-F]{1,16}", size):
                    raise WireError(400)
                n = int(size, 16)
                if n > left:
                    raise WireError(400)
                if n == 0:
                    if self.rfile.readline(3) != b"\r\n":
                        raise WireError(400)
                    return
                yield from self.read_n(n)
                left -= n
                if self.rfile.read(2) != b"\r\n":
                    raise WireError(400)
        elif len(lengths) == 1 and re.fullmatch(r"[0-9]{1,12}", lengths[0]) and int(lengths[0]) <= limit:
            yield from self.read_n(int(lengths[0]))
        else:
            raise WireError(400)

    def read_n(self, size):
        while size:
            data = self.rfile.read(min(size, BLOCK))
            if not data:
                raise WireError(400)
            yield data
            size -= len(data)

    def handle_api(self):
        rt = self.server.runtime
        url = urlsplit(self.path)
        ip, pin = self.client_address[0], self.request.pin
        rt.check()
        if self.command == "GET" and url.path == API + "info":
            return rt.info()
        if self.command != "POST":
            raise WireError(404)
        if url.path in (API + "register", API + "prepare-upload"):
            body = object_body(b"".join(self.blocks(MAX_BODY)))
            if url.path == API + "register":
                rt.remember(ip, port_number(body.get("port", PORT)), pin, peer_info(body))
                return rt.info()
            info = body.get("info")
            alias = peer_info(info)
            offer = Offer(ip, pin, alias, file_specs(body.get("files")))
            with rt.mu:
                self.server.connections[self.request.raw][0] = time.monotonic() + OFFER_TIME + 5
                rt.check()
                if rt.offer:
                    raise WireError(409)
                known = rt.peers.get(f"{ip}:{port_number(info.get('port', PORT))}")
                if known and known["fingerprint"] != pin:
                    raise WireError(403)
                rt.capacity(offer)
                rt.offer = offer
            deadline = time.monotonic() + OFFER_TIME
            while not offer.event.wait(0.25) and time.monotonic() < deadline:
                if self.request.peer_disconnected():
                    break
            with rt.mu:
                if offer.state != "accepted" or rt.offer is not offer or offer.expires <= time.monotonic():
                    if rt.offer is offer:
                        rt.end_offer()
                    raise WireError(403)
                return {"sessionId": offer.sid, "files": dict(offer.tokens)}
        if url.path not in (API + "upload", API + "cancel"):
            raise WireError(404)
        query = parse_qs(url.query, max_num_fields=4, strict_parsing=True)
        if any(len(v) != 1 for v in query.values()) or "sessionId" not in query:
            raise WireError(400)
        with rt.mu:
            offer = rt.offer
            if not offer or offer.sid != query["sessionId"][0]:
                raise WireError(409)
            if offer.state != "accepted" or not nativesend.same_peer(offer.ip, offer.pin, ip, pin):
                raise WireError(403)
            if offer.expires <= time.monotonic():
                rt.end_offer()
                raise WireError(409)
            if url.path == API + "cancel":
                rt.end_offer()
                return None
            if "fileId" not in query or "token" not in query:
                raise WireError(400)
            fid, token = query["fileId"][0], query["token"][0]
            if fid not in offer.tokens or not hmac.compare_digest(offer.tokens[fid].encode(), token.encode()):
                raise WireError(403)
            if fid in offer.active or fid in offer.done:
                raise WireError(409)
            offer.active[fid] = self.request
            self.server.connections[self.request.raw][0] = time.monotonic() + 1800
        try:
            rt.receive(offer, fid, self.blocks(offer.files[fid]["size"]))
        finally:
            with rt.mu:
                offer.active.pop(fid, None)

    def respond(self):
        code, raw = 200, b""
        try:
            result = self.handle_api()
            if result is not None:
                raw = json.dumps(result).encode()
        except WireError as exc:
            code = exc.status
        except PermissionError:
            code = 403
        except (ValueError, TypeError):
            code = 400
        except OSError:
            code = 500
        if shieldpolicy.enabled():
            self.close_connection = True
            return
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        if raw:
            self.send_header("Content-Type", "application/json")
        self.end_headers()
        if raw:
            self.server.runtime.check()
            self.wfile.write(raw)

    do_GET = do_POST = respond


def local_source(value, identity_path):
    if not isinstance(value, str) or not value or len(value) > 2048 or "\0" in value:
        raise ValueError("Enter an absolute path to a local file.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Enter an absolute path to a local file.")
    if os.name == "nt":
        # Reject UNC, device namespaces, alternate streams, mapped shares and
        # reparse points before following them or opening a file.
        if (not re.fullmatch("[A-Za-z]:", path.drive)
                or any(":" in part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                       for part in path.parts[1:])
                or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3, 6)):
            raise ValueError("Choose a file on a local drive.")
    for parent in reversed((path, *path.parents)):
        attrs = parent.lstat()
        if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0) & 0x400:
            raise ValueError("Choose a local file without links or junctions.")
    if not stat.S_ISREG(attrs.st_mode) or not 0 <= attrs.st_size <= MAX_FILE:
        raise ValueError("Choose a regular file up to 256 MiB.")
    if os.path.samefile(path, identity_path):
        raise ValueError("The TLS identity is private.")
    safe_name(path.name)
    return path, stamp(attrs)


def stamp(attrs):
    return (attrs.st_dev, attrs.st_ino, attrs.st_size, attrs.st_mtime_ns)


def multicast_socket(ip, port):
    group = "224.0.0.167"
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        udp.bind((ip if os.name == "nt" else group, port))
        adapter = socket.inet_aton(ip)
        udp.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + adapter)
        udp.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, adapter)
        udp.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        udp.settimeout(0.5)
        return udp
    except BaseException:
        udp.close()
        raise


class Runtime:
    def __init__(self, ctx):
        self.policy_revision = shieldpolicy.require_unprotected()
        self.data = Path(ctx["data"])
        self.unlocked = ctx["unlocked"]
        self.root = self.data / "capysend"
        self.inbox = self.root / "Received"
        self.pem, self.pin, self.client_tls = capysend_tls.identity(self.root)
        self.mu = threading.RLock()
        self.closed = threading.Event()
        self.server = None
        self.offer = None
        self.peers = {}
        self.selected = None
        self.job = None
        self.outgoing = set()
        self.last_announce = float("-inf")
        self.discovery = None
        self.receipt = ""
        self.monitor = threading.Thread(target=self.watch, daemon=True, name="CapySend expiry")
        self.monitor.start()

    def check(self):
        shieldpolicy.require_unprotected(self.policy_revision)
        if self.closed.is_set() or not self.unlocked():
            raise PermissionError("Capy Send is locked or stopped.")

    def watch(self):
        while not self.closed.wait(0.5):
            try:
                self.check()
            except Exception:
                with _guard:
                    if _current is self:
                        stop()
                return
            with self.mu:
                now = time.monotonic()
                if self.offer and self.offer.expires <= now:
                    self.end_offer()
                if self.server:
                    for sock, (expiry, interrupt) in self.server.connections.items():
                        if expiry <= now:
                            interrupt.set()
                            disconnect(sock)

    def info(self):
        with self.mu:
            port = self.server.server_port if self.server else PORT
            return {"alias": "Capy Send", "version": "2.2", "deviceModel": "Capy Space",
                    "deviceType": "desktop", "protocol": "https", "port": port,
                    "fingerprint": self.pin, "download": False}

    def start(self, ip, port):
        with self.mu:
            self.check()
            if self.server:
                if self.server.server_address != (ip, port):
                    raise ValueError("Stop the current listener before changing its address.")
                return
            self.inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
            server = Listener((ip, port), self)
            self.server = server
            # HTTPServer.server_bind normally supplies these attributes.
            server.server_port = server.server_address[1]
            threading.Thread(target=server.serve_forever, args=(0.1,), name="CapySend HTTPS", daemon=True).start()

    def close(self):
        with self.mu:
            self.closed.set()
            self.end_offer()
            server, self.server = self.server, None
            for sock in self.outgoing:
                disconnect(sock)
            if self.discovery:
                self.discovery.close()
            if server:
                for sock, (_, interrupt) in server.connections.items():
                    interrupt.set()
                    disconnect(sock)
        if server:
            server.shutdown()
            server.server_close()
            server.drained.wait(2)

    def end_offer(self):
        offer, self.offer = self.offer, None
        if offer:
            offer.state = "closed"
            offer.event.set()
            for stream in offer.active.values():
                stream.interrupted.set()
                disconnect(stream.raw)

    def capacity(self, offer):
        needed = sum(item["size"] for item in offer.files.values())
        used, count = 0, 0
        with os.scandir(self.inbox) as entries:
            for entry in entries:
                count += 1
                if count + len(offer.files) > MAX_COUNT:
                    raise WireError(409)
                used += entry.stat(follow_symlinks=False).st_size
        if (used + needed > MAX_INBOX or shutil.disk_usage(self.inbox).free < needed + 8 * 1024**2
                or any(os.path.lexists(self.inbox / item["name"]) for item in offer.files.values())):
            raise WireError(409)

    def decide(self, sid, action):
        with self.mu:
            self.check()
            offer = self.offer
            if not offer or offer.sid != sid:
                raise LookupError("That offer has ended.")
            if action == "cancel":
                self.end_offer()
                return
            if offer.state != "pending" or offer.expires <= time.monotonic():
                raise ValueError("This offer is no longer pending.")
            if action == "decline":
                self.end_offer()
                return
            try:
                self.capacity(offer)
            except WireError:
                self.end_offer()
                raise ValueError("Name conflict or incoming storage limit reached.") from None
            offer.tokens = {fid: secrets.token_urlsafe(32) for fid in offer.files}
            offer.state = "accepted"
            offer.expires = time.monotonic() + 120
            offer.event.set()

    def receive(self, offer, fid, blocks):
        item = offer.files[fid]
        # A hidden temporary file on the destination volume keeps publication atomic.
        temp = tempfile.NamedTemporaryFile(dir=self.inbox, prefix=".capysend-", suffix=".part", delete=False)
        try:
            with temp, nativesend.stream(item["size"], item["sha256"]) as verifier:
                for block in blocks:
                    with self.mu:
                        self.check()
                        now = time.monotonic()
                        if self.offer is not offer or offer.expires <= now:
                            raise WireError(409)
                        offer.expires = now + 120
                    code = verifier.update(block)
                    if code:
                        raise WireError(code)
                    temp.write(block)
                code = verifier.finish()
            with self.mu:
                self.check()
                if self.offer is not offer or offer.expires <= time.monotonic():
                    raise WireError(409)
                if code:
                    raise WireError(code)
                try:
                    destination = self.inbox / item["name"]
                    if os.name == "nt":
                        os.rename(temp.name, destination)  # Windows refuses an existing target.
                    else:
                        os.link(temp.name, destination)
                except FileExistsError:
                    raise WireError(409) from None
                offer.done.add(fid)
                self.receipt = item["name"]
                offer.expires = time.monotonic() + 120
                if len(offer.done) == len(offer.files):
                    self.offer = None
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def remember(self, ip, port, pin, alias):
        with self.mu:
            self.check()
            if pin == self.pin:
                raise ValueError("That address belongs to this Capy Send identity.")
            key = f"{ip}:{port}"
            old = self.peers.get(key)
            if old and pin != old["fingerprint"]:
                raise PermissionError("The device certificate changed. Stop Capy Send and verify the device again.")
            if not old and len(self.peers) >= 32:
                raise ValueError("Device list is full. Stop Capy Send to clear it.")
            peer = {"key": key, "address": ip, "port": port, "fingerprint": pin, "alias": alias}
            self.peers[key] = peer
            return peer

    def discovery_loop(self, udp, subnet, deadline):
        # One window, one registration at a time, at most eight distinct peers.
        seen = set()
        try:
            while not self.closed.is_set() and time.monotonic() < deadline and len(seen) < 8:
                try:
                    packet, (origin, _) = udp.recvfrom(4097)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if len(packet) > 4096:
                    continue
                try:
                    self.check()
                    ip = address(origin)
                    if ipaddress.ip_address(ip) not in subnet:
                        continue
                    info = object_body(packet)
                    peer_info(info)
                    pin = info.get("fingerprint")
                    if not isinstance(pin, str) or not re.fullmatch("[a-fA-F0-9]{64}", pin):
                        continue
                    pin = pin.lower()
                    if pin == self.pin or info.get("announce") is not True or ip in seen:
                        continue
                    port = port_number(info.get("port", PORT))
                    seen.add(ip)
                    self.connect(ip, port, advertised=pin)
                except (ValueError, LookupError, OSError, http.client.HTTPException):
                    continue
        finally:
            with self.mu:
                udp.close()
                if self.discovery is udp:
                    self.discovery = None

    def announce(self):
        with self.mu:
            self.check()
            if not self.server:
                raise ValueError("Start the listener before announcing.")
            ip = self.server.server_address[0]
            if self.discovery or time.monotonic() - self.last_announce < 30:
                raise ValueError("Wait 30 seconds before announcing again.")
            network = interfaces().get(ip)
            if not network:
                raise ValueError("The selected LAN interface is unavailable. Use a manual connection.")
            # The advertised HTTPS port can differ from the default discovery port.
            udp = multicast_socket(ip, PORT)
            try:
                self.check()
                udp.sendto(json.dumps(dict(self.info(), announce=True)).encode(), ("224.0.0.167", PORT))
                self.discovery = udp
                self.last_announce = time.monotonic()
                threading.Thread(target=self.discovery_loop, args=(udp, ipaddress.ip_network(network), self.last_announce + 30),
                                 name="CapySend discovery", daemon=True).start()
            except BaseException:
                udp.close()
                raise

    @contextlib.contextmanager
    def connection(self, ip, port, pin=None, job=None):
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw.settimeout(5)
        sock = raw
        conn = None
        try:
            with self.mu:
                self.check_job(job)
                self.outgoing.add(raw)
            raw.connect((ip, port))
            with self.mu:
                self.check_job(job)
                sock = self.client_tls.wrap_socket(raw, server_hostname=ip, do_handshake_on_connect=False)
                self.outgoing.discard(raw)
                self.outgoing.add(sock)
                if job:
                    job["socket"] = sock
            self.check_job(job)
            sock.do_handshake()
            seen = hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest()
            if pin and not hmac.compare_digest(pin, seen):
                raise PermissionError("The peer TLS fingerprint changed. Transfer stopped.")
            self.check_job(job)
            conn = http.client.HTTPConnection(ip, port)
            conn.auto_open = False
            conn.sock = sock
            conn.check_transfer = lambda: self.check_job(job)
            sock.settimeout(15)
            with shieldpolicy.unprotected_operation(check=lambda: self.check_job(job)):
                yield conn, seen
        finally:
            with self.mu:
                self.outgoing.discard(raw)
                self.outgoing.discard(sock)
                if job:
                    job.pop("socket", None)
            if conn:
                conn.close()
            sock.close()
            raw.close()

    def check_job(self, job):
        self.check()
        if job and job["cancel"].is_set():
            raise PermissionError("Send cancelled.")

    def connect(self, ip, port, advertised=None):
        with self.mu:
            known = self.peers.get(f"{ip}:{port}", {})
            register = self.server is not None
        if advertised and known and known["fingerprint"] != advertised:
            raise PermissionError("Discovery fingerprint differs from this device's pin.")
        with self.connection(ip, port, advertised or known.get("fingerprint")) as (conn, seen):
            if register:
                request_json(conn, "register", self.info())
            else:
                conn.request("GET", API + "info")
            _, info = response(conn, expect_json=True)
        return self.remember(ip, port, seen, peer_info(info))

    def preview(self, body):
        with self.mu:
            peer = self.peers.get(str(body.get("peer")))
            if not peer:
                raise LookupError("Connect to the receiving device first.")
            path, attrs = local_source(body.get("path"), self.pem)
            token = secrets.token_urlsafe(24)
            self.selected = (token, peer.copy(), path, attrs, time.monotonic() + 120)
            return {"selection": token, "name": path.name, "size": attrs[2], "peer": peer.copy()}

    def send(self, body):
        with self.mu:
            self.check()
            if self.job and self.job["state"] == "sending":
                raise ValueError("A send is already in progress.")
            selected = self.selected
            if (not selected or body.get("confirmed") is not True or selected[0] != body.get("selection")
                    or time.monotonic() >= selected[4]):
                raise PermissionError("Review this file and device again before sending.")
            _, peer, path, attrs, _ = selected
            self.selected = None
            job = {"id": secrets.token_urlsafe(16), "state": "sending", "message": "Waiting for the receiver",
                   "name": path.name, "sent": 0, "size": attrs[2], "cancel": threading.Event()}
            self.job = job
            threading.Thread(target=self.transfer, args=(job, peer, path, attrs), name="CapySend upload", daemon=True).start()

    def transfer(self, job, peer, path, attrs):
        remote = None
        args = peer["address"], peer["port"], peer["fingerprint"]
        try:
            self.check_job(job)
            if local_source(str(path), self.pem)[1] != attrs:
                raise ValueError("The file changed. Review it again.")
            with path.open("rb") as src:
                if stamp(os.fstat(src.fileno())) != attrs:
                    raise ValueError("The file changed. Review it again.")
                fid = secrets.token_urlsafe(16)
                spec = {"id": fid, "fileName": path.name, "size": attrs[2], "fileType": "application/octet-stream"}
                with self.connection(*args, job=job) as (conn, _):
                    conn.sock.settimeout(OFFER_TIME + 15)
                    request_json(conn, "prepare-upload", {"info": self.info(), "files": {fid: spec}})
                    status, reply = response(conn, expect_json=True)
                    if status == 204:
                        with self.mu:
                            job.update(state="finished", message="Receiver marked the offer complete")
                        return
                    remote = wire_string(reply.get("sessionId"))
                    files = reply.get("files")
                    if not isinstance(files, dict) or fid not in files:
                        raise ValueError("The receiver did not accept this file.")
                    token = wire_string(files[fid])
                self.check_job(job)
                if stamp(os.fstat(src.fileno())) != attrs:
                    raise ValueError("The file changed while waiting for approval. Review it again.")
                with self.connection(*args, job=job) as (conn, _):
                    route = API + "upload?" + urlencode({"sessionId": remote, "fileId": fid, "token": token})
                    conn.putrequest("POST", route)
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(attrs[2]))
                    conn.endheaders()
                    with self.mu:
                        job["message"] = "Uploading"
                    remaining = attrs[2]
                    while remaining:
                        self.check_job(job)
                        block = src.read(min(BLOCK, remaining))
                        if not block:
                            raise ValueError("Source file changed during transfer.")
                        self.check_job(job)
                        conn.send(block)
                        remaining -= len(block)
                        with self.mu:
                            job["sent"] += len(block)
                    response(conn)
                    remote = None
            with self.mu:
                job.update(state="finished", message="Receiver confirmed delivery")
        except Exception as exc:
            if remote and not self.closed.is_set() and self.unlocked():
                with contextlib.suppress(Exception):
                    with self.connection(*args) as (conn, _):
                        conn.request("POST", API + "cancel?" + urlencode({"sessionId": remote}), body=b"")
                        response(conn)
            if job["cancel"].is_set():
                msg = "Send cancelled"
            elif type(exc) in (PermissionError, ValueError):
                msg = str(exc)
            else:
                msg = "Connection or local file unavailable. Check the receiving device and try again."
            with self.mu:
                job.update(state="failed", message=msg)

    def status(self):
        with self.mu:
            offer = self.offer
            return {"running": self.server is not None,
                    "address": self.server.server_address[0] if self.server else "",
                    "port": self.server.server_port if self.server else PORT,
                    "interfaces": sorted(interfaces()), "discovering": self.discovery is not None,
                    "fingerprint": self.pin, "inbox": str(self.inbox), "received": self.receipt,
                    "peers": list(self.peers.values()),
                    "offer": {"id": offer.sid, "alias": offer.alias, "address": offer.ip,
                              "fingerprint": offer.pin, "state": offer.state, "files": list(offer.files.values()),
                              "completed": len(offer.done)} if offer else None,
                    "job": {k: self.job[k] for k in ("id", "state", "name", "size", "sent", "message")} if self.job else None}


def wire_string(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 1024:
        raise ValueError("Invalid receiver response.")
    return value


def request_json(conn, route, body):
    conn.request("POST", API + route, json.dumps(body).encode(), {"Content-Type": "application/json"})


class ReplyReader(io.RawIOBase):
    """Windows shutdown alone does not wake an SSL read waiting for approval."""
    def __init__(self, conn):
        self.sock = conn.sock
        self.check = conn.check_transfer
        self.deadline = time.monotonic() + self.sock.gettimeout()
        self.sock.settimeout(0.25)

    def readable(self):
        return True

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readinto(self, buf):
        while time.monotonic() < self.deadline:
            self.check()
            try:
                return self.sock.recv_into(buf)
            except TimeoutError:
                continue
        raise TimeoutError("Receiver timed out.")


def response(conn, expect_json=False):
    # Each request owns one pinned TLS connection. HTTPResponse handles HTTP
    # framing, while ReplyReader permits cancellation during a long offer.
    with http.client.HTTPResponse(ReplyReader(conn)) as reply:
        reply.begin()
        if reply.status not in (200, 201, 204):
            messages = {400: "Receiver refused the request.", 401: "Receiver requires a PIN. PIN mode is unsupported.",
                        403: "Receiver declined the transfer.", 409: "Receiver is busy or has a name conflict.",
                        422: "Receiver reported a checksum mismatch.", 429: "Receiver is rate limiting requests."}
            raise ValueError(messages.get(reply.status, "Unexpected response from receiver."))
        payload = reply.read(MAX_BODY + 1)
        if len(payload) > MAX_BODY:
            raise ValueError("Receiver response exceeded the size limit.")
        return reply.status, object_body(payload) if expect_json and reply.status != 204 else {}


def stop():
    """Withdraw offers, interrupt active connections and forget approval state."""
    global _current
    with _guard:
        current, _current = _current, None
        if current:
            current.close()


def dispatch(action, body, ctx):
    global _current
    if not ctx["unlocked"]():
        stop()
        raise PermissionError("Unlock the hub to use Capy Send.")
    if not isinstance(body, dict):
        raise ValueError("Expected an action object.")
    off = {"running": False, "peers": [], "port": PORT, "offer": None, "job": None}
    if action == "stop":
        stop()
        return off
    if shieldpolicy.enabled():
        stop()
        if action == "status":
            return dict(off, interfaces=[], protected=True)
        raise PermissionError("Capy Shield blocks LAN transfers.")
    if action in ("start", "connect"):
        ip, port = address(body.get("address")), port_number(body.get("port", PORT))
    try:
        with _guard:
            rt = _current
            if rt and rt.data != Path(ctx["data"]):
                raise PermissionError("A different Capy Send session is active.")
            if not rt:
                if action == "status":
                    return dict(off, interfaces=sorted(interfaces()))
                if action not in ("start", "connect"):
                    raise LookupError("Start listening or connect to a device first.")
                rt = _current = Runtime(ctx)
            if action == "start":
                rt.start(ip, port)
        if action == "connect":
            return {"peer": rt.connect(ip, port)}
        if action == "announce":
            rt.announce()
        elif action in ("accept", "decline", "cancel"):
            rt.decide(body.get("id"), action)
        elif action == "preview":
            return rt.preview(body)
        elif action == "send":
            rt.send(body)
        elif action == "cancel-send":
            with rt.mu:
                if not rt.job or rt.job["id"] != body.get("id") or rt.job["state"] != "sending":
                    raise LookupError("That send has ended.")
                rt.job["cancel"].set()
                if rt.job.get("socket"):
                    disconnect(rt.job["socket"])
        elif action not in ("status", "start"):
            raise LookupError("Unknown Capy Send action.")
        return rt.status()
    except PermissionError as exc:
        if exc.errno is not None:
            raise PermissionError("Access to the local file or network interface was denied.") from None
        raise
    except (OSError, http.client.HTTPException):
        raise ValueError("Local file or TLS connection unavailable. Check the path, address and port.") from None

