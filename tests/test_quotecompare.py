"""Two selected quote fixtures, local model doubles and source-checked results."""
import base64
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, DecodedStreamObject, NameObject, NumberObject

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import capyplugins
import capyshield
import quotecompare


def attachment(raw, fmt="text"):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return {"format": fmt, "data": base64.b64encode(raw).decode("ascii")}


def pdf(pages, *, encrypted=False, padding=0, overlay=False):
    writer = PdfWriter()
    if padding:
        writer.add_metadata({"/FixturePadding": "x" * padding})
    font = DictionaryObject({NameObject(k): NameObject(v) for k, v in
                             {"/Type": "/Font", "/Subtype": "/Type1", "/BaseFont": "/Helvetica"}.items()})
    for text in pages:
        page = writer.add_blank_page(width=100, height=100)
        if not text:
            continue
        resource = DictionaryObject()
        stream = DecodedStreamObject()
        if isinstance(text, bytes):
            jpeg = DecodedStreamObject()
            jpeg.set_data(text)
            for key, value in {"/Type": "/XObject", "/Subtype": "/Image", "/Filter": "/DCTDecode",
                               "/ColorSpace": "/DeviceRGB"}.items():
                jpeg[NameObject(key)] = NameObject(value)
            for key, value in {"/Width": 100, "/Height": 100, "/BitsPerComponent": 8}.items():
                jpeg[NameObject(key)] = NumberObject(value)
            resource[NameObject("/XObject")] = DictionaryObject({NameObject("/Im"): writer._add_object(jpeg)})
            content = b"q 100 0 0 100 0 0 cm /Im Do Q"
            stream.set_data(content + b" 0 0 100 100 re f" if overlay else content)
        else:
            resource[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): writer._add_object(font)})
            content = " T* ".join(f"({line}) Tj" for line in text.splitlines())
            stream.set_data(f"BT /F1 10 Tf 12 TL 0 80 Td {content} ET".encode("ascii"))
        page[NameObject("/Resources")] = resource
        page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("fixture")
    result = BytesIO()
    writer.write(result)
    return attachment(result.getvalue(), "pdf")


def review(**terms):
    return json.dumps({key: {"status": "missing", "evidence": []} for key, _ in quotecompare.TOPICS} | terms)


def found(index, fragment):
    return {"status": "found", "evidence": [[index, fragment]]}


class QuoteTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = {"unlocked": Mock(return_value=True), "grant_id": Mock(return_value=b"fixture grant"),
                    "data": path, "local_llm": Mock(return_value=review()), "ocr_lines": Mock(return_value=[])}
        self.body = {"a": attachment("Alder fixture\n\nTotal USD 420 excluding tax."),
                     "b": attachment("Birch fixture\nTotal USD 465 including tax.")}
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("network")))
        self.enterContext(patch.object(capyshield, "_connection", side_effect=AssertionError("provider")))

    def run_compare(self, **fields):
        return capyplugins.dispatch("quote-compare", self.body | fields, self.ctx)

    def test_two_documents_keep_physical_page_and_line_even_with_blank_lines(self):
        self.ctx["local_llm"].side_effect = [review(price=found(2, "USD 420")), review(price=found(3, "USD 465"))]
        result = self.run_compare(b=pdf(["Cover", "Birch fixture\nTotal USD 465 including tax."]),
                                  checklist="Check tax basis")
        price = next(r for r in result["rows"] if r["id"] == "price")
        self.assertEqual(price["a"], {"status": "found", "citations": [
            {"page": None, "line": 3, "method": "text", "excerpt": "Total USD 420 excluding tax."}]})
        self.assertEqual(price["b"], {"status": "found", "citations": [
            {"page": 2, "line": 2, "method": "text", "excerpt": "Total USD 465 including tax."}]})
        self.assertEqual(result["rows"][-1]["a"], {"status": "missing", "citations": []})
        calls = [c.args[0] for c in self.ctx["local_llm"].call_args_list]
        self.assertNotIn("Birch", calls[0])
        self.assertNotIn("Alder", calls[1])
        self.assertTrue(all("Check tax basis" in p for p in calls))
        self.assertFalse(list(self.ctx["data"].iterdir()))

    def test_uncertain_for_wrong_source_fragment_invalid_index_or_malformed_model_output(self):
        self.ctx["local_llm"].side_effect = [
            review(scope=found(True, "Alder"), price=found(2, "USD 465"), warranty=found(50, "invented"),
                   delivery={"status": "uncertain", "evidence": [[1, "Alder"]]}),
            "invented output and fake citations"]
        result = self.run_compare(checklist="USD 465")
        for row in result["rows"]:
            self.assertEqual(row["b"], {"status": "uncertain", "citations": []})
            if row["id"] in ("scope", "price", "warranty"):
                self.assertEqual(row["a"], {"status": "uncertain", "citations": []})
            elif row["id"] == "delivery":
                self.assertEqual(row["a"]["status"], "uncertain")
                self.assertEqual(row["a"]["citations"][0]["excerpt"], "Alder fixture")
        self.assertNotIn("invented", json.dumps(result))

    def test_opt_in_ocr_returns_page_and_marks_scanned_evidence_uncertain(self):
        with Image.new("RGB", (100, 100), "white") as image, BytesIO() as stream:
            image.save(stream, "JPEG")
            selected = pdf(["Cover", stream.getvalue()])
        self.ctx["ocr_lines"].return_value = [{"text": "Summary"}, {"text": "Delivery within 9 weeks"}]
        self.ctx["local_llm"].return_value = review(delivery=found(3, "9 weeks"))
        unscanned = self.run_compare(b=selected)
        self.ctx["ocr_lines"].assert_not_called()
        self.assertEqual(unscanned["rows"][-1]["b"]["status"], "uncertain")
        result = self.run_compare(b=selected, ocr=True)
        self.ctx["ocr_lines"].assert_called_once()
        delivery = next(row for row in result["rows"] if row["id"] == "delivery")["b"]
        self.assertEqual(delivery, {"status": "uncertain", "citations": [
            {"page": 2, "line": 2, "excerpt": "Delivery within 9 weeks", "method": "ocr"}]})
        self.assertTrue(any("page 2" in notice for notice in result["warnings"]))

    def test_occluded_image_is_never_offered_to_local_ocr(self):
        with Image.new("RGB", (100, 100), "white") as image, BytesIO() as stream:
            image.save(stream, "JPEG")
            hidden = pdf(["Cover", stream.getvalue()], overlay=True)
        result = self.run_compare(b=hidden, ocr=True)
        self.ctx["ocr_lines"].assert_not_called()
        self.assertTrue(all(row["b"] == {"status": "uncertain", "citations": []} for row in result["rows"]))

    def test_utility_route_accepts_large_local_upload_and_keeps_public_limits(self):
        import capyutilities

        fixture = self.body | {"a": pdf(["Alder fixture"], padding=120_000)}
        raw = json.dumps(fixture).encode()
        self.assertGreater(len(raw), capyutilities.MAX_JSON)
        def post(action, length):
            headers = Message()
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(length)
            handler = SimpleNamespace(rfile=BytesIO(raw), headers=headers, connection=Mock(),
                                      _json=lambda result, status=200: (status, result))
            return capyutilities.handle(handler, "/api/utilities/plugins/" + action, self.ctx)
        code, response = post("quote-compare", len(raw))
        self.assertEqual(code, 200)
        self.assertEqual(len(response["rows"]), len(quotecompare.TOPICS))
        self.assertEqual(post("preview", len(raw))[0], 413)
        self.assertEqual(post("quote-compare", 3 * 1024 * 1024 + 1)[0], 413)

    def test_strict_local_upload_shape_and_limits_before_any_model_call(self):
        invalid = [
            {"provider": "openai"}, {"ocr": 1}, {"checklist": "x" * 2001}, {"a": {"path": "C:/file"}},
            {"b": {**self.body["b"], "filename": "private"}}, {"a": attachment(b"\xff")},
            {"a": attachment(b"%PDF-broken")}, {"a": attachment("hello", "pdf")},
            {"a": {"format": "text", "data": "not/base64?"}}, {"b": attachment("a\0b")},
            {"b": attachment("x" * 8001)}, {"a": attachment("x\n" * 201)},
            {"a": attachment("界" * 8000)}, {"a": attachment(b"x" * (quotecompare.MAX_BYTES + 1))},
            {"a": pdf([""] * 13)}, {"a": pdf(["Secret"], encrypted=True)}, {"b": pdf([""])},
        ]
        for fields in invalid:
            with self.subTest(keys=list(fields)), self.assertRaises(ValueError):
                self.run_compare(**fields)
        self.ctx["local_llm"].assert_not_called()

    def test_session_rotation_during_first_inference_blocks_second_quote_and_result(self):
        def rotate(_):
            self.ctx["grant_id"].return_value = b"other grant"
            return review()
        self.ctx["local_llm"].side_effect = rotate
        with self.assertRaises(PermissionError):
            self.run_compare()
        self.ctx["local_llm"].assert_called_once()
        self.ctx["unlocked"].return_value = False
        with self.assertRaises(PermissionError):
            self.run_compare()


if __name__ == "__main__":
    unittest.main()
