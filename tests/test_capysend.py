"""Synthetic LocalSend v2 wire fixtures. Run: venv/Scripts/python -B tests/test_capysend.py"""
import concurrent.futures
import ctypes
import contextlib
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import struct
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import capysend as send
import capysend_tls as tls

BASE = "/api/localsend/v2/"
IP = "127.0.0.1"
INFO = {"version": "2.1", "alias": "Fixture", "protocol": "https", "deviceType": "desktop",
        "fingerprint": "untrusted JSON fingerprint", "port": 53317, "download": False}


def until(fn, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for synthetic fixture")


def file(name, data, fid="file 1"):
    return {fid: {"id": fid, "fileName": name, "fileType": "application/octet-stream", "size": len(data),
                  "sha256": hashlib.sha256(data).hexdigest()}}


class PeerServer(ThreadingHTTPServer):
    """An independent stdlib HTTPS receiver. Trust only the synthetic client's leaf."""
    daemon_threads = True

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()

    def get_request(self):
        raw, addr = self.socket.accept()
        raw.settimeout(3)
        try:
            return self.tls.wrap_socket(raw, server_side=True), addr
        except BaseException:
            raw.close()
            raise


class PeerHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status=200, payload=None):
        content = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(content)

    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path == BASE + "info":
            self.answer(200, INFO)
        else:
            self.answer(404)

    def do_POST(self):
        peer = self.server
        route = urlsplit(self.path)
        peer.calls.append(route.path)
        content = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if route.path == BASE + "prepare-upload":
            offer = json.loads(content)
            peer.info = offer["info"]
            peer.files = offer["files"]
            peer.fid, = peer.files
            if getattr(peer, "hold_offer", None):
                peer.hold_offer.wait(6)
            if peer.rotate:
                peer.tls = peer.rotate
            self.answer(200, {"sessionId": "session /?", "files": {peer.fid: "token +/%"}})
        elif route.path == BASE + "upload":
            peer.query = parse_qs(route.query)
            peer.upload = content
            self.answer(peer.upload_status)
        elif route.path == BASE + "cancel":
            peer.cancel = parse_qs(route.query)
            self.answer()
        elif route.path == BASE + "register":
            peer.info = json.loads(content)
            self.answer(200, INFO)
        else:
            self.answer(404)


class CapySendTests(unittest.TestCase):
    def setUp(self):
        send.stop()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.enterContext(patch.object(send.shieldpolicy, "_STATE_PATH", self.dir / "shield.json"))
        send.shieldpolicy.set_enabled(False)
        self.open = True
        self.ctx = {"data": self.dir / "install", "cfg": {}, "unlocked": lambda: self.open}
        self.pool = concurrent.futures.ThreadPoolExecutor(4)
        self.addCleanup(self.pool.shutdown)
        self.addCleanup(send.stop)
        self.client_pem, self.client_pin, self.client = tls.identity(self.dir / "fixture-client")
        # No fixture can emit a UDP discovery packet, including on regression.
        self.addCleanup(patch.stopall)
        patch.object(send, "interfaces", return_value={}).start()
        patch.object(socket.socket, "sendto", side_effect=AssertionError("UDP forbidden in tests")).start()

    def call(self, action, **body):
        result = send.dispatch(action, body, self.ctx)
        json.dumps(result)
        return result

    def listen(self):
        with socket.socket() as reserve:
            reserve.bind((IP, 0))
            self.port = reserve.getsockname()[1]
        state = self.call("start", address=IP, port=self.port)
        self.inbox = Path(state["inbox"])
        return state

    def wire(self, route, body=None, *, client=None, chunked=False):
        conn = http.client.HTTPSConnection(IP, self.port, context=client or self.client, timeout=5)
        try:
            method = "GET" if body is None else "POST"
            if isinstance(body, dict):
                body = json.dumps(body).encode()
            conn.request(method, BASE + route, body=body, encode_chunked=chunked)
            reply = conn.getresponse()
            raw = reply.read()
            return reply.status, json.loads(raw) if raw else None
        finally:
            conn.close()

    def prepare(self, files, action="accept"):
        pending = self.pool.submit(self.wire, "prepare-upload", {"info": INFO, "files": files})
        offer = until(lambda: self.call("status")["offer"])
        self.assertEqual(offer["fingerprint"], self.client_pin)
        self.assertFalse(pending.done())
        self.call(action, id=offer["id"])
        return pending.result(5)

    def upload_url(self, session, fid="file 1"):
        return "upload?" + urlencode({"sessionId": session["sessionId"], "fileId": fid, "token": session["files"][fid]})

    def test_native_interface_table_and_off_status(self):
        rows = [
            ("192.168.20.13", 0), ("127.0.0.1", 0), ("203.0.113.1", 0),
            ("192.168.20.77", 8), ("10.30.1.2", 0),
        ]
        table = struct.pack("=I", len(rows))
        for ip, flags in rows:
            table += struct.pack("=4sI4sIIHH", socket.inet_aton(ip), 2, socket.inet_aton("255.255.255.0"), 1, 0, 0, flags)
        def fetch(dest, length, order):
            if dest is None:
                length._obj.value = len(table)
                return 122
            ctypes.memmove(dest, table, len(table))
            return 0
        adapters = send.windows_interfaces(fetch)
        self.assertEqual(adapters, {"192.168.20.13": "192.168.20.0/24", "10.30.1.2": "10.30.1.0/24"})
        with patch.object(send, "interfaces", return_value=adapters):
            self.assertEqual(self.call("status")["interfaces"], sorted(adapters))
        self.assertFalse(self.ctx["data"].exists())

    def test_discovery_between_two_instances_without_multicast_on_wire(self):
        self.listen()
        a = send._current
        b = send.Runtime(dict(self.ctx, data=self.dir / "second"))
        self.addCleanup(b.close)
        b.start(IP, 0)
        endpoints, packets = [], []

        class Datagrams:
            def __init__(self, ip, port):
                self.incoming = queue.Queue()
                self.ip = ip
                self.port = port
                endpoints.append(self)

            def sendto(self, data, destination):
                packets.append((json.loads(data), destination))
                for endpoint in endpoints:
                    if destination == ("224.0.0.167", endpoint.port):
                        endpoint.incoming.put((data, (self.ip, self.port)))

            def recvfrom(self, size):
                try:
                    return self.incoming.get(timeout=0.05)
                except queue.Empty:
                    raise TimeoutError from None

            def close(self):
                pass

        with patch.object(send, "interfaces", return_value={IP: "127.0.0.0/8"}), patch.object(send, "multicast_socket", Datagrams):
            a.announce()
            b.announce()
            with self.assertRaises(ValueError):
                a.announce()
            until(lambda: len(a.status()["peers"]) == len(b.status()["peers"]) == 1)
            self.assertEqual(a.status()["peers"][0]["fingerprint"], b.pin)
            self.assertEqual(b.status()["peers"][0]["fingerprint"], a.pin)
            for packet, endpoint in packets:
                self.assertIs(packet["announce"], True)
                self.assertEqual(endpoint, ("224.0.0.167", 53317))
            self.assertEqual({packet["port"] for packet, _ in packets}, {a.server.server_port, b.server.server_port})
            self.assertEqual(len(packets), 2)
            self.assertIsNone(a.status()["offer"])
            self.assertIsNone(b.status()["offer"])

    def test_multicast_membership_scoped_to_selected_adapter(self):
        ip = "192.168.20.13"
        with patch.object(socket, "socket") as factory:
            udp = send.multicast_socket(ip, 53317)
            self.assertIs(udp, factory.return_value)
            udp.setsockopt.assert_any_call(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                           socket.inet_aton("224.0.0.167") + socket.inet_aton(ip))
            udp.setsockopt.assert_any_call(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            udp.setsockopt.assert_any_call(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            udp.sendto.assert_not_called()
            if sys.platform == "win32":
                udp.bind.assert_called_once_with((ip, 53317))

    def test_off_lock_and_private_address_validation(self):
        with patch.object(send, "Runtime", side_effect=AssertionError("idle initialization")):
            self.assertFalse(self.call("status")["running"])
            send.stop()
            for addr in ("0.0.0.0", "example.invalid", "8.8.8.8", "::1", "224.0.0.167", "169.254.169.254"):
                with self.assertRaises(ValueError):
                    self.call("connect", address=addr)
            self.open = False
            with self.assertRaises(PermissionError):
                self.call("start", address=IP, port=12345)
        self.assertFalse(self.ctx["data"].exists())

    def test_register_receive_parallel_files_and_replay(self):
        state = self.listen()
        self.assertEqual(self.wire("info")[1]["fingerprint"], state["fingerprint"])
        self.assertEqual(self.wire("register", INFO)[0], 200)
        self.assertEqual(self.call("status")["peers"][0]["fingerprint"], self.client_pin)
        with self.assertRaises(ValueError):
            self.call("announce")
        data = bytes(range(256)) * 1001
        files = file("sample.bin", data) | file("empty.txt", b"", "empty") | file("third.txt", b"3", "three")
        status, session = self.prepare(files)
        self.assertEqual(status, 200)
        self.assertEqual(set(session), {"files", "sessionId"})
        url = self.upload_url(session)
        self.assertEqual(self.wire(url + "x", b"")[0], 403)
        result = self.pool.submit(self.wire, url, iter([data[:111], data[111:]]), chunked=True)
        self.assertEqual(self.wire(self.upload_url(session, "empty"), b"")[0], 200)
        self.assertEqual(result.result()[0], 200)
        self.assertEqual(self.wire(url, b"")[0], 409)
        self.assertEqual(self.wire(self.upload_url(session, "three"), b"3")[0], 200)
        self.assertIsNone(self.call("status")["offer"])
        self.assertEqual((self.inbox / "sample.bin").read_bytes(), data)
        self.assertEqual((self.inbox / "empty.txt").read_bytes(), b"")
        self.assertEqual(self.wire("prepare-upload", {"info": INFO, "files": files})[0], 409)
        self.assertEqual(self.wire(url, b"")[0], 409)

    def test_sender_disconnect_withdraws_unanswered_offer(self):
        self.listen()
        conn = http.client.HTTPSConnection(IP, self.port, context=self.client, timeout=3)
        try:
            offer = {"info": INFO, "files": file("withdrawn.txt", b"hello")}
            conn.request("POST", BASE + "prepare-upload", json.dumps(offer))
            until(lambda: self.call("status")["offer"])
        finally:
            conn.close()
        until(lambda: self.call("status")["offer"] is None, timeout=3)
        self.assertFalse(list(self.inbox.iterdir()))

    def test_decline_integrity_retry_and_no_replace(self):
        self.listen()
        specs = file("decline.txt", b"abc")
        self.assertEqual(self.prepare(specs, "decline")[0], 403)
        self.assertEqual(list(self.inbox.iterdir()), [])
        _, session = self.prepare(specs)
        route = self.upload_url(session)
        for data, status in ((b"aa", 400), (b"abcd", 400), (b"xyz", 422)):
            self.assertEqual(self.wire(route, data)[0], status)
            self.assertEqual(list(self.inbox.iterdir()), [])
        (self.inbox / "decline.txt").write_bytes(b"existing")
        self.assertEqual(self.wire(route, b"abc")[0], 409)
        self.assertEqual((self.inbox / "decline.txt").read_bytes(), b"existing")
        self.assertEqual(self.wire("cancel?" + urlencode({"sessionId": session["sessionId"]}), b"")[0], 200)
        self.assertIsNone(self.call("status")["offer"])

    def test_bad_offers_and_quota(self):
        self.listen()
        for bad in ("../outer.txt", "one/two", "CON.txt", "file.txt:alt", "dir\\x", "file. ", ".part"):
            self.assertEqual(self.wire("prepare-upload", {"info": INFO, "files": file(bad, b"")})[0], 400)
        duplicate = file("A.txt", b"") | file("a.txt", b"", "another")
        self.assertEqual(self.wire("prepare-upload", {"info": INFO, "files": duplicate})[0], 400)
        specs = file("ok.txt", b"ok")
        with patch.object(send, "MAX_INBOX", 1):
            self.assertEqual(self.wire("prepare-upload", {"info": INFO, "files": specs})[0], 409)
        specs["file 1"]["size"] = send.MAX_FILE + 1
        self.assertEqual(self.wire("prepare-upload", {"info": INFO, "files": specs})[0], 400)
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_cancel_partial_and_peer_certificate_binding(self):
        self.listen()
        data = b"x" * 200000
        _, session = self.prepare(file("partial.bin", data))
        route = self.upload_url(session)
        _, _, other = tls.identity(self.dir / "other")
        self.assertEqual(self.wire(route, b"x", client=other)[0], 403)
        cancel = "cancel?" + urlencode({"sessionId": session["sessionId"]})
        self.assertEqual(self.wire(cancel, b"", client=other)[0], 403)
        conn = http.client.HTTPSConnection(IP, self.port, context=self.client, timeout=3)
        self.addCleanup(conn.close)
        conn.putrequest("POST", BASE + route)
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data[:70000])
        until(lambda: list(self.inbox.glob("*.part")))
        self.assertEqual(self.wire(cancel, b"")[0], 200)
        until(lambda: not list(self.inbox.iterdir()))
        self.assertIsNone(self.call("status")["offer"])

    def test_protection_withdraws_a_pending_offer_and_stops_listener(self):
        self.listen()
        runtime = send._current
        pending = self.pool.submit(self.wire, "prepare-upload", {"info": INFO, "files": file("a.txt", b"x")})
        until(lambda: self.call("status")["offer"])
        send.shieldpolicy.set_enabled(True)
        until(runtime.closed.is_set)
        self.assertIsNone(runtime.offer)
        self.assertIsNone(runtime.server)
        with self.assertRaises((OSError, http.client.HTTPException)):
            pending.result(timeout=5)
        self.assertFalse(self.call("status")["running"])
        self.assertFalse((self.inbox / "a.txt").exists())

    def test_lock_stops_listener_with_pending_offer(self):
        state = self.listen()
        future = self.pool.submit(self.wire, "prepare-upload", {"info": INFO, "files": file("x", b"x")})
        until(lambda: self.call("status")["offer"])
        self.open = False
        until(lambda: send._current is None)
        with contextlib.suppress(OSError, http.client.HTTPException):
            future.result(3)
        self.open = True
        self.assertFalse(self.call("status")["running"])
        self.assertFalse(list(self.inbox.iterdir()))
        next_state = self.listen()
        self.assertEqual(next_state["fingerprint"], state["fingerprint"])
        self.assertIsNone(next_state["offer"])

    def receiver(self):
        own, self.own_pin, _ = tls.identity(self.ctx["data"] / "capysend")
        def context(path):
            server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_tls.load_cert_chain(path)
            server_tls.verify_mode = ssl.CERT_REQUIRED
            server_tls.load_verify_locations(cadata=own.read_text().split("-----BEGIN PRIVATE KEY-----")[0])
            return server_tls
        server = PeerServer((IP, 0), PeerHandler)
        server.tls = context(self.client_pem)
        server.rotate = None
        server.upload_status = 200
        server.calls = []
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, context

    def review(self, server):
        peer = self.call("connect", address=IP, port=server.server_address[1])["peer"]
        self.assertEqual(peer["fingerprint"], self.client_pin)
        path = self.dir / "wire sample.bin"
        data = b"synthetic fixture bytes\x00" * 6001
        path.write_bytes(data)
        review = self.call("preview", peer=peer["key"], path=str(path))
        self.assertEqual(review["size"], len(data))
        return review["selection"], data

    def run_send(self, selection):
        self.call("send", selection=selection, confirmed=True)
        def finished():
            job = self.call("status")["job"]
            return job if job["state"] != "sending" else None
        return until(finished)

    def test_outbound_real_tls_wire(self):
        server, _ = self.receiver()
        selection, data = self.review(server)
        self.assertFalse(self.call("status")["running"])
        self.assertEqual(server.calls, [BASE + "info"])
        with self.assertRaises(PermissionError):
            self.call("send", selection=selection)
        job = self.run_send(selection)
        self.assertEqual(job["state"], "finished", job)
        self.assertEqual(server.upload, data)
        self.assertEqual(server.info["fingerprint"], self.own_pin)
        self.assertEqual(server.files[server.fid], {"id": server.fid, "fileName": "wire sample.bin",
                          "size": len(data), "fileType": "application/octet-stream"})
        self.assertEqual(server.query, {"sessionId": ["session /?"], "fileId": [server.fid], "token": ["token +/%"]})
        with self.assertRaises(PermissionError):
            self.call("send", selection=selection, confirmed=True)

    def test_certificate_change_before_upload(self):
        server, context = self.receiver()
        selection, _ = self.review(server)
        other, _, _ = tls.identity(self.dir / "replacement")
        server.rotate = context(other)
        job = self.run_send(selection)
        self.assertEqual(job["state"], "failed")
        self.assertIn("fingerprint", job["message"])
        self.assertNotIn(BASE + "upload", server.calls)

    def test_cancel_outbound_pending_offer(self):
        server, _ = self.receiver()
        server.hold_offer = threading.Event()
        self.addCleanup(server.hold_offer.set)
        selection, _ = self.review(server)
        self.call("send", selection=selection, confirmed=True)
        until(lambda: hasattr(server, "files"))
        job = self.call("status")["job"]
        self.call("cancel-send", id=job["id"])
        until(lambda: self.call("status")["job"]["state"] != "sending", timeout=3)
        self.assertEqual(self.call("status")["job"]["message"], "Send cancelled")
        self.assertNotIn(BASE + "upload", server.calls)

    def test_registered_pin_and_client_certificate_required(self):
        self.listen()
        self.wire("register", INFO)
        _, _, other = tls.identity(self.dir / "new-peer")
        self.assertEqual(self.wire("prepare-upload", {"info": INFO, "files": file("a.txt", b"a")}, client=other)[0], 403)
        anonymous = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        anonymous.check_hostname = False
        anonymous.verify_mode = ssl.CERT_NONE
        with self.assertRaises((OSError, http.client.HTTPException)):
            self.wire("info", client=anonymous)
        self.assertIsNone(self.call("status")["offer"])

    def test_failed_upload_sends_pinned_cancel(self):
        self.listen()
        server, _ = self.receiver()
        server.upload_status = 409
        selection, _ = self.review(server)
        self.assertEqual(server.calls, [BASE + "register"])
        job = self.run_send(selection)
        self.assertEqual(job["state"], "failed")
        self.assertEqual(server.cancel, {"sessionId": ["session /?"]})

    def test_changed_source_requires_new_review(self):
        server, _ = self.receiver()
        selection, _ = self.review(server)
        (self.dir / "wire sample.bin").write_bytes(b"changed")
        self.assertEqual(self.run_send(selection)["state"], "failed")
        self.assertEqual(server.calls, [BASE + "info"])


if __name__ == "__main__":
    unittest.main()

