"""Synthetic Shield previews with a real raster and deterministic redaction. Transport stays in memory."""
import base64
from contextlib import nullcontext
import gc
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlsplit
import weakref

from PIL import Image
from PIL.PngImagePlugin import PngInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import capyshield as shield
import shieldredaction


MODELS = {
    "claude": ("claude-haiku-4-5-20251001", "claude-sonnet-4-6"),
    "gemini": ("gemini-3.6-flash", "gemini-4-carbon"),
    "openai": ("gpt-4.1-mini", "gpt-5.3-codex"),
    "xai": ("grok-4.3", "grok-4.7"),
    "local": ("capyshield-public", "capyshield-vision"),
    "lmstudio": ("capyshield-public", "capyshield-vision"),
}
BASE_FIELDS = {"token", "body", "model", "endpoint", "provider", "expires_in", "confirmable", "send_allowed", "held", "replaced",
               "text_checked", "text_notice"}
ORIGINAL = "Original synthetic memo from history"
FILENAME = "unreviewed-fixture.png"
URL = "https://example.invalid/private/fixture"
EMAIL = "fresh@example.invalid"
TEXT = "Summarize caf\u00e9 notes for " + EMAIL + " at " + URL
MASKED = "Summarize caf\u00e9 notes for [EMAIL_1] at [LINK_1]"


def synthetic_png(size=(32, 32)):
    info = PngInfo()
    info.add_text("source", FILENAME + " " + URL)
    with Image.new("RGBA", size, (19, 29, 39, 0)) as image, io.BytesIO() as stream:
        image.save(stream, "PNG", pnginfo=info)
        return base64.b64encode(stream.getvalue()).decode("ascii")


def expected_body(provider, model, text, png=None):
    uri = "data:image/png;base64," + png if png else None
    if provider == "gemini":
        parts = [{"text": text}]
        if png:
            parts.insert(0, {"inlineData": {"mimeType": "image/png", "data": png}})
        return {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"maxOutputTokens": 1024}}
    if model == "gpt-5.3-codex":
        inputs = [{"role": "user", "content": [{"type": "input_text", "text": text},
                  {"type": "input_image", "image_url": uri, "detail": "auto"}]}] if png else text
        return {"input": inputs, "model": model, "reasoning": {"effort": "low"}, "store": False,
                "tool_choice": "none", "max_output_tokens": 2048}
    content = text
    if png:
        part = ({"type": "image", "source": {"data": png, "media_type": "image/png", "type": "base64"}}
                if provider == "claude" else {"type": "image_url", "image_url": {"url": uri}})
        content = [part, {"type": "text", "text": text}]
    expected = {"model": model, "messages": [{"role": "user", "content": content}]}
    if provider == "xai":
        expected.update(max_completion_tokens=512, reasoning_effort="none" if model == "grok-4.3" else "low")
    elif provider == "openai":
        expected.update(max_completion_tokens=512, store=False)
    else:
        expected["max_tokens"] = 512
    return expected


class CustomShieldTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(shield.shieldpolicy, "_STATE_PATH", root / "fixture-policy.json"))
        self.enterContext(patch.object(shield.shieldpolicy, "install"))
        shield.shieldpolicy.set_enabled(False)
        self.ctx = {"data": Path("synthetic-install"), "grant_id": Mock(return_value=b"synthetic grant"),
                    "unlocked": Mock(return_value=True), "ocr_lines": Mock(return_value=[
                        {"words": [{"text": "Guide", "x": 1, "y": 1, "w": 5, "h": 3}]}]),
                    "local_llm": Mock(return_value="[]"), "history": [ORIGINAL], "filename": FILENAME, "url": URL}
        self.enterContext(patch.object(shield, "_pending", {}))
        self.enterContext(patch.object(shield.shieldpolicy, "unprotected_operation", return_value=nullcontext()))
        self.face_detector = Mock(return_value=[(12, 12, 20, 20)])
        self.face_detector.side_effect = lambda pixels: (
            [] if pixels.getpixel((16,16)) == (0,0,0) else self.face_detector.return_value)
        self.enterContext(patch.dict(sys.modules, shieldfaces=types.SimpleNamespace(detect_faces=self.face_detector)))
        self.connection = self.enterContext(patch.object(shield, "_connection", return_value=MagicMock()))
        self.getenv = self.enterContext(patch.object(shield, "getenv", return_value="synthetic-credential"))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("unexpected DNS")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected network")))
        self.png = synthetic_png()

    def preview(self, **changes):
        return shield.dispatch("custom-preview", {"provider": "openai", "text": TEXT, **changes}, self.ctx)

    def confirm(self, preview):
        return shield.dispatch("confirm", {"token": preview["token"]}, self.ctx)

    def test_shield_on_sends_a_checked_question_through_the_pinned_provider_guard(self):
        self.ctx["shield_enabled"] = lambda: True
        self.ctx["known_names"] = lambda: ["Mira Vale"]
        self.ctx["local_llm"].side_effect = lambda prompt: '["Juniper Clinic"]' if "Juniper" in prompt else "[]"
        p = self.preview(provider="claude", text="Write to Mira about the Juniper Clinic bill. " + TEXT)
        self.assertEqual((p["send_allowed"], p["held"]), (True, ""))
        for private in ("Mira", "Juniper", EMAIL, URL):
            self.assertNotIn(private, p["body"])
        self.assertEqual(p["replaced"], {"[NAME_1]": "Mira", "[NAME_2]": "Juniper Clinic", "[EMAIL_1]": EMAIL,
                                         "[LINK_1]": URL})
        conn = self.connection.return_value
        reply = conn.getresponse.return_value.__enter__.return_value
        reply.status = 200
        reply.getheader.side_effect = {"Content-Type": "application/json"}.get
        reply.read.return_value = json.dumps({"content": [{"type": "text", "text": "Dear [NAME_1]"}]}).encode()
        with patch.object(shield.shieldpolicy, "approved_provider", return_value=nullcontext()) as guard:
            self.assertEqual(self.confirm(p), {"text": "Dear [NAME_1]"})
        guard.assert_called_once()
        shield.shieldpolicy.unprotected_operation.assert_not_called()
        self.assertEqual(conn.request.call_args.args[2], p["body"].encode())

    def test_shield_on_keeps_a_question_the_model_could_not_check(self):
        self.ctx["shield_enabled"] = lambda: True
        for number, reply in enumerate((RuntimeError("down"), "not json", '["a phrase that is not there"]')):
            with self.subTest(reply=reply):
                self.ctx["local_llm"].side_effect = reply if isinstance(reply, Exception) else None
                self.ctx["local_llm"].return_value = reply
                p = self.preview(text=f"Unchecked question {number}")
                self.assertEqual((p["send_allowed"], p["held"], p["token"]), (False, "text", None))
                self.assertTrue(p["text_notice"])
        self.connection.assert_not_called()

    def test_protected_review_keeps_images_and_other_servers_without_send_authority(self):
        self.ctx["shield_enabled"] = lambda: True
        for extra, held in (({"provider": "local"}, "destination"), ({"image": self.png}, "image")):
            with self.subTest(held=held):
                preview = self.preview(**extra)
                self.assertIn(MASKED, preview["body"])
                self.assertEqual(preview["held"], held)
                self.assertEqual("data:image/png;base64," in preview["body"], held == "image")
                self.assertIs(preview["confirmable"], False)
                self.assertIs(preview["send_allowed"], False)
                self.assertIsNone(preview["token"])
                self.assertEqual(preview["expires_in"], 0)
                self.assertFalse(shield._pending)
                with self.assertRaises(ValueError):
                    self.confirm(preview)
        self.connection.assert_not_called()
        self.getenv.assert_not_called()

    def test_enabling_protection_after_preview_or_during_connect_blocks_custom_bytes(self):
        enabled = Mock(return_value=False)
        self.ctx["shield_enabled"] = enabled
        for image in (False, True):
            for during_connect in (False, True):
                with self.subTest(image=image, during_connect=during_connect):
                    enabled.return_value = False
                    self.connection.reset_mock()
                    conn = self.connection.return_value
                    conn.connect.side_effect = lambda: setattr(enabled, "return_value", True)
                    p = self.preview(**({"image": self.png} if image else {}))
                    self.assertIs(p["send_allowed"], True)
                    enabled.return_value = not during_connect
                    with self.assertRaisesRegex(ValueError, "Preview expired"):
                        self.confirm(p)
                    self.assertEqual(self.connection.called, during_connect)
                    conn.request.assert_not_called()
                    enabled.return_value = False
                    with self.assertRaisesRegex(ValueError, "Preview expired"):
                        self.confirm(p)

    def test_policy_change_during_local_image_review_never_upgrades_authority(self):
        self.ctx["shield_enabled"] = Mock(side_effect=[True, False])
        p = self.preview(image=self.png)
        self.assertIsNone(p["token"])
        self.assertFalse(shield._pending)
        self.connection.assert_not_called()

    def test_adapter_schemas_catalog_and_exact_normalized_pixels(self):
        catalog = shield.dispatch("status", {}, self.ctx)
        listed = {p["id"]: p for p in catalog["providers"]}
        for provider, models in MODELS.items():
            for entry, model in zip(listed[provider]["models"], models, strict=True):
                with self.subTest(provider=provider, model=model):
                    self.assertEqual(entry["id"], model)
                    has_vision = model != "capyshield-public"
                    self.assertIs(entry["images"], has_vision)
                    p = self.preview(provider=provider, model=model)
                    self.assertEqual(set(p), BASE_FIELDS)
                    self.assertEqual(json.loads(p["body"]), expected_body(provider, model, MASKED))
                    if not has_vision:
                        with self.assertRaisesRegex(ValueError, "Remove the image"):
                            self.preview(provider=provider, model=model, image=self.png)
                        continue
                    p = self.preview(provider=provider, model=model, image=self.png)
                    self.assertEqual(set(p), BASE_FIELDS | {"face_count", "image_notice", "image_verification"})
                    self.assertEqual(p["image_verification"], "checked")
                    self.assertIn("Inspect the final image", p["image_notice"])
                    self.assertEqual(p["face_count"], 1)
                    self.assertEqual(p["provider"], listed[provider]["label"])
                    self.assertEqual(p["model"], model)
                    self.assertEqual(p["expires_in"], shield._TTL)
                    data = json.loads(p["body"])
                    if provider == "claude":
                        png = data["messages"][0]["content"][0]["source"]["data"]
                    elif provider == "gemini":
                        png = data["contents"][0]["parts"][0]["inlineData"]["data"]
                    elif model == "gpt-5.3-codex":
                        png = data["input"][0]["content"][1]["image_url"].removeprefix("data:image/png;base64,")
                    else:
                        uri = data["messages"][0]["content"][0]["image_url"]["url"]
                        png = uri.removeprefix("data:image/png;base64,")
                    self.assertEqual(data, expected_body(provider, model, MASKED, png))
                    self.assertEqual(json.dumps(p).count(png), 1)
                    self.assertNotIn(self.png, p["body"])
                    raw = base64.b64decode(png, validate=True)
                    with Image.open(io.BytesIO(raw)) as image:
                        self.assertEqual((image.size, image.mode, image.info), ((32, 32), "RGB", {}))
                        self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
                        self.assertEqual(image.getpixel((16, 16)), (0, 0, 0))
                    for omitted in (ORIGINAL, FILENAME, URL, EMAIL, "face_count", p["image_notice"]):
                        self.assertNotIn(omitted, p["body"])
                        self.assertNotIn(omitted.encode(), raw)
        self.connection.assert_not_called()
        self.getenv.assert_not_called()

    def test_local_vision_alias_is_opt_in_and_a_missing_mapping_fails_only_at_confirm(self):
        providers = {p["id"]: p for p in shield.dispatch("status", {}, self.ctx)["providers"]}
        conn = self.connection.return_value
        reply = conn.getresponse.return_value.__enter__.return_value
        reply.status = 404
        for provider, port in (("lmstudio", 1234), ("local", 8080)):
            with self.subTest(provider=provider):
                self.connection.reset_mock()
                self.getenv.reset_mock()
                self.assertEqual(providers[provider]["model"], "capyshield-public")
                self.assertEqual(self.preview(provider=provider)["model"], "capyshield-public")
                with self.assertRaisesRegex(ValueError, "text only"):
                    self.preview(provider=provider, image=self.png)
                vision = providers[provider]["models"][1]
                self.assertEqual(vision["id"], "capyshield-vision")
                self.assertIn("vision-capable model", vision["note"])

                p = self.preview(provider=provider, model=vision["id"], image=self.png)
                endpoint = f"http://127.0.0.1:{port}/v1/chat/completions"
                self.assertEqual(p["endpoint"], endpoint)
                self.connection.assert_not_called()
                self.getenv.assert_not_called()
                with self.assertRaisesRegex(ValueError, "Provider declined"):
                    self.confirm(p)
                with self.assertRaisesRegex(ValueError, "Preview expired"):
                    self.confirm(p)
                self.connection.assert_called_once_with(urlsplit(endpoint))
                conn.request.assert_called_once()
                self.assertEqual(conn.request.call_args.args[:3],
                                 ("POST", "/v1/chat/completions", p["body"].encode("utf-8")))

    def test_image_only_notice_and_local_review_callbacks(self):
        self.face_detector.side_effect = RuntimeError("synthetic detector failure")
        with patch.object(shieldredaction, "prepare_image", wraps=shieldredaction.prepare_image) as prepare:
            p = self.preview(text="", image=self.png)
        prepare.assert_called_once_with(self.png, self.ctx["ocr_lines"], local_llm=self.ctx["local_llm"],
                                        unlocked=self.ctx["unlocked"])
        self.assertIn("What does this image show?", p["body"])
        self.assertIn("unavailable", p["image_notice"])
        self.assertEqual(p["image_verification"], "unverified")
        self.assertFalse(p["send_allowed"])
        self.assertIsNone(p["token"])
        self.assertIn("recognition can miss", p["image_notice"])
        self.assertEqual(p["face_count"], 0)
        self.assertNotIn("detector failure", json.dumps(p))
        self.assertNotIn("unavailable", p["body"])

    def test_local_ocr_review_masks_a_synthetic_name_in_final_provider_pixels(self):
        self.ctx["ocr_lines"].return_value = [{"text": "Example Name", "words": [
            {"text": "Example", "x": 2, "y": 2, "w": 6, "h": 3},
            {"text": "Name", "x": 9, "y": 2, "w": 4, "h": 3}]}]
        self.ctx["local_llm"].return_value = '["Example Name"]'
        self.face_detector.return_value = []
        p = self.preview(text="", image=self.png)
        self.assertEqual(self.ctx["local_llm"].call_count, 2)
        self.assertNotIn("Example Name", p["body"])
        content = json.loads(p["body"])["messages"][0]["content"]
        png = content[0]["image_url"]["url"].removeprefix("data:image/png;base64,")
        with Image.open(io.BytesIO(base64.b64decode(png, validate=True))) as image:
            self.assertEqual(image.getpixel((4, 3)), (0, 0, 0))
            self.assertEqual(image.getpixel((11, 3)), (0, 0, 0))
            self.assertEqual(image.getpixel((24, 24)), (255, 255, 255))
        self.assertEqual(p["face_count"], 0)
        self.assertIn("Inspect the final image", p["image_notice"])
        self.connection.assert_not_called()

    def test_confirm_sends_reviewed_utf8_bytes_once_after_edit(self):
        body = {"provider": "openai", "model": "gpt-5.3-codex", "text": TEXT, "image": self.png}
        p = shield.dispatch("custom-preview", body, self.ctx)
        exact = p["body"].encode("utf-8")
        self.assertIn("caf\u00e9".encode(), exact)
        self.assertEqual(shield._pending[p["token"]].payload, exact)
        self.assertNotIn("Summarize", repr(shield._pending[p["token"]]))
        self.connection.assert_not_called()
        body.update(provider="local", model=ORIGINAL, text=ORIGINAL, image=URL)
        for change in ("text", "provider", "model", "image", "body", "endpoint"):
            with self.assertRaises(ValueError):
                shield.dispatch("confirm", {"token": p["token"], change: ORIGINAL}, self.ctx)

        conn = self.connection.return_value
        reply = conn.getresponse.return_value.__enter__.return_value
        reply.status = 200
        reply.getheader.side_effect = {"Content-Type": "application/json"}.get
        reply.read.return_value = json.dumps({"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "fixture reply"}]}
        ]}).encode()
        self.assertEqual(self.confirm(p), {"text": "fixture reply"})
        self.connection.assert_called_once_with(urlsplit("https://api.openai.com/v1/responses"))
        method, path, sent, headers = conn.request.call_args.args
        self.assertEqual((method, path, sent), ("POST", "/v1/responses", exact))
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertNotIn(p["token"].encode(), sent)
        with self.assertRaisesRegex(ValueError, "Preview expired"):
            self.confirm(p)
        conn.request.assert_called_once()
        self.assertFalse(shield._pending)

    def test_discard_lock_grant_rotation_and_mid_review_lock(self):
        p = self.preview()
        shield.dispatch("discard", {"token": p["token"]}, self.ctx)
        with self.assertRaises(ValueError):
            self.confirm(p)
        p = self.preview()
        self.ctx["grant_id"].return_value = b"next grant"
        with self.assertRaises(ValueError):
            self.confirm(p)
        p = self.preview()
        self.ctx["unlocked"].return_value = False
        with self.assertRaises(PermissionError):
            self.confirm(p)
        self.ctx["unlocked"].return_value = True
        with self.assertRaises(ValueError):
            self.confirm(p)
        self.ctx["grant_id"].side_effect = [b"start", b"rotated during preparation"]
        with self.assertRaisesRegex(ValueError, "Preview expired"):
            self.preview(image=self.png)
        self.ctx["grant_id"].side_effect = None
        self.ctx["unlocked"].side_effect = [True, False]
        with self.assertRaises(PermissionError):
            self.preview()
        self.ctx.pop("grant_id")
        self.ctx["unlocked"].side_effect = None
        with self.assertRaises(PermissionError):
            self.preview()
        self.connection.assert_not_called()
        self.assertFalse(shield._pending)

    def test_rejects_extra_fields_unlisted_models_and_non_pngs(self):
        for key in ("original", "history", "filename", "url", "reference", "endpoint", "request", "image_notice"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.preview(**{key: ORIGINAL})
        for fields in ({"provider": URL}, {"model": URL}, {"text": ""}, {"text": "a" * 12001},
                       {"text": "data:image/png;base64,AAAA"}, {"image": URL}, {"image": ""},
                       {"image": None}, {"image": {"url": URL}}, {"image": "data:image/png;base64," + self.png},
                       {"image": self.png[:-5]}, {"image": base64.b64encode(b"GIF89a").decode()}):
            with self.subTest(fields=list(fields)), self.assertRaises(ValueError):
                self.preview(**fields)
        with self.assertRaisesRegex(ValueError, "512 pixels"):
            self.preview(provider="xai", image=synthetic_png((20, 20)))
        self.assertFalse(shield._pending)
        self.connection.assert_not_called()
        self.getenv.assert_not_called()

    def test_input_wire_and_global_byte_limits_and_reclamation(self):
        with patch.object(shieldredaction, "MAX_RASTER", 32), self.assertRaises(ValueError):
            self.preview(image=self.png)
        with patch.object(shield, "_MAX_WIRE_BYTES", 32), self.assertRaisesRegex(ValueError, "prepared request"):
            self.preview(image=self.png)
        self.assertFalse(shield._pending)
        p = self.preview(image=self.png)
        wire_size = len(p["body"].encode("utf-8"))
        second_ctx = {**self.ctx, "data": Path("second-synthetic-install")}
        with patch.object(shield, "_MAX_PENDING_BYTES", wire_size):
            with self.assertRaisesRegex(ValueError, "pending previews"):
                shield.dispatch("preview", {"provider": "local", "request": "study"}, second_ctx)
            shield.dispatch("discard", {"token": p["token"]}, self.ctx)
            replacement = self.preview(image=self.png)
            self.assertEqual(len(replacement["body"].encode("utf-8")), wire_size)
            with patch.object(shield, "_CAPACITY", 1), patch.object(shield, "_MAX_PENDING_BYTES", wire_size * 3):
                with self.assertRaisesRegex(ValueError, "pending previews"):
                    self.preview()
        self.connection.assert_not_called()

    def test_idle_expiry_releases_only_due_previews(self):
        keep = self.preview(text="Still under review")
        with patch.object(shield, "_TTL", 0.15):
            token = self.preview(image=self.png)["token"]
        with shield._mutex:
            item = weakref.ref(shield._pending[token])
        # No dispatch or expiry helper after creation. Only the worker can release this entry.
        deadline = time.monotonic() + 4
        while item() is not None and time.monotonic() < deadline:
            time.sleep(0.01)
        gc.collect()
        self.assertIsNone(item())
        with shield._mutex:
            self.assertEqual(list(shield._pending), [keep["token"]])
        self.connection.assert_not_called()


if __name__ == "__main__":
    unittest.main()
