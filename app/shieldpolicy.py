"""Capy's persisted privacy preference and Python network dispatch guards.

The audit hook covers participating CPython clients. Browsers, child processes,
native libraries and OS file providers require checks at their own handoffs.
"""
import contextlib
import ctypes
import http.client
import ipaddress
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import socket
import ssl
import stat
import sys
import tempfile
import threading
import time

# A fixture may substitute a temporary Path. Resolve the installation for this
# process at use time, including subprocesses with an isolated LOCALAPPDATA.
if "_STATE_PATH" not in globals():
    _STATE_PATH = None
_PROVIDERS = frozenset({
    "api.anthropic.com", "api.openai.com", "api.x.ai", "generativelanguage.googleapis.com",
})
_BLOCKED = "Capy Shield blocks this outbound operation."
class _Guard:
    def __init__(self, module):
        self.module = module
        self.local = threading.local()
        self.install_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.installed = False
        self.started = time.time()
        self.allowed = {}  # (host, port, reason) -> entry: the privacy dashboard's list of allowed web requests
        self.allowed_lock = threading.Lock()

    def dispatch(self, event, args):
        self.module._audit(event, args)


# sys.addaudithook is permanent. Top-level imports, package imports and module
# reloads must share both the callback and the grant active on this thread.
_guard = sys.__dict__.setdefault("_myrecall_shield_guard_v1", _Guard(sys.modules[__name__]))
for _name, _make in (("started", time.time), ("allowed", dict), ("allowed_lock", threading.Lock)):
    if not hasattr(_guard, _name):  # a guard made by an older copy of this module in the same interpreter
        setattr(_guard, _name, _make())
_local = _guard.local


def _state_path():
    return _guard.module._STATE_PATH or Path(
        os.environ.get("MYRECALL_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "MyRecall"
    ) / "data" / "shield-policy.json"


def install():
    """Install once per interpreter, before starting network clients or helpers."""
    if _guard.installed:
        return
    with _guard.install_lock:
        if not _guard.installed:
            sys.addaudithook(_guard.dispatch)
            _local.observed = False
            sys.audit("myrecall.shield.probe")
            if not _local.observed:
                raise RuntimeError("Capy Shield could not install its network guard.")
            _guard.installed = True


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate policy fields.")
    return result


def _state():
    try:
        path = _state_path()
        with path.open("rb") as stream:
            data = stream.read(257)
        if len(data) <= 256:
            value = json.loads(data, object_pairs_hook=_unique_keys)
            if (type(value) is dict and set(value) == {"enabled", "revision"}
                    and type(value["enabled"]) is bool and type(value["revision"]) is str
                    and re.fullmatch("[0-9a-f]{32}", value["revision"])):
                return value["enabled"], value["revision"]
    except FileNotFoundError:
        try:
            if not path.is_symlink():
                return True, "default"
        except OSError:
            pass
    except (OSError, ValueError, KeyError, RecursionError):
        pass
    return True, "invalid"


def status():
    try:
        install()
    except (OSError, RuntimeError):
        return {"enabled": True, "healthy": False}
    on, version = _state()
    return {"enabled": on, "healthy": version != "invalid"}


def enabled():
    return status()["enabled"]


def revision():
    return _state()[1]


def set_enabled(enabled: bool):
    if type(enabled) is not bool:
        raise ValueError("Shield protection requires a boolean.")
    install()
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Lock a stable sibling, never the file that is replaced. Closing the
    # descriptor releases the Windows byte-range lock even on process exit.
    with _guard.write_lock, path.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:  # macOS / Linux: an advisory lock, released the same way when the descriptor closes
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        _write_state(path, enabled)
        return status()


def _write_state(path, enabled):
    # A unique sibling file permits independent writers. Readers see one whole
    # generation even when several hub processes save at the same time.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".shield-", delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(json.dumps({"enabled": enabled, "revision": secrets.token_hex(16)}).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:
                # A concurrent Windows reader may briefly deny delete sharing.
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 5:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def require_unprotected(expected_revision=None):
    install()
    on, current = _state()
    if on or (expected_revision is not None and current != expected_revision):
        raise PermissionError(_BLOCKED)
    return current


@contextlib.contextmanager
def unprotected_operation(check=None):
    """Recheck the preference at DNS, connect and HTTP writes, including local proxies."""
    version = require_unprotected()
    previous = getattr(_local, "off_only", ())
    checks = previous + ((version, check),)
    if check is not None:
        check()
    _local.off_only = checks
    try:
        yield
    finally:
        _local.off_only = previous


def require_local_path(value):
    """Reject network drives, device names and reparse points before following them.

    Missing leaf components are allowed for local destinations. OS sync of an
    ordinary file after an authorized write is outside the Python boundary.
    """
    if not enabled():
        return
    require_local_storage_path(value)


def require_local_storage_path(value):
    """Require local, non-reparse storage independently of Shield's current setting."""
    if sys.platform != "win32":
        return _require_local_posix(value)
    path = Path(value).absolute()
    if (".." in path.parts or not re.fullmatch("[A-Za-z]:", path.drive)
            or any(":" in part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                   for part in path.parts[1:])
            or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3, 6)):
        raise PermissionError("Capy Shield requires a local drive.")
    for parent in reversed((path, *path.parents)):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            break
        # Includes junctions, cloud recall placeholders and offline files.
        if stat.S_ISLNK(info.st_mode) or info.st_file_attributes & (0x400 | 0x400000 | 0x40000 | 0x1000):
            raise PermissionError("Capy Shield requires locally stored files without links.")


def _local_devices():
    """The volumes Capy treats as this Mac's (or PC's) own disk: the system volume and the one holding home."""
    devices = set()
    for anchor in ("/", Path.home()):
        try:
            devices.add(os.stat(anchor).st_dev)
        except OSError:
            pass
    return devices


def _require_local_posix(value):
    """macOS / Linux: the same promise as on Windows. No '..', no symlinks on the way, no network shares or external
    volumes (only the system volume and the home volume count as local), and no iCloud placeholders (SF_DATALESS)."""
    path = Path(value).absolute()
    if ".." in path.parts:
        raise PermissionError("Capy Shield requires a local drive.")
    devices = _local_devices()
    for parent in reversed((path, *path.parents)):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_flags", 0) & 0x40000000:  # SF_DATALESS
            raise PermissionError("Capy Shield requires locally stored files without links.")
        if info.st_dev not in devices and parent != Path(parent.anchor):
            raise PermissionError("Capy Shield requires a local drive.")


def _numeric(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _loopback(host):
    return host in ("127.0.0.1", "::1", b"127.0.0.1", b"::1")


def _peer(sock):
    try:
        address = sock.getpeername()
        if (isinstance(address, tuple) and len(address) in (2, 4)
                and type(address[0]) is str and type(address[1]) is int and 0 < address[1] <= 65535):
            return address[:2]
    except Exception:
        pass  # a closed socket or unsupported transport has no verifiable peer
    return None


def _public(host):
    ip = _numeric(host)
    return ip is not None and ip.is_global and not ip.is_multicast and not ip.is_reserved and not (
        isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))


class _Provider:
    purpose = "Cloud model request you approved"

    def __init__(self, conn, check):
        self.conn = conn
        self.check = check
        self.resolving = False
        self.connecting = None
        self.peer = None

    def allow_write(self, data):
        # Provider preview grants validate the prepared payload in their own transport.
        return True

    def connect(self, endpoint, timeout, source_address):
        if endpoint != (self.conn.host, 443) or source_address or self.peer is not None:
            raise PermissionError(_BLOCKED)
        self.check()
        self.resolving = True
        try:
            rows = socket.getaddrinfo(*endpoint, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        finally:
            self.resolving = False
        if not rows or any(not _public(row[4][0]) or row[4][1] != 443 for row in rows):
            raise PermissionError("The provider resolved to an ineligible network address.")
        # Use the verified answer directly. The HTTPS layer retains the original
        # hostname for SNI and certificate verification.
        last_error = None
        for family, kind, proto, _, target in rows:
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(timeout)
                self.check()
                self.connecting = (sock, target)
                sock.connect(target)
                self.peer = target[:2]
                return sock
            except OSError as exc:
                sock.close()
                if isinstance(exc, PermissionError):
                    raise
                last_error = exc
            except BaseException:
                sock.close()
                raise
            finally:
                self.connecting = None
        raise last_error


@contextlib.contextmanager
def approved_provider(conn, check):
    """One confirmed public payload on a fresh, direct, verified TLS connection.

    The provider caller owns fixed path/body, user grant, expiry and one-shot
    consumption. check() raises if that grant has ceased to be valid.
    """
    install()
    if (type(conn) is not http.client.HTTPSConnection or conn.host not in _PROVIDERS
            or conn.port != 443 or conn.sock is not None or conn._tunnel_host
            or not conn._context.check_hostname or conn._context.verify_mode != ssl.CERT_REQUIRED
            or getattr(_local, "provider", None) or getattr(_local, "off_only", False)):
        raise PermissionError(_BLOCKED)
    def validate():
        if not status()["healthy"]:
            raise PermissionError(_BLOCKED)
        check()
    validate()
    with _pinned_connection(_Provider(conn, validate)):
        yield


@contextlib.contextmanager
def _pinned_connection(grant):
    conn = grant.conn
    original = conn._create_connection
    conn._create_connection = grant.connect
    _local.provider = grant
    try:
        yield
    finally:
        _local.provider = None
        conn._create_connection = original
        conn.close()


# Sports scores have a separate, single-write GET grant. ESPN is never
# a destination for the provider-preview exception.
_SCORE_HOST = "site.api.espn.com"
_SCORE_SPORTS = {"nhl": "hockey", "nba": "basketball", "nfl": "football", "mlb": "baseball", "wnba": "basketball"}
# Group 80 is FBS football; group 50 is Division I basketball. The bound applies to each day.
_EXTRA_LIVE_SCORES = {
    "ncaaf": ("football", "college-football", "&groups=80&limit=100"),
    "ncaam": ("basketball", "mens-college-basketball", "&groups=50&limit=100"),
    "ncaaw": ("basketball", "womens-college-basketball", "&groups=50&limit=100"),
    "mls": ("soccer", "usa.1", "&limit=100"),
}
_SCORE_HEADERS = (("Host", _SCORE_HOST), ("Accept", "application/json"), ("Accept-Encoding", "identity"),
                  ("User-Agent", "Capy-Scoreboard/1"), ("Connection", "close"))
_MAX_SCORE_RESPONSE = 4 * 1024 * 1024


def _score_path(league, day, *, live=False):
    if live and league in _EXTRA_LIVE_SCORES:
        sport, slug, query = _EXTRA_LIVE_SCORES[league]
    else:
        sport, slug, query = _SCORE_SPORTS[league], league, ""
    return f"/apis/site/v2/sports/{sport}/{slug}/scoreboard?dates={day:%Y%m%d}{query}"


class _ScoreboardGet(_Provider):
    purpose = "Sports scores"

    def __init__(self, conn, check, path, headers):
        super().__init__(conn, check)
        header_block = "".join(f"{k}: {v}\r\n" for k, v in headers)
        self.wire = f"GET {path} HTTP/1.1\r\n{header_block}\r\n".encode("ascii")

    def allow_write(self, data):
        if type(data) is not bytes or data != self.wire:
            return False
        self.wire = None  # one header block, no body, replay or second request
        return True


def _fetch_scoreboard(league, day, attempt, stop):
    """Issue one server-built request for a current scheduled subscription claim."""
    import scorefeed
    return _get_scoreboard(league, day, stop, lambda: scorefeed._require_dispatch(league, day, attempt))


def _fetch_live_scoreboard(league, day, stop):
    """Issue one server-built GET for an explicit live score question."""
    import scorefeed
    return _get_scoreboard(league, day, stop, max_days_back=scorefeed.HISTORICAL_DAYS + 1, live=True)


def _get_scoreboard(league, day, stop, check_dispatch=None, *, max_days_back=2, live=False):
    from datetime import date
    install()
    if type(league) is not str or (league not in _SCORE_SPORTS and (not live or league not in _EXTRA_LIVE_SCORES)):
        raise ValueError("Unknown scoreboard league.")
    today = date.today()
    if type(day) is not date or not -max_days_back <= (day - today).days <= 2:
        raise ValueError("Invalid scoreboard date.")
    path = _score_path(league, day, live=live)

    def check():
        if (stop.is_set() or date.today() != today or not status()["healthy"]
                or getattr(_local, "off_only", ())):
            raise PermissionError(_BLOCKED)
        if check_dispatch is not None:
            check_dispatch()

    check()
    if getattr(_local, "provider", None):
        raise PermissionError(_BLOCKED)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_default_certs()
    conn = http.client.HTTPSConnection(_SCORE_HOST, 443, timeout=10 if check_dispatch else 6, context=tls)
    headers = _SCORE_HEADERS if check_dispatch is not None else _SCORE_HEADERS + (("Cache-Control", "no-cache"),)
    with _pinned_connection(_ScoreboardGet(conn, check, path, headers)):
        conn.connect()
        conn.auto_open = False
        conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
        for name, value in headers:
            conn.putheader(name, value)
        conn.endheaders()
        with conn.getresponse() as response:
            if (response.status != 200
                    or response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json"
                    or response.getheader("Content-Encoding", "identity").lower() != "identity"):
                raise ValueError("The scoreboard source did not return JSON.")
            length = response.getheader("Content-Length")
            if length is not None and (not re.fullmatch("[0-9]{1,9}", length) or int(length) > _MAX_SCORE_RESPONSE):
                raise ValueError("Invalid scoreboard response size.")
            deadline = time.monotonic() + 15
            raw = bytearray()
            while len(raw) <= _MAX_SCORE_RESPONSE:
                if stop.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError("Scoreboard reading stopped.")
                chunk = response.read1(min(65536, _MAX_SCORE_RESPONSE + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > _MAX_SCORE_RESPONSE or (length is not None and len(raw) != int(length)):
                raise ValueError("Invalid scoreboard response size.")
    return bytes(raw)


_NETWORK_EVENTS = frozenset({
    "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
    "socket.connect", "socket.sendto", "socket.sendmsg", "http.client.connect", "http.client.send",
    "urllib.Request",
})


def _audit(event, args):
    if event == "myrecall.shield.probe":
        _local.observed = True
        return
    if event not in _NETWORK_EVENTS:
        return
    grant = getattr(_local, "provider", None)
    if grant:
        grant.check()
        if event == "http.client.connect" and args == (grant.conn, grant.conn.host, 443):
            return
        if event == "socket.getaddrinfo" and grant.resolving and args[:2] == (grant.conn.host, 443):
            return
        if event == "socket.connect" and args == grant.connecting:
            _record_allowed(grant.conn.host, args[1][1] if isinstance(args[1], tuple) else 443, grant.purpose)
            return
        if event == "http.client.send" and args[0] is grant.conn and grant.peer is not None:
            if _peer(grant.conn.sock) == grant.peer and grant.allow_write(args[1]):
                return
        raise PermissionError(_BLOCKED)

    checks = getattr(_local, "off_only", ())
    for version, check in checks:
        if check is not None:
            check()
    on, current = _state()
    if any(version != current for version, _ in checks):
        raise PermissionError(_BLOCKED)
    if not on:
        _note_unprotected(event, args)
        return
    if checks:
        raise PermissionError(_BLOCKED)

    if event == "urllib.Request":
        from urllib.parse import urlsplit
        url = urlsplit(args[0])
        if url.scheme == "http" and _loopback(url.hostname) and url.username is None and url.password is None:
            return
    elif event.startswith("http.client."):
        conn = args[0]
        # Absolute-form request lines are an HTTP proxy handoff, including
        # when that proxy happens to listen on the local machine.
        if event == "http.client.send" and isinstance(args[1], (bytes, bytearray, memoryview)):
            if re.match(rb"(?:CONNECT |[A-Z]+ https?://)", bytes(args[1][:64]), re.I):
                raise PermissionError(_BLOCKED)
        if _loopback(conn.host) and not conn._tunnel_host:
            if event == "http.client.connect" or _peer(conn.sock) == (conn.host, conn.port):
                return
    else:
        addr = args[-1] if event in ("socket.connect", "socket.sendto", "socket.sendmsg") else args[0]
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if _loopback(host):
            return
        if event == "socket.connect" and _own_control_socket(args[0], addr):
            return
    raise PermissionError(_BLOCKED)


# --------------------------------------------------------------------------- allowed-request log
# What the privacy dashboard lists: every connection beyond this computer that the guard let through, since the
# service started. Host names and ports only, never paths, queries or bodies. Repeats within ten minutes merge into
# one row with a count. In memory only; nothing is written to disk.
_ALLOWED_LIMIT = 300
_MERGE_SECONDS = 600
SHIELD_OFF = "Shield was off"


def _record_allowed(host, port, reason):
    try:
        host = str(host or "").strip().lower()[:253]
        if not host or _loopback(host):
            return
        port = int(port) if isinstance(port, int) else None
        now = time.time()
        key = (host, port, reason)
        with _guard.allowed_lock:
            entry = _guard.allowed.get(key)
            if entry and now - entry["last"] < _MERGE_SECONDS:
                entry["last"] = now
                entry["count"] += 1
                _guard.allowed[key] = _guard.allowed.pop(key)  # most recent last
                return
            _guard.allowed.pop(key, None)
            _guard.allowed[key] = {"host": host, "port": port, "reason": reason, "first": now, "last": now, "count": 1}
            while len(_guard.allowed) > _ALLOWED_LIMIT:
                _guard.allowed.pop(next(iter(_guard.allowed)))
    except Exception:  # the log must never break a request
        pass


def _note_unprotected(event, args):
    """With Shield off, remember the name looked up or connected to, and log the connection once it is made."""
    try:
        if event in ("socket.getaddrinfo", "socket.gethostbyname"):
            host = args[0]
            if isinstance(host, bytes):
                host = host.decode("idna", "replace")
            if isinstance(host, str) and host and not _loopback(host):
                _local.lookup = (host, time.monotonic())
        elif event == "http.client.connect":
            conn = args[0]
            target = conn._tunnel_host or args[1]
            if not _loopback(target):
                _local.lookup = (target, time.monotonic())
        elif event == "socket.connect":
            addr = args[1]
            if not (isinstance(addr, tuple) and addr) or _loopback(addr[0]):
                return
            host = addr[0]
            lookup = getattr(_local, "lookup", None)
            if lookup and time.monotonic() - lookup[1] < 60:
                host = lookup[0]
            _local.lookup = None
            _record_allowed(host, addr[1] if len(addr) > 1 else None, SHIELD_OFF)
    except Exception:
        pass


def allowed_requests():
    """Newest first: [{host, port, reason, first, last, count}], and when the list starts."""
    with _guard.allowed_lock:
        rows = [dict(entry) for entry in _guard.allowed.values()]
    rows.reverse()
    return {"since": _guard.started, "requests": rows, "limit": _ALLOWED_LIMIT}


def _own_control_socket(sock, addr):
    """The Mac menu-bar app's control socket (data/overlay.sock, owner-only; app/hubmac.py): a local Unix socket in
    Capy's own data folder, through which the server shows the hub and offers meeting notes. Nothing else."""
    family = getattr(socket, "AF_UNIX", None)
    if family is None or getattr(sock, "family", None) != family or type(addr) is not str:
        return False
    return addr == str(_state_path().parent / "overlay.sock")



# A second import after a package/fixture has removed the normal module cache
# entry must return the same policy object used by the irreversible audit hook.
sys.modules[__name__] = _guard.module
