"""Synthetic, offline tests. Run venv/Scripts/python.exe -B tests/test_shieldimage.py."""
import base64
import json
import os
from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
import zlib

from PIL import Image, PngImagePlugin

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import shieldimage as shield


def encode(image, fmt="PNG", **options):
    buf = BytesIO()
    image.save(buf, fmt, **options)
    return buf.getvalue()


def word(text, x=5, y=5, w=15, h=6):
    return dict(text=text, x=x, y=y, w=w, h=h)


def line(*words):
    return {"text": " ".join(w["text"] for w in words), "words": list(words)}


def preview(result):
    return Image.open(BytesIO(base64.b64decode(result["png_b64"], validate=True)))


def chunks(raw):
    pos = 8
    while pos < len(raw):
        yield raw[pos + 4:pos + 8]
        pos += 12 + int.from_bytes(raw[pos:pos + 4], "big")


class PixelTests(unittest.TestCase):
    def setUp(self):
        self.raw = encode(Image.new("RGB", (120, 80), "white"))

    def test_reuses_secret_detection_and_handles_email_and_phone_words(self):
        lines = [
            line(word("password:", x=2), word("fabricated", x=24)),
            line(word("4111", 4, 18), word("1111", 23, 18), word("1111", 42, 18), word("1111", 61, 18)),
            line(word("test", 0, 30), word("@", 18, 30), word("example.invalid", 35, 30)),
            line(word("(202)", 2, 48), word("555-0100", 23, 48)),
            line(word("glpat-" + "a" * 20, 4, 64)),
        ]
        result = shield.inspect_pixels(self.raw, lambda _: lines)
        self.assertEqual(set(result), {"width", "height", "rects", "png_b64"})
        self.assertEqual((result["width"], result["height"]), (120, 80))
        self.assertEqual(len(result["rects"]), 5)
        with preview(result) as image:
            for x, y in ((25, 5), (60, 18), (0, 30), (47, 30), (35, 48), (6, 64)):
                self.assertEqual(image.getpixel((x, y)), (0, 0, 0))
            self.assertEqual(image.getpixel((5, 5)), (255, 255, 255))
            self.assertEqual(image.info, {})

    def test_private_key_block_and_clipped_fractional_box(self):
        lines = [line(word(s, -0.5, y, 12.1, 5.2)) for s, y in (
            ("-----BEGIN PRIVATE KEY-----", 1), ("sample", 22),
            ("-----END PRIVATE KEY-----", 79), ("ordinary", 45))]
        result = shield.inspect_pixels(self.raw, lambda _: lines)
        self.assertEqual(result["rects"], [
            dict(x=0, y=0, w=14, h=9), dict(x=0, y=20, w=14, h=10), dict(x=0, y=77, w=14, h=3)])

    def test_orientation_and_opaque_compositing_before_ocr_in_all_formats(self):
        original = Image.new("RGBA", (30, 20), (0, 128, 240, 0))
        original.paste((230, 0, 0, 255), (0, 0, 10, 10))
        original.paste((0, 0, 255, 128), (0, 10, 10, 20))
        exif = Image.Exif()
        exif[274], exif[270] = 6, "synthetic private caption"
        for fmt in ("PNG", "JPEG", "WEBP"):
            with self.subTest(fmt=fmt):
                source = original.convert("RGB") if fmt == "JPEG" else original
                raw = encode(source, fmt, exif=exif, icc_profile=b"synthetic profile")
                def ocr(image):
                    self.assertEqual((image.size, image.mode, image.info), ((20, 30), "RGB", {}))
                    if fmt != "JPEG":
                        self.assertEqual(image.getpixel((10, 20)), (255, 255, 255))
                        r, g, b = image.getpixel((3, 3))
                        self.assertTrue(115 <= r <= 140 and 115 <= g <= 140 and b >= 235)
                    self.assertGreater(image.getpixel((15, 3))[0], 190)
                    return [line(word("person@example.invalid", x=11, y=1, w=7, h=4))]
                result = shield.inspect_pixels(raw, ocr)
                data = base64.b64decode(result["png_b64"])
                self.assertEqual(set(chunks(data)), {b"IHDR", b"IDAT", b"IEND"})
                with preview(result) as image:
                    self.assertEqual(image.getpixel((15, 3)), (0, 0, 0))

    def test_transparent_palette_drops_hidden_color_and_source_text(self):
        palette = Image.new("P", (2, 1), 0)
        palette.putpalette([19, 23, 29, 251, 100, 50] + [0] * 762)
        palette.putpixel((1, 0), 1)
        info = PngImagePlugin.PngInfo()
        info.add_itxt("Comment", "synthetic secret in metadata", zip=True)
        result = shield.inspect_pixels(encode(palette, transparency=0, pnginfo=info), lambda _: [])
        self.assertEqual(result["rects"], [])
        with preview(result) as image:
            self.assertEqual(image.info, {})
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(image.getpixel((1, 0)), (251, 100, 50))

    def test_rejects_unsupported_empty_corrupt_and_animated_images_before_ocr(self):
        frames = [Image.new("RGB", (12, 8), color) for color in ("red", "blue")]
        cases = [b"", b"<svg></svg>", self.raw[:-14], encode(frames[0], "GIF"), encode(frames[0], "TIFF")]
        cases += [encode(frames[0], fmt, save_all=True, append_images=frames[1:], duration=20)
                  for fmt in ("PNG", "WEBP")]
        ocr = Mock()
        for raw in cases:
            with self.subTest(signature=raw[:10]), self.assertRaises(shield.ShieldImageError):
                shield.inspect_pixels(raw, ocr)
        ocr.assert_not_called()

    def test_png_transparency_keys_and_samples_at_nonstandard_bit_depths(self):
        def chunk(tag, payload):
            return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

        # Two pixels in one unfiltered row, each with a color-key transparency chunk.
        for depth, color, key, row, visible in [
            (2, 0, [1], bytes([0b01100000]), (170, 170, 170)),
            (16, 0, [0x0203], struct.pack(">HH", 0x0203, 0x8040), (128, 128, 128)),
            (16, 2, [0x0203, 0x5040, 0x3140], struct.pack(">6H", 0x0203, 0x5040, 0x3140,
                                                          0x4567, 0x78ab, 0xabcd), (69, 120, 171)),
        ]:
            with self.subTest(depth=depth, color=color):
                header = struct.pack(">IIBBBBB", 2, 1, depth, color, 0, 0, 0)
                trns = struct.pack(">" + "H" * len(key), *key)
                raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"tRNS", trns)
                       + chunk(b"IDAT", zlib.compress(b"\0" + row)) + chunk(b"IEND", b""))
                with preview(shield.inspect_pixels(raw, lambda _: [])) as image:
                    self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
                    self.assertEqual(image.getpixel((1, 0)), visible)

    def test_byte_pixel_and_axis_caps_and_early_webp_check(self):
        ocr = Mock()
        cases = [b"a" * (shield.MAX_BYTES + 1), encode(Image.new("1", (4097, 2))),
                 encode(Image.new("1", (2049, 2048)))]
        for raw in cases:
            with self.assertRaisesRegex(shield.ShieldImageError, "4096"):
                shield.inspect_pixels(raw, ocr)
        header = bytearray(30)
        header[:4], header[8:16], header[24:27] = b"RIFF", b"WEBPVP8X", (4096).to_bytes(3, "little")
        with patch.object(Image, "open") as decoder, self.assertRaisesRegex(shield.ShieldImageError, "4096"):
            shield.inspect_pixels(bytes(header), ocr)
        decoder.assert_not_called()
        ocr.assert_not_called()

    def test_ocr_errors_and_unusable_geometry_return_only_a_fixed_error(self):
        bad = [None, {}, [{"text": "sensitive", "words": []}], [line(word("sensitive", w=0))],
               [line(word("sensitive", x=float("nan")))], [line(word("sensitive", y=81))],
               [line(word("sensitive", h=float("inf")))]]
        for ocr in [Mock(side_effect=RuntimeError("synthetic private OCR content"))] + [Mock(return_value=v) for v in bad]:
            with self.assertRaisesRegex(shield.ShieldImageError, r"^Automatic masking could not finish\. Please try again\.$"):
                shield.inspect_pixels(self.raw, ocr)


# Use an installed Chromium over Playwright's local process pipe. There is no web
# server. The route response, input files and intercepted download are all synthetic.
_BROWSER_TEST = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({ executablePath: cfg.browser, headless: true,
    args: ["--disable-background-networking", "--disable-component-update", "--disable-sync",
           "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  try {
    const context = await browser.newContext({ offline: true, acceptDownloads: false });
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    const requests = [];
    page.on("request", r => requests.push(r.url()));
    await page.setContent('<main style="width:60px"></main>');
    await page.addScriptTag({path: cfg.js});
    await page.evaluate(data => {
      window.tasks = [];
      window.fetch = (url, opts) => new Promise(resolve => {
        tasks.push({ url, opts, reply: (ok = true) => resolve(ok ? Response.json(data) : Response.json(
          {error: "synthetic private server detail"}, {status: 400})) });
      });
      const makeUrl = URL.createObjectURL.bind(URL);
      URL.createObjectURL = blob => {
        const url = makeUrl(blob);
        if (blob.type === "image/jpeg") window.localJpegUrl = url;
        window.saved = blob;
        return url;
      };
      HTMLAnchorElement.prototype.click = function() { window.downloadName = this.download; };
      window.changes = 0;
      window.mountEditor = (initial = null, host = document.querySelector("main")) => {
        window.dispose = mountShieldImage(host, initial, () => { changes++; });
      };
      mountEditor();
    }, cfg.result);
    const select = () => page.locator("input[type=file]").setInputFiles({ name: "private-name.png",
      mimeType: "image/png", buffer: Buffer.from(cfg.raw, "base64") });
    const save = page.locator("[data-save]"), undo = page.locator("[data-undo]");
    const conceal = page.getByRole("button", {name: "Conceal entire image"});
    const state = () => page.evaluate(() => [dispose.hasImage(), dispose.ready()]);
    async function blocked(selected) {
      assert.deepEqual(await state(), [selected, false]);
      await assert.rejects(page.evaluate(() => dispose.snapshot()), /masked image/);
    }
    async function changes(action) {
      const before = await page.evaluate(() => window.changes);
      await action();
      await page.waitForFunction(n => window.changes > n, before);
    }
    // Pause the last async step, after the PNG encoder captured the old pixels.
    async function raceSnapshot(edit) {
      await page.evaluate(() => {
        const read = FileReader.prototype.readAsDataURL;
        FileReader.prototype.readAsDataURL = function(blob) {
          FileReader.prototype.readAsDataURL = read;
          window.finishRead = () => read.call(this, blob);
        };
        window.rejected = dispose.snapshot().then(() => false, () => true);
      });
      await page.waitForFunction(() => typeof window.finishRead === "function");
      await edit();
      assert.equal(await page.evaluate(() => {
        finishRead();
        delete window.finishRead;
        return window.rejected;
      }), true);
    }
    await blocked(false);
    await changes(select);
    await blocked(true);
    await changes(select);
    assert.deepEqual(await page.evaluate(() => {
      const {url, opts} = tasks[1];
      return [tasks[0].opts.signal.aborted, url, opts.method, opts.headers["X-MyRecall"],
              opts.headers["Content-Type"], opts.redirect, opts.mode, opts.cache, opts.body.name ?? null];
    }), [true, "/api/utilities/shield/image-preview", "POST", "1", "application/octet-stream",
         "error", "same-origin", "no-store", null]);
    await changes(() => page.evaluate(() => tasks[1].reply()));
    await save.waitFor({state:"visible"});
    await page.evaluate(() => tasks[0].reply(false));
    assert.equal(await save.isEnabled(), true);
    assert.deepEqual(await state(), [true, true]);
    const box = await page.locator("canvas").boundingBox();
    async function drag(x1, y1, x2, y2) {
      const canvas = page.locator("canvas");
      await canvas.scrollIntoViewIfNeeded();
      const box = await canvas.boundingBox();
      const x = n => box.x + n * box.width / cfg.result.width;
      const y = n => box.y + n * box.height / cfg.result.height;
      await page.mouse.move(x(x1), y(y1));
      await changes(() => page.mouse.down());
      await blocked(true);
      const dragging = await page.evaluate(() => window.changes);
      await page.mouse.move(x(x2), y(y2), {steps: 4});
      assert.equal(await page.evaluate(() => window.changes), dragging);
      await changes(() => page.mouse.up());
      assert.deepEqual(await state(), [true, true]);
    }
    const automaticOnly = await page.evaluate(() => dispose.snapshot());
    await page.mouse.move(box.x + 2, box.y + 2);
    await page.locator("canvas").evaluate(canvas => {
      canvas.addEventListener("pointerdown", event => { window.pointer = event.pointerId; }, {once: true});
    });
    await raceSnapshot(async () => {
      await changes(() => page.mouse.down());
      await page.mouse.move(box.x + 12, box.y + 8);
      await changes(async () => {
        await page.locator("canvas").evaluate(canvas => canvas.releasePointerCapture(window.pointer));
        await page.mouse.move(box.x + 14, box.y + 9);
      });
      await page.mouse.up();
    });
    assert.equal(await page.evaluate(() => dispose.snapshot()), automaticOnly);
    assert.equal(await undo.isEnabled(), false);
    await raceSnapshot(() => drag(70, 50, 40, 30));
    // A keyboard user can cover every pixel in one action, then restore the previous edits.
    const preceding = await page.evaluate(() => dispose.snapshot());
    await conceal.focus();
    await raceSnapshot(() => changes(() => page.keyboard.press("Space")));
    assert.equal(await conceal.isDisabled(), true);
    assert.equal(await undo.evaluate(el => el === document.activeElement), true);
    assert.equal(await page.evaluate(async () => {
      const preview = new Image();
      preview.src = "data:image/png;base64," + await dispose.snapshot();
      await preview.decode();
      const raster = document.createElement("canvas");
      raster.width = preview.width; raster.height = preview.height;
      const ctx = raster.getContext("2d");
      ctx.drawImage(preview, 0, 0);
      const pixels = ctx.getImageData(0, 0, raster.width, raster.height).data;
      return pixels.every((value, i) => value === (i % 4 === 3 ? 255 : 0));
    }), true);
    await page.keyboard.press("Enter");
    assert.equal(await page.evaluate(() => dispose.snapshot()), preceding);
    assert.equal(await conceal.isEnabled(), true);
    await drag(90, 65, 110, 75);
    await raceSnapshot(() => changes(() => undo.click()));
    await save.click();
    await page.waitForFunction(() => window.downloadName === "shield-image.png");
    const exported = await page.evaluate(async () => btoa(String.fromCharCode(...new Uint8Array(await saved.arrayBuffer()))));
    assert.equal(await page.evaluate(() => dispose.snapshot()), exported);
    // Hold both export paths across replacement. A failed selection still needs clearing.
    await raceSnapshot(async () => {
      await page.evaluate(() => {
        window.downloadName = "";
        const native = HTMLCanvasElement.prototype.toBlob;
        HTMLCanvasElement.prototype.toBlob = function(cb, type) {
          HTMLCanvasElement.prototype.toBlob = native;
          native.call(this, blob => { window.finish = () => cb(blob); }, type);
        };
      });
      await save.click();
      await page.waitForFunction(() => typeof window.finish === "function");
      await changes(select);
    });
    await changes(() => page.evaluate(() => { finish(); tasks[2].reply(false); }));
    await page.waitForFunction(() => document.querySelector("[role=status]").textContent.includes("could not finish"));
    assert.equal(await save.isEnabled(), false);
    await blocked(true);
    assert.equal(await page.locator("main").innerText().then(t => t.includes("private server detail")), false);
    await page.locator("input[type=file]").setInputFiles({name:"big.png", mimeType:"image/png", buffer:Buffer.alloc(8388609)});
    assert.equal(await page.evaluate(() => tasks.length), 3);
    assert.equal(await page.evaluate(() => window.downloadName), "");
    await blocked(true);
    await changes(() => page.locator("[data-clear]").click());
    await blocked(false);

    await page.evaluate(() => mountEditor("data:image/png;base64,AAAA"));
    await blocked(true);
    assert.equal(await page.evaluate(() => tasks.length), 3);
    await page.evaluate(jpeg => {
      const host = document.querySelector("main");
      host.remove();
      mountEditor("data:image/jpeg;base64," + jpeg, host);
      document.body.append(host);
    }, cfg.jpeg);
    await blocked(true);
    await page.waitForFunction(() => tasks.length === 4);
    await changes(() => page.evaluate(() => tasks[3].reply()));
    assert.equal(await undo.isEnabled(), false);
    const initial = await page.evaluate(() => dispose.snapshot());
    assert.equal(initial, automaticOnly);
    await raceSnapshot(async () => {
      await changes(select);
      await changes(() => page.evaluate(() => tasks[4].reply()));
      assert.deepEqual(await state(), [true, true]);
    });
    await raceSnapshot(() => changes(() => page.evaluate(() => {
      const host = document.querySelector("main");
      host.remove();
      if (dispose.ready()) throw new Error("Detached editor still ready");
      document.body.append(host);
    })));
    await blocked(false);
    await page.evaluate(() => mountEditor());
    await select();
    await changes(() => page.evaluate(() => tasks[5].reply()));
    await raceSnapshot(() => changes(() => page.evaluate(() => dispose())));
    await blocked(false);
    assert.equal(await page.locator("canvas").count(), 0);
    assert.deepEqual(requests, [await page.evaluate(() => window.localJpegUrl)]);
    process.stdout.write(exported);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


class EditorTests(unittest.TestCase):
    def test_offline_browser_export_undo_and_selection_lifecycle(self):
        node = shutil.which("node")
        browser = os.getenv("SHIELD_TEST_BROWSER") or shutil.which("chromium") or shutil.which("google-chrome")
        if not browser:
            edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
            browser = str(edge) if edge.is_file() else None
        if not node or not browser or subprocess.run(
            [node, "-e", "require.resolve('playwright')"], capture_output=True).returncode:
            self.skipTest("Needs local Node, Playwright (NODE_PATH) and Chromium (SHIELD_TEST_BROWSER)")
        info = PngImagePlugin.PngInfo()
        info.add_text("Description", "private synthetic comment")
        raw = encode(Image.new("RGB", (120, 80), "white"), pnginfo=info)
        result = shield.inspect_pixels(raw, lambda _: [line(word("demo@example.invalid"))])
        exif = Image.Exif()
        exif[270] = "synthetic JPEG caption"
        jpeg = encode(Image.new("RGB", (120, 80), "white"), "JPEG", exif=exif)
        config = dict(browser=browser, js=str(APP / "web" / "shieldimage.js"), result=result,
                      raw=base64.b64encode(raw).decode("ascii"), jpeg=base64.b64encode(jpeg).decode("ascii"))
        run = subprocess.run([node, "-e", _BROWSER_TEST], input=json.dumps(config), text=True,
                             capture_output=True, timeout=50)
        self.assertEqual(run.returncode, 0, run.stderr)
        data = base64.b64decode(run.stdout, validate=True)
        self.assertEqual(set(chunks(data)), {b"IHDR", b"IDAT", b"IEND"})
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.size, (120, 80))
            rgba = image.convert("RGBA")
            self.assertEqual(rgba.getextrema()[3], (255, 255))
            self.assertEqual(rgba.getpixel((10, 8)), (0, 0, 0, 255))  # automatic
            self.assertEqual(rgba.getpixel((55, 40)), (0, 0, 0, 255))  # retained manual
            self.assertEqual(rgba.getpixel((100, 70)), (255, 255, 255, 255))  # undone manual
            self.assertEqual(rgba.getpixel((39, 29)), (255, 255, 255, 255))


if __name__ == "__main__":
    unittest.main(verbosity=2)
