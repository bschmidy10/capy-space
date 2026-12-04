"""Local diagram geometry and model-envelope regressions using only generated pixels and fixture stores."""
from contextlib import closing
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

import test_attachments as fixture

attachments = fixture.attachments


def drawing(points=None, *, size=(300, 200), background=(237, 230, 206), ink=(50, 26, 157), width=3):
    image = Image.new("RGB", size, background)
    if points:
        ImageDraw.Draw(image).line(points, fill=ink, width=width)
    return image


def encoded(image, fmt="PNG", **options):
    with BytesIO() as stream:
        image.save(stream, format=fmt, **options)
        return stream.getvalue()


class StrokeMeasurements(unittest.TestCase):
    def test_axis_sign_color_and_position(self):
        for first, last, expected, width, regions, relative in [
            ((8, 95), (99, 12), "slopes up from left to right", 1, ("middle left", "upper left"), "right end is higher"),
            ((25, 48), (218, 171), "slopes down from left to right", 4, ("upper left", "lower right"), "left end is higher"),
            ((155, 41), (156, 179), "slopes down from left to right", 2, ("upper center", "lower center"), "right end is lower"),
            ((123, 188), (123, 96), "vertical", 3, ("center", "lower center"), "top end is directly above"),
            ((291, 33), (165, 33), "horizontal", 5, ("upper center", "upper right"), "at the same height"),
        ]:
            with self.subTest(points=(first, last)):
                ink = (196, 229, 51)
                image = drawing([first, last], background=(19, 45, 93), ink=ink, width=width)
                stroke, = attachments._diagram_strokes(image)
                self.assertEqual(stroke["orientation"], expected)
                self.assertEqual(stroke["stroke_rgb"], list(ink))
                ends = ("top end", "bottom end") if expected == "vertical" else ("left end", "right end")
                self.assertEqual(stroke["approximate_regions"], dict(zip(ends, regions)))
                self.assertIn(relative, stroke["endpoint_relationship"].lower())

    def test_distinct_strokes_and_unrelated_filled_shapes(self):
        image = drawing([(32, 16), (92, 85)])
        draw = ImageDraw.Draw(image)
        draw.line([(141, 148), (265, 112)], fill=(240, 45, 29), width=3)
        draw.rectangle((99, 22, 130, 50), fill=(45, 155, 22))
        draw.ellipse((45, 128, 85, 168), fill=(22, 55, 184))
        strokes = attachments._diagram_strokes(image)
        self.assertEqual([(r["stroke_rgb"], r["orientation"]) for r in strokes],
                         [([50, 26, 157], "slopes down from left to right"),
                          ([240, 45, 29], "slopes up from left to right")])

    def test_no_measurement_for_ambiguous_or_textured_shapes(self):
        broken = drawing([(10, 80), (99, 80)])
        ImageDraw.Draw(broken).line([(110, 80), (255, 80)], fill="black", width=4)
        crossed = drawing([(30, 150), (240, 55)])
        ImageDraw.Draw(crossed).line([(30, 55), (240, 150)], fill="navy", width=2)
        arc = drawing()
        ImageDraw.Draw(arc).arc((8, 40, 290, 168), 190, 344, fill="black", width=3)
        fork = drawing([(12, 150), (260, 25)])
        ImageDraw.Draw(fork).line([(131, 90), (226, 122)], fill="black", width=3)
        textured = drawing([(25, 183), (260, 125)])
        noise = np.random.default_rng(11).integers(0, 256, (70, 90, 3), dtype=np.uint8)
        textured.paste(Image.fromarray(noise), (30, 12))
        ramp = np.linspace(20, 170, 300, dtype=np.uint8)
        gradient = Image.fromarray(np.tile(ramp, (200, 1))).convert("RGB")
        ImageDraw.Draw(gradient).line([(25, 50), (230, 140)], fill="white", width=3)
        for label, image in [("broken", broken), ("crossed", crossed), ("curved", arc), ("branched", fork),
                             ("photo inset", textured), ("gradient", gradient), ("blank", drawing()),
                             ("short", drawing([(40, 40), (47, 51)]))]:
            with self.subTest(image=label):
                self.assertEqual(attachments._diagram_strokes(image), [])

    def test_exif_and_transparency_before_jpeg_encoding(self):
        image = drawing([(32, 121), (162, 37)], width=5)
        exif = Image.Exif()
        exif[274] = 2  # mirror left/right when viewed
        _, strokes = attachments._pixels(encoded(image, "JPEG", exif=exif, quality=95), "JPEG", "Which way?")
        self.assertEqual([s["orientation"] for s in strokes], ["slopes down from left to right"])
        alpha = Image.new("RGBA", (1800, 900), (0, 0, 0, 0))
        draw = ImageDraw.Draw(alpha)
        draw.line([(300, 750), (1550, 140)], fill=(35, 120, 92, 255), width=11)
        _, strokes = attachments._pixels(encoded(alpha), "PNG", "Is the stroke slanted?")
        self.assertEqual([s["orientation"] for s in strokes], ["slopes up from left to right"])


class ModelEvidence(unittest.TestCase):
    def setUp(self):
        self.http = fixture.AttachmentTests()
        self.addCleanup(self.http.doCleanups)
        self.http.setUp()

    def test_multipart_evidence_matches_image_and_question(self):
        http = self.http
        up, _ = http.find("First.png", encoded(drawing([(24, 140), (248, 69)])))
        down, _ = http.find("Second.png", encoded(drawing([(61, 42), (263, 102)])))
        text, _ = http.find("Note.txt", b"Synthetic description")
        body = {"question": "What does the note say, and which way does each line slope?",
                "attachments": [down, text, up]}
        status, answer = http.send(body)
        self.assertEqual((status, json.loads(answer)), (200, {"answer": "Fixture answer."}))
        messages = http.model.call_args.args[5]
        header, *images = messages[1]["content"]
        self.assertTrue(all(p["image_url"]["url"].startswith("data:image/jpeg;base64,") for p in images))
        self.assertEqual(len(images), 2)
        second, note, first = json.loads(header["text"])["attachments"]
        self.assertEqual((second["image_number"], first["image_number"]), (1, 2))
        self.assertEqual((second["name"], first["name"]), ("Second.png", "First.png"))
        self.assertEqual(second["measured_strokes"][0]["orientation"], "slopes down from left to right")
        self.assertEqual(first["measured_strokes"][0]["orientation"], "slopes up from left to right")
        self.assertNotIn("measured_strokes", note)
        self.assertIn("endpoint_relationship", messages[0]["content"])
        self.assertEqual(first["measured_strokes"][0]["endpoint_relationship"],
                         "The right end is higher and the left end is lower.")
        self.assertEqual(second["measured_strokes"][0]["endpoint_relationship"],
                         "The left end is higher and the right end is lower.")
        with patch.object(attachments, "_diagram_strokes", side_effect=AssertionError("unexpected analysis")):
            self.assertEqual(http.ask(up, "What colors are present?")[0], 200)
            self.assertNotIn("measured_strokes", http.model_input()[0])

    def test_direct_height_question_gets_literal_relationship_and_no_coordinate_pairs(self):
        http = self.http
        image = drawing([(154, 152), (253, 84)])
        ref, _ = http.find("Segment.png", encoded(image))
        for question in ("Which endpoint is higher?", "Which is lower, the left or right end?"):
            with self.subTest(question=question):
                self.assertEqual(http.ask(ref, question)[0], 200)
                material, _ = http.model_input()
                self.assertEqual(material["measured_strokes"], [{
                    "orientation": "slopes up from left to right",
                    "endpoint_relationship": "The right end is higher and the left end is lower.",
                    "approximate_regions": {"left end": "lower center", "right end": "middle right"},
                    "stroke_rgb": [50, 26, 157],
                }])

    def test_clip_and_saved_moment_use_only_their_own_pixels_and_grant(self):
        http = self.http
        clip = http.record("image", "Diagram", encoded(drawing([(33, 55), (243, 55)])))
        (http.frames / "fixture.bin").write_bytes(encoded(drawing([(63, 34), (63, 178)]), "WEBP", lossless=True))
        with closing(fixture.mr.db()) as db, db:
            db.execute("INSERT INTO frames(id,ts,path,text,title) VALUES(5,1.25,'fixture','Synthetic OCR','Test')")
        moment = {"kind": "moment", "id": 5, "captured_at": 1.25}
        for ref, orientation in [(clip, "horizontal"), (moment, "vertical")]:
            self.assertEqual(http.ask(ref, "What is the line's orientation?")[0], 200)
            material, _ = http.model_input()
            self.assertEqual(material["measured_strokes"][0]["orientation"], orientation)
        http.model.reset_mock()
        def revoke(_image):
            http.grant = None
            return []
        with patch.object(attachments, "_diagram_strokes", side_effect=revoke):
            self.assertEqual(http.ask(clip, "What is the slope?")[0], 423)
        http.model.assert_not_called()
