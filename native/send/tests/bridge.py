"""Run against an explicitly built DLL, without staging it or accessing an installed inbox."""
from contextlib import ExitStack
import ctypes
import hashlib
import os
from pathlib import Path
import socket
import sys
import time
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]
import capysend as send
import nativesend
import test_capysend as wire


class Parity(unittest.TestCase):
    def test_addresses_ports_and_streams(self):
        api = nativesend._installed()
        self.assertIsNotNone(api)
        cases = ["127.0.0.1", "127.0.0.255", "172.15.0.1", "192.168.0.0", "127.0.00.1", "::1", "localhost", None]
        ports = ["1", "00001", "0", "65536", 65535, True, "１", "+1", 5.3]
        def outcome(fn, arg):
            try:
                return fn(arg)
            except ValueError as exc:
                return str(exc)
        def outputs():
            return [outcome(send.address,v) for v in cases], [outcome(send.port_number,v) for v in ports]
        actual = outputs()
        with patch.object(nativesend,"_installed",return_value=None):
            self.assertEqual(actual,outputs())

        digest = hashlib.sha256(b"a\0b").hexdigest()
        for backend in (None,api):
            with patch.object(nativesend,"_installed",return_value=backend):
                for size,blocks,expected in [(3,[b"a",b"\0b"],0),(3,[b"abc"],422),(3,[b"a"],400),(3,[b"a\0b!"],400)]:
                    with nativesend.stream(size,digest) as verifier:
                        for block in blocks:
                            code = verifier.update(block)
                            if code: break
                        self.assertEqual(code or verifier.finish(),expected)

    def test_windows_unicode_and_existing_exclusion(self):
        api = nativesend._installed()
        out = ctypes.create_string_buffer(4096)
        def compare(name):
            try:
                expected = unicodedata.normalize("NFC",send.safe_name(name)).casefold()
            except ValueError:
                expected = None
            raw = name.encode("utf-8")
            count = api.name_key(raw,len(raw),out,len(out))
            actual = out.raw[:count].decode("utf-8") if count>0 else None
            self.assertEqual(actual,expected,ascii(name))
        for name in ["CONIN$.txt", "conın$.txt", "COM².txt", "COM0", "NUL .foo", ".cache", " Crème",
                     "a"*200, "é"*101, "dir\\one", "1\u0315\u0300.txt", "Ω.txt", "ﬀ", "각", "각", "ß",
                     "Σςσ", "և", "क़", "A\u0301\u0327", "a\u200db"]:
            compare(name)
        prev = None
        for cp in range(0x110000):
            if 0xd800 <= cp <= 0xdfff:
                continue
            ch = chr(cp)
            excluded = unicodedata.category(ch).startswith("C")
            if prev != excluded or unicodedata.decomposition(ch) or ch.casefold() != ch or unicodedata.combining(ch):
                compare("a"+ch+"\u0301.txt")
            prev = excluded
        def fixture_exclusion(_name):
            raise ValueError("synthetic custom exclusion")
        with patch.object(send,"safe_name",side_effect=fixture_exclusion):
            with self.assertRaisesRegex(ValueError,"custom exclusion"):
                send.file_specs(wire.file("valid.txt",b""))

    def test_absent_dll_and_invalid_staged_dll(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            empty = Path(folder)/"missing.dll"
            with patch.object(nativesend,"_DLL",empty):
                self.assertIsNone(nativesend._installed())
                self.assertEqual(send.port_number("00080"),80)
                empty.write_bytes(b"fixture")
                with self.assertRaises(OSError):
                    send.port_number("80")


class Receive(wire.CapySendTests):
    def test_chunked_unicode_file_zero_length_and_replay(self):
        self.listen()
        filename = "Crème 🦫.bin"
        data = bytes(range(251))*701
        files = wire.file(filename,data,"payload") | wire.file("empty.txt",b"","empty")
        del files["empty"]["sha256"]
        code, ticket = self.prepare(files)
        self.assertEqual(code,200)
        route = self.upload_url(ticket,"payload")
        parts = iter((data[:31],data[31:90000],data[90000:]))
        self.assertEqual(self.wire(route,parts,chunked=True)[0],200)
        # A replay is rejected from its headers. An empty body lets the client read that response.
        self.assertEqual(self.wire(route,b"")[0],409)
        self.assertEqual(self.wire(self.upload_url(ticket,"empty"),b"")[0],200)
        self.assertEqual((self.inbox/filename).read_bytes(),data)
        self.assertEqual((self.inbox/"empty.txt").read_bytes(),b"")
        self.assertFalse(list(self.inbox.glob("*.part")))
        self.assertIsNone(self.call("status")["offer"])

    def test_expiry_before_sweep_and_before_publish(self):
        with patch.object(send.Runtime,"watch",return_value=None):
            self.listen()
        files = wire.file("expire.txt",b"abc")
        _, ticket = self.prepare(files)
        runtime = send._current
        with runtime.mu:
            runtime.offer.expires = time.monotonic()
        self.assertEqual(self.wire(self.upload_url(ticket),b"abc")[0],409)
        self.assertFalse(list(self.inbox.iterdir()))

        self.prepare(files)
        offer = runtime.offer
        def blocks():
            yield b"abc"
            offer.expires = time.monotonic()
        with self.assertRaises(send.WireError) as rejected:
            runtime.receive(offer,"file 1",blocks())
        self.assertEqual(rejected.exception.status,409)
        self.assertFalse(list(self.inbox.iterdir()))


def main():
    dll = Path(sys.argv[1]).resolve(strict=True)
    if os.name != "nt":
        raise SystemExit("The typed Win32 fixture requires Windows.")
    with ExitStack() as stack:
        stack.enter_context(patch.object(nativesend,"_DLL",dll))
        api = nativesend._installed()
        connect = socket.socket.connect
        lookup = socket.getaddrinfo
        def local(sock,endpoint):
            if not isinstance(endpoint,tuple) or endpoint[0]!="127.0.0.1":
                raise AssertionError("Only numeric fixture loopback is permitted.")
            return connect(sock,endpoint)
        def numeric(host,port,family=0,type=0,proto=0,flags=0):
            if host!="127.0.0.1":
                raise AssertionError("Fixture lookup must use 127.0.0.1.")
            return lookup(host,port,family,type,proto,flags|socket.AI_NUMERICHOST)
        stack.enter_context(patch.object(socket.socket,"connect",local))
        stack.enter_context(patch.object(socket,"getaddrinfo",numeric))
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Parity)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful():
            return 1
        for backend in (api,None):
            suite = unittest.TestSuite(wire.CapySendTests(name) for name in (
                "test_decline_integrity_retry_and_no_replace","test_bad_offers_and_quota",
                "test_cancel_partial_and_peer_certificate_binding","test_sender_disconnect_withdraws_unanswered_offer",
            ))
            suite.addTest(Receive("test_expiry_before_sweep_and_before_publish"))
            suite.addTest(Receive("test_chunked_unicode_file_zero_length_and_replay"))
            with ExitStack() as checks:
                checks.enter_context(patch.object(nativesend,"_installed",return_value=backend))
                if backend is not None:
                    peer_results = set()
                    original = api.same_peer
                    def observe(expected, n, actual, m):
                        result = original(expected,n,actual,m)
                        peer_results.add(result)
                        return result
                    checks.enter_context(patch.object(api,"same_peer",side_effect=observe))
                    finish = checks.enter_context(patch.object(api,"finish",wraps=api.finish))
                result = unittest.TextTestRunner(verbosity=2).run(suite)
                if not result.wasSuccessful():
                    return 1
                if backend is not None and (peer_results != {0,1} or not finish.call_count):
                    raise AssertionError("Native receive must observe both matching and changed peer leaves.")
    return 0


if __name__=="__main__":
    sys.exit(main())
