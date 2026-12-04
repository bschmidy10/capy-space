"""Compare the two Windows projections with disposable rasters and the project's synthetic portrait."""
import asyncio
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import time
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
import clicktodo
import myrecall
import nativevision
import shieldfaces


def main():
    release = ROOT / "native/target/release"
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts/segoeui.ttf"), 32)
    page = Image.new("RGB", (550, 160), "white")
    draw = ImageDraw.Draw(page)
    draw.text((25, 12), "Blue canoe 42", font=font, fill="black")
    draw.text((25, 68), "Version 2.3", font=font, fill="black")
    sizes = []
    with patch.object(nativevision, "engine", return_value=nativevision._load(release / "capy_vision.dll")):
        for image in (page, page.transpose(Image.Transpose.ROTATE_90), page.convert("L"),
                      page.convert("RGBA"), Image.new("RGB", (280, 120), "white")):
            before = asyncio.run(myrecall._ocr_async(image))
            after = nativevision.lines(image)
            if before != after:
                raise AssertionError("OCR words, lines or geometry differ")
            assert nativevision.selection_lines(after) == asyncio.run(clicktodo._ocr_lines(image))
        words = " ".join(row["text"] for row in nativevision.lines(page)).lower()
        assert "blue canoe 42" in words and "2.3" in words, words
        for _ in range(7):
            start = time.perf_counter()
            asyncio.run(myrecall._ocr_async(page))
            middle = time.perf_counter()
            nativevision.lines(page)
            end = time.perf_counter()
            sizes.append(((middle-start)*1000, (end-middle)*1000))
    old = [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
           "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(ROOT / "app/shieldfaces.ps1")]
    new = [str(release / "capy-faces.exe")]
    portrait = ROOT / "qualification/shield_e2e_fresh/results/synthetic-portrait.png"
    with Image.open(portrait) as face:
        tests = [page, face.convert("RGB")]
    timings = []
    for i, im in enumerate(tests):
        times, replies = [], []
        for command in (old, new):
            with patch.object(shieldfaces, "_command", return_value=command):
                start = time.perf_counter()
                replies.append(shieldfaces.detect_faces(im))
                times.append(round(1000 * (time.perf_counter()-start), 1))
        assert replies[0] == replies[1]
        if i == 1:
            assert replies[1], "No positive detection on the synthetic portrait"
        timings.append(times)
    bad = subprocess.run(new, input=struct.pack("<2H", 2, 2) + b"short",
                         capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
    assert bad.returncode and bad.stdout == b""
    print("PASS: OCR text and word boxes match both original projections on five rasters.")
    print("Median OCR ms (original, Rust)", [round(statistics.median(g), 2) for g in zip(*sizes)])
    print("PASS: identical proposals on synthetic portrait and text image. Face ms (original, Rust)", timings)


if __name__ == "__main__":
    main()
