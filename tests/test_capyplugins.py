"""Protected provider fixtures with a temporary policy file and an in-memory TLS peer."""
import base64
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
import capyplugins
import capyshield
import shieldpolicy


PRIVATE = "Synthetic Juniper evaluation for fixture@example.invalid"
REPLY = "List two alternatives and give the evidence for each."
BRIEF = ("Create a one-page decision brief template for an individual reviewer. Include the decision, "
         "deadline, alternatives, weighted criteria, evidence, uncertainty, and a review date. "
         "Show how to fill one criterion using a fictional choice between two meeting formats.")


class PluginTests(unittest.TestCase):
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
        self.choice = {"plugin": "decision-review", "request": "brief", "provider": "openai"}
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

    def call(self, action, body):
        return capyplugins.dispatch(action, body, self.ctx)

    def shield(self, action, body):
        return capyshield.dispatch(action, body, self.ctx)

    def test_default_protection_catalog_and_all_fixed_choices(self):
        status = self.call("status", {})
        self.assertEqual(status["protection"], {"enabled": True, "healthy": True})
        self.assertEqual(self.shield("status", {})["protection"], status["protection"])
        self.assertEqual({p["id"] for p in status["providers"]}, {"openai", "claude", "gemini", "xai"})
        self.assertGreaterEqual(len(status["plugins"]), 2)
        plugin_ids = set()
        for plugin in status["plugins"]:
            self.assertNotIn(plugin["id"], plugin_ids)
            plugin_ids.add(plugin["id"])
            request_ids = set()
            for request in plugin["requests"]:
                self.assertNotIn(request["id"], request_ids)
                request_ids.add(request["id"])
                for provider in status["providers"]:
                    for model in provider["models"]:
                        selection = {"plugin": plugin["id"], "request": request["id"],
                                     "provider": provider["id"], "model": model["id"]}
                        p = self.call("preview", selection)
                        self.assertTrue(p["confirmable"])
                        self.assertIn(request["request"], p["body"])
                        self.assertNotIn('"tool', p["body"])
                        self.assertNotIn(PRIVATE, p["body"])
                        self.assertEqual(self.call("discard", {"token": p["token"]}), {"discarded": True})
        self.dns.assert_not_called()
        self.credential.assert_not_called()

    def test_decision_checklist_matches_legacy_shield_preview_byte_for_byte(self):
        target = {"provider": "openai", "model": "gpt-4.1-mini"}
        legacy = self.shield("preview", {**target, "request": "decision"})
        plugin = self.call("preview", {**target, "plugin": "decision-review", "request": "checklist"})
        try:
            self.assertTrue(legacy["confirmable"] and plugin["confirmable"])
            self.assertEqual(plugin["endpoint"], legacy["endpoint"])
            self.assertEqual(plugin["endpoint"], "https://api.openai.com/v1/chat/completions")
            self.assertEqual(plugin["body"].encode("utf-8"), legacy["body"].encode("utf-8"))
            self.assertEqual(json.loads(plugin["body"]), {
                "model": "gpt-4.1-mini",
                "messages": [{"role": "user", "content": "Give a short checklist for comparing options and documenting a decision."}],
                "max_completion_tokens": 512, "store": False})
            self.assertNotEqual(plugin["token"], legacy["token"])
        finally:
            self.shield("discard", {"token": legacy["token"]})
            self.call("discard", {"token": plugin["token"]})
        self.dns.assert_not_called()
        self.socket.assert_not_called()
        self.credential.assert_not_called()

    def test_only_fixed_public_bytes_leave_and_private_followup_is_local(self):
        p = self.call("preview", self.choice)
        self.assertEqual(p["endpoint"], "https://api.openai.com/v1/chat/completions")
        expected = {"model": "gpt-4.1-mini", "messages": [{"role": "user", "content": BRIEF}],
                    "max_completion_tokens": 512, "store": False}
        wire = json.dumps(expected, separators=(",", ":")).encode()
        self.assertEqual(p["body"].encode(), wire)
        self.choice.update(request=PRIVATE, provider="lmstudio")
        p.update(body=PRIVATE, endpoint="https://example.invalid")
        self.dns.assert_not_called()
        self.credential.assert_not_called()
        result = self.call("confirm", {"token": p["token"]})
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
            self.call("confirm", {"token": p["token"]})
        self.ctx["semantic"].assert_not_called()
        self.dns.assert_called_once()
        self.assertEqual(self.peer.sendall.call_count, 2)

    def test_quote_private_comparison_cannot_change_confirmed_checklist_bytes(self):
        request = {"plugin": "quote-compare", "request": "checklist", "provider": "openai"}
        p = self.call("preview", request)
        private = "Synthetic Amber bid: 417 crowns"
        upload = {"format": "text", "data": base64.b64encode(private.encode()).decode("ascii")}
        self.ctx["local_llm"].return_value = json.dumps({"price": {"status": "found", "evidence": [[1, "417"]]}})
        result = self.call("quote-compare", {"a": upload, "b": upload, "checklist": "Review private tax term"})
        price = next(row for row in result["rows"] if row["id"] == "price")
        self.assertEqual(price["a"]["citations"][0]["excerpt"], private)
        self.assertEqual(self.ctx["local_llm"].call_count, 2)
        self.credential.assert_not_called()
        self.dns.assert_not_called()
        for extra in ({"a": upload}, {"citations": price["a"]["citations"]}, {"checklist": private}):
            with self.assertRaises(ValueError):
                self.call("preview", {**request, **extra})
            with self.assertRaises(ValueError):
                self.call("confirm", {"token": p["token"], **extra})
        self.call("confirm", {"token": p["token"]})
        body = self.peer.sendall.call_args.args[0]
        self.assertEqual(body, p["body"].encode())
        expected = ("Give a short checklist for comparing two vendor quotes. Cover scope, total price and "
                    "currency, exclusions, delivery dates, payment terms, and warranty. Explain how to flag "
                    "missing terms, ambiguous units, and conditional prices. Use no real vendor or buyer.")
        self.assertEqual(json.loads(body), {"model": "gpt-4.1-mini", "messages": [{"role": "user", "content": expected}],
                                            "max_completion_tokens": 512, "store": False})

    def test_sports_registry_and_routes_use_only_fixture_subscriptions(self):
        import scorefeed

        self.enterContext(patch.object(scorefeed, "_DATA", self.ctx["data"] / "sports"))
        catalog = self.call("status", {})
        local = {p["id"]: p for p in catalog["local_plugins"]}
        self.assertEqual(local["sports-scores"]["label"], "Sports Scores")
        self.assertIn("quote-compare", local)
        self.assertNotIn("sports-scores", [p["id"] for p in catalog["plugins"]])
        self.assertEqual(self.call("sports-status", {})["leagues"], [])
        self.assertEqual(self.call("sports-settings", {"leagues": ["nba"]})["leagues"], ["nba"])
        self.assertEqual(self.call("sports-games", {}), scorefeed.snapshot())
        self.assertEqual(self.call("sports-settings", {"leagues": []})["leagues"], [])
        for action in ("sports-status", "sports-games", "sports-settings"):
            with self.assertRaises(ValueError):
                self.call(action, {"url": "https://fixture.invalid"})
        for bad in ("nba", ["NBA"], ["unknown"], ["nba", "nba"], [None], ["nba"] * 6):
            with self.assertRaises(ValueError):
                self.call("sports-settings", {"leagues": bad})
        with self.assertRaises(ValueError):
            self.call("preview", {**self.choice, "plugin": "sports-scores"})
        with self.assertRaises(ValueError):
            self.call("confirm", {"token": "sports-scores"})
        self.ctx["unlocked"].return_value = False
        with self.assertRaises(PermissionError):
            self.call("sports-settings", {"leagues": ["nhl"]})
        self.assertEqual(scorefeed.status()["leagues"], [])
        self.dns.assert_not_called()
        self.socket.assert_not_called()
        self.credential.assert_not_called()

    def test_route_binding_for_confirmation_and_discard(self):
        for source, other, action, selection in [
                (self.call, self.shield, "preview", self.choice),
                (self.shield, self.call, "preview", {"request": "agenda", "provider": "openai"})]:
            token = {"token": source(action, selection)["token"]}
            self.assertEqual(other("discard", token), {"discarded": False})
            with self.assertRaises(ValueError):
                other("confirm", token)
            self.assertEqual(source("discard", token), {"discarded": True})
        shieldpolicy.set_enabled(False)
        custom = self.shield("custom-preview", {"text": PRIVATE, "provider": "openai"})
        with self.assertRaises(ValueError):
            self.call("confirm", {"token": custom["token"]})
        self.assertTrue(self.shield("discard", {"token": custom["token"]})["discarded"])
        self.dns.assert_not_called()

    def test_invalid_inputs_cannot_select_a_transport_or_change_the_manifest(self):
        catalog = self.call("status", {})
        catalog["plugins"][0]["requests"][0]["request"] = PRIVATE
        self.assertIn(BRIEF, self.call("preview", self.choice)["body"])
        for on in (True, False):
            shieldpolicy.set_enabled(on)
            for provider in ("lmstudio", "local", "https://example.invalid", None, {}):
                with self.assertRaises(ValueError):
                    self.call("preview", {**self.choice, "provider": provider})
            for extra in ("text", "system", "messages", "tools", "tool_choice", "url", "headers",
                          "metadata", "image", "reference", "code", "body", "manifest", "revision", "shield_enabled"):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    self.call("preview", {**self.choice, extra: PRIVATE})
            for key in ("model", "plugin", "request"):
                for invalid in (None, {}, [], PRIVATE, "amounts"):
                    with self.assertRaises(ValueError):
                        self.call("preview", {**self.choice, key: invalid})
            for action in ("local", "custom-preview", "install"):
                with self.assertRaises(LookupError):
                    self.call(action, {})
        self.dns.assert_not_called()
        self.credential.assert_not_called()

    def test_real_grant_and_healthy_policy_required(self):
        for invalid in (None, b"", b"protection-disabled"):
            self.ctx["grant_id"].return_value = invalid
            with self.assertRaises(PermissionError):
                self.call("preview", self.choice)
        self.ctx["grant_id"].return_value = b"real fixture grant"
        for provider in ("lmstudio", "local"):
            with self.assertRaises(ValueError):
                self.shield("preview", {"provider": provider, "request": "agenda"})
        self.state.write_bytes(b"invalid")
        self.assertEqual(self.shield("status", {})["protection"], {"enabled": True, "healthy": False})
        with self.assertRaises(ValueError):
            self.call("preview", self.choice)
        local = self.shield("custom-preview", {"provider": "openai", "text": PRIVATE})
        self.assertIsNone(local["token"])
        self.dns.assert_not_called()
        self.credential.assert_not_called()

    def test_round_trip_policy_toggle_invalidates_all_prior_authority(self):
        shieldpolicy.set_enabled(False)
        for route, action, selection in [(self.call, "preview", self.choice),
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
            token = {"token": self.call("preview", self.choice)["token"]}

            def revoke_after_headers(data):
                self.assertTrue(data.startswith(b"POST "))
                if change == "policy":
                    shieldpolicy.set_enabled(False)
                else:
                    self.ctx["grant_id"].return_value = b"grant-B"

            self.peer.sendall.reset_mock()
            self.peer.sendall.side_effect = revoke_after_headers
            with self.assertRaisesRegex(ValueError, "Preview expired"):
                self.call("confirm", token)
            self.peer.sendall.assert_called_once()
            with self.assertRaises(ValueError):
                self.call("confirm", token)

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
