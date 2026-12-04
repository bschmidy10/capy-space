"""Synthetic geometry and final-wire authorization regressions."""
import base64
from io import BytesIO
import json
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import capyshield
import shieldocr
import shieldredaction


def word(text,x,y,w=12,h=7):
    return dict(text=text,x=x,y=y,w=w,h=h)


class FinalPixelTests(unittest.TestCase):
    def test_exact_cardinal_and_tilted_projection(self):
        for angle in (90,-90,180,9,-11):
            with self.subTest(angle=angle):
                size=(221,115)
                view=Image.new("L",size).rotate(angle,expand=True)
                token=word("badge",view.width//2-30,view.height//2-4,60,8)
                lines=shieldocr._map_lines([{"words":[token]}],size,size,view.size,angle)
                canvas=Image.new("L",size)
                for l,t,r,b in lines[0]["words"][0]["shield_boxes"]:
                    ImageDraw.Draw(canvas).rectangle((l,t,r-1,b-1),fill=255)
                c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
                for x in range(-27,28,2):
                    for y in (-3,0,3):
                        self.assertEqual(canvas.getpixel((round(size[0]/2+c*x-s*y),
                                                          round(size[1]/2+s*x+c*y))),255)
                self.assertEqual(canvas.getpixel((1,1)),0)

    def test_wrapped_fields_are_painted_without_model_matches(self):
        im=Image.new("RGB",(200,110),"white")
        lines=[{"words":row} for row in [
            [word("Recipient:",2,2),word("Daria",32,2)], [word("Kelwin",32,21)],
            [word("Address:",2,40),word("63",32,40),word("Alderline",51,40)],
            [word("Terrace",32,59)],[word("Stock:",2,80),word("Ivory",32,80)]]]
        prompts=[]
        def model(prompt):
            prompts.append(prompt)
            return "[]"
        self.assertEqual(shieldredaction._mask_document(im,lines,model,lambda:True),("",True))
        for xy in [(34,4),(34,23),(34,42),(54,42),(34,61)]:
            self.assertEqual(im.getpixel(xy),(0,0,0))
        for xy in [(5,4),(5,42),(34,82)]:
            self.assertEqual(im.getpixel(xy),(255,255,255))
        self.assertNotIn("Kelwin",prompts[0])
        self.assertNotIn("Alderline",prompts[0])

    def test_new_residual_or_failure_on_wire_pixels_withholds_custom_token(self):
        raw=BytesIO()
        im=Image.new("RGB",(32,32),"white")
        im.putpixel((1,1),(32,64,96))
        im.save(raw,"PNG")
        original=base64.b64encode(raw.getvalue()).decode()
        clean=[{"words":[word("Stock",3,3)]}]
        sensitive=[{"words":[word("new@example.invalid",3,3)]}]
        for last in (sensitive,[],RuntimeError("synthetic private diagnostic")):
            with self.subTest(last=type(last)), patch("shieldfaces.detect_faces",return_value=[]), \
                 patch.object(capyshield,"_pending",{}), patch.object(capyshield,"_connection") as network:
                reads=iter([clean,last])
                def recognize(_):
                    value=next(reads)
                    if isinstance(value,Exception):
                        raise value
                    return value
                ctx=dict(data=Path("fixture"),grant_id=lambda:b"fixture",unlocked=lambda:True,
                         shield_status=lambda:dict(enabled=False,healthy=True),shield_revision=lambda:"v1",
                         ocr_lines=recognize,local_llm=lambda _:"[]")
                p=capyshield.dispatch("custom-preview",dict(provider="openai",text="Review",image=original),ctx)
                self.assertEqual(p["image_verification"],"unverified")
                self.assertEqual((p["token"],p["send_allowed"],p["confirmable"]),(None,False,False))
                self.assertFalse(capyshield._pending)
                self.assertNotIn("diagnostic",p["image_notice"])
                parts=json.loads(p["body"])["messages"][0]["content"]
                final=base64.b64decode(parts[0]["image_url"]["url"].split(",")[1])
                self.assertEqual(Image.open(BytesIO(final)).tobytes(),im.tobytes())
                with self.assertRaises(ValueError):
                    capyshield.dispatch("confirm",{"token":None},ctx)
                network.assert_not_called()

    def test_verification_decodes_after_wire_downsampling(self):
        raw=BytesIO()
        Image.new("RGB",(1760,128),"white").save(raw,"PNG")
        sizes=[]
        def recognize(im):
            sizes.append(im.size)
            return []
        with patch("shieldfaces.detect_faces",return_value=[]):
            p=shieldredaction.prepare_image(base64.b64encode(raw.getvalue()).decode(),recognize)
        reviewed=Image.open(BytesIO(base64.b64decode(p["png_b64"])))
        self.assertEqual(sizes,[(1760,128),reviewed.size])
        self.assertEqual(p["verification"],"checked")
        self.assertEqual(reviewed.size,(1320,96))

    def test_positive_final_read_with_misplaced_box_over_black_still_blocks(self):
        image=Image.new("RGB",(32,32),"black")
        raw=BytesIO()
        image.save(raw,"PNG")
        stale=lambda _: [{"words":[word("private@example.invalid",1,1)]}]
        with patch("shieldfaces.detect_faces",return_value=[]):
            p=shieldredaction.prepare_image(base64.b64encode(raw.getvalue()).decode(),stale,local_llm=lambda _:"[]")
        self.assertEqual(p["verification"],"unverified")
        self.assertIn("more potentially identifying",p["notice"])


if __name__=="__main__":
    unittest.main()
