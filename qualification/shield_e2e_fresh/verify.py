"""Recheck frozen evidence without opening the app or starting the offline model."""
from base64 import b64decode
import hashlib
from io import BytesIO
import json
from pathlib import Path
import winreg

from PIL import Image, ImageChops
from fixtures import PORTRAIT_PROMPT
from summarize import OUT, summarize


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(name):
    return json.loads((OUT/name).read_text(encoding="utf-8"))


def verify():
    main = read("benchmark.json")
    residual = read("residual-approval.json")
    assert read("summary.json") == summarize(main)
    for name, entry in main["images"].items():
        assert sha((OUT/(name+"-input.png")).read_bytes()) == entry["source_sha256"]
        assert sha((OUT/(name+"-review.png")).read_bytes()) == entry["preview_png_sha256"]
    for entry in [*main["wire"], dict(residual, case="shield-off-residual")]:
        body = (OUT/(entry["case"]+".body.json")).read_bytes()
        assert sha(body) == entry["sha256"] and len(body) == entry["bytes"]
    parts = read("shield-off-residual.body.json")["messages"][0]["content"]
    image = b64decode(parts[0]["image_url"]["url"].split(",", 1)[1], validate=True)
    assert image == (OUT/"screen-sideways-review.png").read_bytes()
    assert parts[1]["text"] == main["text"]["linebreak"]["input"]
    with Image.open(BytesIO(image)) as reviewed, Image.open(OUT/"screen-sideways-input.png") as source:
        assert source.size == reviewed.size
        assert ImageChops.difference(source.convert("RGB"), reviewed.convert("RGB")).getbbox() is None
    assert main["final_isolated_policy"] == {"enabled": True, "healthy": True}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as cpu:
        hardware = winreg.QueryValueEx(cpu, "ProcessorNameString")[0].strip()
    root = OUT.parents[2]
    files = ["app/myrecall.py", "app/capyshield.py", "app/shieldpolicy.py", "app/shieldredaction.py",
             "app/shieldimage.py", "app/shieldfaces.py", "app/shieldfaces.ps1", "app/trustedlocal.py",
             "app/sd15.py", "app/web/capyshield.js", "app/web/shieldimage.js"]
    manifest = dict(cpu=hardware, portrait=read("portrait-generation.json"), prompt=PORTRAIT_PROMPT,
                    negative_prompt="text, letters, frame, collage, multiple people, blurry",
                    portrait_sha256=sha((OUT/"synthetic-portrait.png").read_bytes()),
                    installed_source_sha256_at_verification={f: sha((root/f).read_bytes()) for f in files})
    (OUT/"provenance.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("Verified all six input/review pairs, three wire captures, residual pixels/text and summary.")


if __name__ == "__main__":
    verify()
