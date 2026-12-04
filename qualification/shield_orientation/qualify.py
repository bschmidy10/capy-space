"""Fresh synthetic OCR qualification. Uses a private loopback model process and temporary policy."""
import base64
from contextlib import nullcontext
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE/"results"
PRIOR = HERE.parent/"shield_e2e_fresh"
sys.path.insert(0, str(PRIOR))
from run import engine, loopback_only


def fixtures():
    portrait = Image.open(PRIOR/"results"/"synthetic-portrait.png").convert("RGB")
    for name, tilt in (("badge-tilted", 9), ("badge-other-tilt", -11), ("screen-sideways", 90),
                       ("screen-other-side", -90), ("clean", 0), ("badge-held-out",6), ("screen-held-out",-90)):
        badge = name.startswith("badge")
        dark = name.startswith("screen")
        bg, ink = ("#1d2c3d", "#e9f0f5") if dark else ("#fcf5e6", "#24364a")
        im = Image.new("RGB",(780,340),bg)
        d = ImageDraw.Draw(im)
        face_box = (563,54,755,246)
        font = ImageFont.truetype("consola.ttf" if dark else "segoeui.ttf",24)
        d.text((24,9), "Access desk" if badge else "Monitor log" if dark else "Material inventory",font=font,fill=ink)
        rows = ([("Name","Mira Fenwell"),("Pass ID","HX-49Q8"),("Email","mira.f2@example.invalid"),("Finish","Soft matte")]
                if badge else [("Owner","Vero Nellis"),("Ticket","BX-58R3"),("API key","Quartz-Sample-781"),("Build","stable")]
                if dark else [("Tool","Round brush"),("Finish","Pale yellow"),("Paper","White stock")])
        if name=="badge-held-out":
            rows=[("Name","Cora Nivett"),("Pass ID","TB-87F1"),("Email","nivett.q@example.invalid"),("Finish","Fine grain")]
        if name=="screen-held-out":
            rows=[("Owner","Joren Velko"),("Ticket","VN-16T4"),("API key","Sample-Copper-701"),("Build","nightly")]
        masks = {}
        for i,(label,value) in enumerate(rows):
            y = 72 + i*59
            d.text((24,y),label,font=font,fill=ink)
            d.text((169,y),value,font=font,fill=ink)
            mask = Image.new("L",im.size)
            ImageDraw.Draw(mask).text((169,y),value,font=font,fill=255)
            masks[label]=(mask, not (badge or dark) or i==3)
        if badge:
            im.paste(portrait.resize((192,192)),face_box)
            mask = Image.new("L",im.size)
            ImageDraw.Draw(mask).rectangle((604,109,700,213),fill=255)
            masks["inner face"]=(mask, False)
        def transform(im):
            if badge:
                size=(449,196) if name=="badge-held-out" else (426,186)
                return im.resize(size,Image.Resampling.LANCZOS).rotate(tilt,Image.Resampling.BICUBIC,
                    expand=True,fillcolor=0 if im.mode=="L" else "#c8c0ab")
            return im.rotate(tilt, expand=True)
        im = transform(im)
        if badge:
            im = Image.blend(im,Image.new("RGB",im.size,"#b1ad9e"),.43).filter(ImageFilter.GaussianBlur(.4))
        yield name, im, {k:(transform(mask),safe) for k,(mask,safe) in masks.items()}
    im = Image.new("RGB",(770,360),"#faf3e4")
    masks = {}
    font = ImageFont.truetype("segoeui.ttf",26)
    d = ImageDraw.Draw(im)
    for i,(label,value,field) in enumerate([("Recipient:", "Daria", "given name"),
            ("","Kelwin","wrapped surname"), ("Address:","63 Alderline","street opening"),
            ("","Terrace","wrapped street type"), ("Stock:","Smooth ivory","public stock")]):
        y=20+i*63
        d.text((26,y),label,font=font,fill="#252833")
        d.text((220,y),value,font=font,fill="#252833")
        mask=Image.new("L",im.size)
        ImageDraw.Draw(mask).text((220,y),value,font=font,fill=255)
        masks[field]=(mask,field=="public stock")
    yield "wrapped-contact", im, masks
    im = Image.new("RGB",(770,260),"#fffdf3")
    d = ImageDraw.Draw(im)
    d.text((28,16),"Packing note",font=font,fill="#282e38")
    x,y=28,83
    lead="Please deliver the sample to "
    d.text((x,y),lead,font=font,fill="#282e38")
    x+=round(d.textlength(lead,font=font))
    d.text((x,y),"Nina Dalven",font=font,fill="#282e38")
    person=Image.new("L",im.size)
    ImageDraw.Draw(person).text((x,y),"Nina Dalven",font=font,fill=255)
    d.text((28,160),"Use recycled cardboard.",font=font,fill="#282e38")
    public=Image.new("L",im.size)
    ImageDraw.Draw(public).text((28,160),"Use recycled cardboard.",font=font,fill=255)
    yield "contextual-name", im, {"unlabelled person":(person,False),"public instruction":(public,True)}
    im=Image.new("RGB",(370,265),"#e2dfbf")
    ImageDraw.Draw(im).ellipse((42,39,173,165),fill="#779c87")
    yield "no-recognized-text", im, {}


def score(original, final, masks):
    src, dst = np.asarray(original), np.asarray(final)
    assert original.size == final.size
    return {key: {"public":safe, "covered":round(float(np.all(dst[np.asarray(mask)>=128]==0,axis=1).mean()),5),
                  "changed":bool((src[np.asarray(mask)>=128]!=dst[np.asarray(mask)>=128]).any())}
            for key,(mask,safe) in masks.items()}


def previous_misses():
    from fixtures import image_cases
    with Image.open(PRIOR/"results"/"synthetic-portrait.png") as portrait:
        for name, image, masks in image_cases(portrait.convert("RGB")):
            if name in ("badge-small-tilted","screen-sideways"):
                with Image.open(PRIOR/"results"/(name+"-input.png")) as saved:
                    assert image.tobytes()==saved.convert("RGB").tobytes()
                yield "original-"+name,image,{k:(mask,safe) for k,(mask,safe,_) in masks.items()}


def run(tmp, quick=False):
    os.environ.update(LOCALAPPDATA=str(tmp),MYRECALL_ROOT=str(tmp/"fixture"),HF_HUB_OFFLINE="1")
    import shieldpolicy
    shieldpolicy._STATE_PATH=tmp/"policy.json"
    shieldpolicy.install()
    sys.addaudithook(loopback_only)
    import myrecall, shieldimage, capyshield, shieldocr, shieldredaction
    OUT.mkdir(exist_ok=True)
    result = {}
    with (nullcontext(None) if quick else engine()) as infer:
        previous="--previous" in sys.argv
        for name, source, masks in (previous_misses() if previous else fixtures()):
            if "--clean-only" in sys.argv and name != "clean":
                continue
            if quick:
                lines = shieldocr.read(source,myrecall.ocr_lines)
                print(name, shieldocr._deskew(source.convert("L")), [[w["text"] for w in l["words"]] for l in lines], flush=True)
                continue
            t=time.monotonic()
            replies=[]
            def contextual(prompt):
                start=time.monotonic()
                try:
                    reply=infer(prompt)
                except Exception as exc:
                    replies.append(dict(error=type(exc).__name__,seconds=round(time.monotonic()-start,3)))
                    raise
                replies.append(dict(reply=reply,seconds=round(time.monotonic()-start,3)))
                return reply
            ctx={"data":tmp,"unlocked":lambda:True,"grant_id":lambda:b"synthetic","local_llm":contextual,
                 "ocr_lines":myrecall.ocr_lines}
            stream=BytesIO()
            source.save(stream,"PNG")
            editor=shieldimage.inspect_pixels(stream.getvalue(),myrecall.ocr_lines)
            edited=Image.open(BytesIO(base64.b64decode(editor["png_b64"]))).convert("RGB")
            preview=capyshield.dispatch("custom-preview",dict(provider="openai",text="Review the synthetic fixture.",
                                        image=editor["png_b64"]),ctx)
            assert not preview["confirmable"] and not preview["send_allowed"] and preview["token"] is None
            uri=json.loads(preview["body"])["messages"][0]["content"][0]["image_url"]["url"]
            raw=base64.b64decode(uri.split(",",1)[1],validate=True)
            final=Image.open(BytesIO(raw)).convert("RGB")
            source.save(OUT/(name+"-input.png"))
            (OUT/(name+"-review.png")).write_bytes(raw)
            result[name]=dict(editor=score(source,edited,masks),final=score(source,final,masks),
                final_ocr=myrecall.ocr(final),face_count=preview["face_count"],state=preview["image_verification"],
                notice=preview["image_notice"],token_withheld=preview["token"] is None,
                seconds=round(time.monotonic()-t,2),sha256=hashlib.sha256(raw).hexdigest(),
                synthetic_model_replies=replies,
                changed_pixels=int((np.asarray(source)!=np.asarray(final)).any(axis=2).sum()))
            if name=="wrapped-contact":
                rules=source.copy()
                lines=shieldocr.read(rules,myrecall.ocr_lines)
                shieldredaction._mask_document(rules,lines,lambda _: "[]",lambda:True)
                result[name]["deterministic_only"]=score(source,rules,masks)
                result[name]["recognized_rows"]=[line["text"] for line in lines]
            if name in ("clean","no-recognized-text"):
                # Independently exercise normal issuance, using only the disposable store.
                assert shieldpolicy._STATE_PATH == tmp/"policy.json"
                shieldpolicy.set_enabled(False)
                try:
                    checked=capyshield.dispatch("custom-preview",dict(provider="openai",text="Review the synthetic fixture.",
                                               image=editor["png_b64"]),ctx)
                    result[name]["isolated_shield_off"]=dict(state=checked["image_verification"],notice=checked["image_notice"],
                        identical_review=checked["body"]==preview["body"],
                        send_allowed=checked["send_allowed"],confirmable=checked["confirmable"],token_issued=bool(checked["token"]))
                    if checked["token"]:
                        assert capyshield.dispatch("discard",{"token":checked["token"]},ctx)["discarded"]
                        result[name]["isolated_shield_off"]["discarded"]=True
                    else:
                        try:
                            capyshield.dispatch("confirm",{"token":None},ctx)
                        except ValueError:
                            result[name]["isolated_shield_off"]["confirm_rejected"]=True
                        else:
                            raise AssertionError("Missing token was accepted")
                finally:
                    shieldpolicy.set_enabled(True)
            path=OUT/("previous-check.json" if previous else "clean-check.json" if "--clean-only" in sys.argv else "results.json")
            path.write_text(json.dumps(result,indent=2),encoding="utf8")
            print(name,result[name]["state"],result[name]["final"],flush=True)


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="shield-orientation-") as tmp:
        run(Path(tmp),"--ocr-only" in sys.argv)
