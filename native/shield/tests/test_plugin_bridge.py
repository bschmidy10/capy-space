"""Offline app-dispatch parity and authorization checks for the fixed public DLL."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "app"))
import capyplugins
import capyshield
import nativeshield


class PluginBridgeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.missing = self.root / "unstaged.dll"
        # The release build can be qualified before staging. Prefer the application's
        # own loader path when present, so a stale shipped DLL fails this test.
        if not nativeshield._DLL.exists():
            self.enterContext(patch.object(nativeshield, "_DLL", REPO / "native/target/release/capy_shield.dll"))
        self.assertIsNotNone(nativeshield._builder(nativeshield._DLL))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("DNS")))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("socket")))
        self.enterContext(patch.object(capyshield, "getenv", side_effect=AssertionError("credential")))
        self.enterContext(patch.object(capyshield, "_connection", side_effect=AssertionError("connection")))
        self.state = {"grant": bytes(range(16)), "enabled": True, "healthy": True,
                      "locked": False, "revision": "a" * 32}
        self.ctx = {"data": self.root, "unlocked": lambda: not self.state["locked"],
                    "grant_id": lambda: self.state["grant"], "shield_revision": lambda: self.state["revision"],
                    "shield_status": lambda: {k: self.state[k] for k in ("enabled", "healthy")}}
        self.choice = {"provider": "openai", "plugin": "decision-review", "request": "checklist"}

    def preview(self, choice):
        return capyplugins.dispatch("preview", choice, self.ctx)

    def reviewed(self, choice):
        result = self.preview(choice)
        self.assertTrue(result["confirmable"])
        with capyshield._mutex:
            stored = capyshield._pending[result["token"]].payload
        self.assertEqual(stored, result["body"].encode("utf-8"))
        self.assertEqual(capyplugins.dispatch("discard", {"token": result["token"]}, self.ctx), {"discarded": True})
        return result["provider"], result["model"], result["endpoint"], stored

    def test_all_explicit_and_default_selections_match_python_exactly(self):
        catalog = capyshield.provider_catalog(hosted_only=True)
        explicit = defaults = 0
        for p in capyplugins.PLUGINS:
            for r in p.requests:
                for provider in catalog:
                    for model in [None, *(m["id"] for m in provider["models"])]:
                        with self.subTest(plugin=p.id, request=r.id, provider=provider["id"], model=model):
                            choice = {"plugin": p.id, "request": r.id, "provider": provider["id"]}
                            if model is None:
                                defaults += 1
                            else:
                                explicit += 1
                                choice["model"] = model
                            with patch.object(nativeshield, "_DLL", self.missing):
                                reference = self.reviewed(choice)
                            with patch.object(capyshield, "_payload", side_effect=AssertionError("native path fell back")):
                                self.assertEqual(self.reviewed(choice), reference)
        self.assertEqual((explicit, defaults), (48, 24))

    def test_unavailable_or_mismatched_staged_builder_issues_no_grant(self):
        bad = self.root / "invalid.dll"
        bad.write_bytes(b"synthetic invalid DLL")
        with patch.object(capyshield, "_store_preview", side_effect=AssertionError("issued token")), \
                patch.object(capyshield, "_payload", side_effect=AssertionError("fell back")):
            with patch.object(nativeshield, "_DLL", bad), self.assertRaises(ValueError):
                self.preview(self.choice)
            with patch.object(capyplugins, "request_text", return_value="different public manifest"), self.assertRaises(ValueError):
                self.preview(self.choice)

    def test_hello_disabled_lock_and_unhealthy_policy(self):
        with patch.object(capyshield, "_store_preview", side_effect=AssertionError("issued token")):
            for state in ({"grant": b"protection-disabled"}, {"locked": True}, {"healthy": False}):
                with self.subTest(state=tuple(state)), patch.dict(self.state, state), self.assertRaises((PermissionError, ValueError)):
                    self.preview(self.choice)
        # Healthy Shield off still requires a real Hello grant for fixed public plugins.
        with patch.dict(self.state, enabled=False), patch.object(capyshield, "_payload", side_effect=AssertionError("fell back")):
            self.reviewed(self.choice)

    def test_grant_and_revision_checked_after_native_build_and_again_before_send(self):
        real = nativeshield.try_plugin_wire
        for change in ({"grant": b"rotated-fixture"}, {"revision": "b" * 32}, {"locked": True}):
            with self.subTest(change=tuple(change)), patch.dict(self.state):
                def build(*args):
                    wire = real(*args)
                    self.state.update(change)
                    return wire
                with patch.object(nativeshield, "try_plugin_wire", side_effect=build), \
                        patch.object(capyshield, "_store_preview", side_effect=AssertionError("issued token")), \
                        self.assertRaises((ValueError, PermissionError)):
                    self.preview(self.choice)
            with patch.dict(self.state):
                p = self.preview(self.choice)
                self.state.update(change)
                with self.assertRaises((ValueError, PermissionError)):
                    capyplugins.dispatch("confirm", {"token": p["token"]}, self.ctx)
            with self.assertRaises(ValueError):
                capyplugins.dispatch("confirm", {"token": p["token"]}, self.ctx)

    def test_custom_and_library_stay_on_their_original_paths(self):
        with patch.object(nativeshield, "try_plugin_wire", side_effect=AssertionError("not a plugin")):
            custom = capyshield.dispatch("custom-preview", {"provider": "openai", "text": "A synthetic note."}, self.ctx)
            self.assertFalse(custom["send_allowed"])
            self.assertIsNone(custom["token"])
            library = capyshield.dispatch("preview", {"provider": "openai", "request": "decision"}, self.ctx)
            self.assertTrue(capyshield.dispatch("discard", {"token": library["token"]}, self.ctx)["discarded"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
