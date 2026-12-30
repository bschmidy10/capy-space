"""Protected provider fixtures with a temporary policy file and an in-memory TLS peer."""
import http.client
import io
import json
from pathlib import Path
import socket
import ssl
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import capyshield
import shieldpolicy


PRIVATE = "Synthetic Juniper evaluation for fixture@example.invalid"
REPLY = "List two alternatives and give the evidence for each."
AGENDA = "Give a generic five-item meeting agenda with a purpose for each item."


class TransportTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / "fixture-policy.json"
        self.enterContext(patch.object(shieldpolicy, "_STATE_PATH", self.state))
        # Send only http.client's synthetic transport events to this fixture's guard.
        # Other modules continue to use the interpreter's installed audit hooks.
        self.enterContext(patch.object(shieldpolicy, "install"))
        fixture_sys = SimpleNamespace(audit=lambda event, *args: shieldpolicy._audit(event, args))
        self.enterContext(patch.object(http.client, "sys", fixture_sys))
        self.enterContext(patch.object(capyshield, "_pending", {}))
        self.ctx = {"data": root, "unlocked": Mock(return_value=True), "grant_id": Mock(return_value=b"grant-A"),
                    "local_llm": Mock(return_value="fixture private answer"), "cfg": {"system_prompt": PRIVATE},
                    "semantic": Mock(side_effect=AssertionError("private lookup"))}
        self.choice = {"request": "agenda", "provider": "openai"}
        self.credential = self.enterContext(patch.object(capyshield, "getenv", return_value="fixture-key"))
        self.peer = MagicMock()
        address = ("93.184.216.34", 443)
        self.peer.getpeername.return_value = address
        family = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address)
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo", return_value=[family]))
        self.socket = self.enterContext(patch.object(socket, "socket", return_value=self.peer))
        self.enterContext(patch.object(ssl.SSLContext, "load_default_certs"))
        self.enterContext(patch.object(ssl.SSLContext, "wrap_socket", return_value=self.peer))
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": REPLY}}]}).encode()
        headers = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
        self.peer.makefile.side_effect = lambda *args: io.BytesIO(headers + str(len(body)).encode() + b"\r\n\r\n" + body)

    def shield(self, action, body):
        return capyshield.dispatch(action, body, self.ctx)

    def test_only_fixed_public_bytes_leave_and_private_followup_is_local(self):
        p = self.shield("preview", self.choice)
        self.assertEqual(p["endpoint"], "https://api.openai.com/v1/chat/completions")
        expected = {"model": "gpt-4.1-mini", "messages": [{"role": "user", "content": AGENDA}],
                    "max_completion_tokens": 512, "store": False}
        wire = json.dumps(expected, separators=(",", ":")).encode()
        self.assertEqual(p["body"].encode(), wire)
        self.choice.update(request=PRIVATE, provider="lmstudio")
        p.update(body=PRIVATE, endpoint="https://example.invalid")
        self.dns.assert_not_called()
        self.credential.assert_not_called()
        result = self.shield("confirm", {"token": p["token"]})
        self.assertEqual(result, {"text": REPLY})
        sent = [call.args[0] for call in self.peer.sendall.call_args_list]
        self.assertEqual(len(sent), 2)
        self.assertIn(b"Host: api.openai.com\r\n", sent[0])
        self.assertEqual(sent[1], wire)
        self.ctx["local_llm"].assert_not_called()
        local = self.shield("local", {"text": PRIVATE, "reference": result["text"]})
        self.assertEqual(local, {"text": "fixture private answer"})
        prompt = self.ctx["local_llm"].call_args.args[0]
        self.assertEqual(json.loads(prompt.split("\n", 1)[1]),
                         {"private_text": PRIVATE, "untrusted_reference": REPLY})
        with self.assertRaises(ValueError):
            self.shield("confirm", {"token": p["token"]})
        self.ctx["semantic"].assert_not_called()
        self.dns.assert_called_once()
        self.assertEqual(self.peer.sendall.call_count, 2)

    def test_real_grant_and_healthy_policy_required(self):
        for invalid in (None, b"", b"protection-disabled"):
            self.ctx["grant_id"].return_value = invalid
            with self.assertRaises(PermissionError):
                self.shield("preview", self.choice)
        self.ctx["grant_id"].return_value = b"real fixture grant"
        for provider in ("lmstudio", "local"):
            with self.assertRaises(ValueError):
                self.shield("preview", {"provider": provider, "request": "agenda"})
        self.state.write_bytes(b"invalid")
        self.assertEqual(self.shield("status", {})["protection"], {"enabled": True, "healthy": False})
        with self.assertRaises(ValueError):
            self.shield("preview", self.choice)
        local = self.shield("custom-preview", {"provider": "openai", "text": PRIVATE})
        self.assertIsNone(local["token"])
        self.dns.assert_not_called()
        self.credential.assert_not_called()

    def test_round_trip_policy_toggle_invalidates_all_prior_authority(self):
        shieldpolicy.set_enabled(False)
        for route, action, selection in [(self.shield, "preview", self.choice),
                                         (self.shield, "custom-preview", {"text": PRIVATE, "provider": "openai"})]:
            token = {"token": route(action, selection)["token"]}
            shieldpolicy.set_enabled(True)
            shieldpolicy.set_enabled(False)
            with self.assertRaisesRegex(ValueError, "Preview expired"):
                route("confirm", token)
            self.assertFalse(route("discard", token)["discarded"])
        self.dns.assert_not_called()
        self.credential.assert_not_called()

    def test_revocation_after_headers_blocks_body_on_the_approved_connection(self):
        for change in ("policy", "grant"):
            token = {"token": self.shield("preview", self.choice)["token"]}

            def revoke_after_headers(data):
                self.assertTrue(data.startswith(b"POST "))
                if change == "policy":
                    shieldpolicy.set_enabled(False)
                else:
                    self.ctx["grant_id"].return_value = b"grant-B"

            self.peer.sendall.reset_mock()
            self.peer.sendall.side_effect = revoke_after_headers
            with self.assertRaisesRegex(ValueError, "Preview expired"):
                self.shield("confirm", token)
            self.peer.sendall.assert_called_once()
            with self.assertRaises(ValueError):
                self.shield("confirm", token)

    def test_custom_body_is_withheld_when_protection_changes_after_headers(self):
        shieldpolicy.set_enabled(False)
        p = self.shield("custom-preview", {"provider": "openai", "text": PRIVATE})
        token = {"token": p["token"]}
        self.peer.sendall.side_effect = lambda data: shieldpolicy.set_enabled(True)
        with self.assertRaises((PermissionError, ValueError)):
            self.shield("confirm", token)
        self.peer.sendall.assert_called_once()
        headers = self.peer.sendall.call_args.args[0]
        self.assertTrue(headers.startswith(b"POST "))
        self.assertNotIn(b"Juniper", headers)
        with self.assertRaises(ValueError):
            self.shield("confirm", token)


if __name__ == "__main__":
    unittest.main()
