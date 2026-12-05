"""Media jobs and tiles tested without loading models in the shared runner."""
import io
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import imagegen
import upscale


class TileModel:
    def get_inputs(self):
        return [type("Input", (), {"name":"pixels"})()]

    def run(self, outputs, feed):
        tile = feed["pixels"]
        assert tile.shape == (1,3,128,128)
        return [tile.repeat(4,axis=2).repeat(4,axis=3)]


class MediaQuality(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "requires macOS process options")
    def test_mac_image_job_selects_metal_and_saves_the_renderer_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "data").mkdir()
            out = root / "creations"
            fixture = root / "fixture.png"
            Image.new("RGB", (12, 12), "indigo").save(fixture)
            cli = root / "sd-cli"
            cli.write_text('#!/bin/sh\nwhile [ "$1" != -o ] && [ "$#" -gt 0 ]; do shift; done\ncp fixture.png "$2"\n')
            cli.chmod(0o700)
            weights = {kind: root / kind for kind in ("diffusion", "llm", "vae")}
            spawn = imagegen.subprocess.Popen

            def launch(*args, **kwargs):
                return spawn(*args, cwd=root, **kwargs)

            with patch.multiple(imagegen, ROOT=root, OUT_DIR=out, SD_CLI_METAL=cli, ZFILES=weights,
                                ZFILES_LIGHT=weights, JOBS={}), \
                    patch.object(imagegen.subprocess, "Popen", side_effect=launch) as popen:
                available = imagegen.capabilities()
                self.assertFalse(available["engines"]["fast"])
                self.assertFalse(available["engines"]["best"])
                self.assertIn("Download image models", available["setup"])
                for weight in weights.values():
                    weight.write_bytes(b"synthetic weights")
                job = imagegen.start_job("Indigo square", size=512, seed=17)
                self.assertEqual(job["engine"], "best")
                live = imagegen.JOBS[job["id"]]
                deadline = time.monotonic() + 4
                while live["status"] in ("queued", "running") and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(live["status"], "done", live.get("error"))
                result, = live["images"]
                self.assertEqual(result["device"], "Metal")
                self.assertNotIn("--backend", popen.call_args.args[0])
                with Image.open(out / result["name"]) as saved:
                    self.assertEqual(saved.info["Description"], "Indigo square")
                    self.assertEqual(saved.getpixel((0, 0)), (75, 0, 130))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS process options")
    def test_metal_failure_retries_on_cpu_and_keeps_cpu_for_the_batch(self):
        for failure in ("kill -SEGV $$", """printf "%s\\n" "[E] failed to initialize backend 'MTL'" >&2; exit 1"""):
            with self.subTest(mode=failure), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "data").mkdir()
                source = root / "fixture.png"
                Image.new("RGB", (12, 12), "plum").save(source)
                cli = root / "sd-cli"
                cli.write_text(
                    '#!/bin/sh\n'
                    'out=; cpu=0\n'
                    'while [ "$#" -gt 0 ]; do\n'
                    '  case "$1" in --backend) cpu=1; shift ;; -o) out="$2"; shift ;; esac\n'
                    '  shift\n'
                    'done\n'
                    f'[ "$cpu" = 1 ] || {{ {failure}; }}\n'
                    'cp fixture.png "$out"\n')
                cli.chmod(0o700)
                weights = {kind: root / kind for kind in ("diffusion", "llm", "vae")}
                for weight in weights.values():
                    weight.write_bytes(b"synthetic weights")
                spawn = imagegen.subprocess.Popen
                with patch.multiple(imagegen, ROOT=root, OUT_DIR=root / "creations", SD_CLI_METAL=cli, ZFILES=weights, JOBS={}), \
                        patch.object(imagegen.subprocess, "Popen", side_effect=lambda *a, **kw: spawn(*a, cwd=root, **kw)) as popen:
                    job = imagegen.start_job("Fixture", size=512, seed=41, count=2)
                    live = imagegen.JOBS[job["id"]]
                    deadline = time.monotonic() + 4
                    while live["status"] in ("queued", "running") and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertEqual(live["status"], "done", live.get("error"))
                    self.assertEqual([r["device"] for r in live["images"]], ["CPU (fallback)"] * 2)
                    self.assertEqual([r["seed"] for r in live["images"]], [41, 42])
                    self.assertEqual(["--backend" in c.args[0] for c in popen.call_args_list], [False, True, True])
                    self.assertEqual([item["id"] for item in imagegen.completed_jobs()], [job["id"]])

    def test_tile_edges_and_transparency_survive(self):
        rng = np.random.default_rng(812)
        with patch.object(upscale,"_session",return_value=(TileModel(),"fixture")):
            for width,height in ((1,1), (1,321), (325,1), (211,115), (99,25)):
                rgb = rng.integers(0,256,(height,width,3),dtype=np.uint8)
                image,info = upscale.upscale(Image.fromarray(rgb),4,"fast")
                self.assertTrue(np.array_equal(np.array(image),rgb.repeat(4,axis=0).repeat(4,axis=1)))
            index = Image.fromarray(np.array([[0,1],[0,1]],dtype=np.uint8)).convert("P")
            index.info["transparency"] = 0
            result,_ = upscale.upscale(index,2,"fast")
            self.assertEqual((result.mode,result.size,result.getchannel("A").getextrema()),("RGBA",(4,4),(0,255)))

    def test_invalid_input_does_not_load_model(self):
        with patch.object(upscale,"_session") as session, self.assertRaises(ValueError):
            upscale.upscale(Image.new("RGB",(32,32)),64,"fast")
        session.assert_not_called()

    def test_preview_waits_on_battery_and_can_be_cancelled(self):
        waiting = threading.Event()

        def battery():
            waiting.set()
            return {"ac": False}

        with patch.object(imagegen, "JOBS", {}), \
                patch.object(imagegen, "engines", return_value={"fast": True, "best": False}), \
                patch.object(imagegen, "_run_fast") as render, patch.object(imagegen.power, "status", side_effect=battery):
            start = imagegen.start_job("Fixture", on_ac=True, preview=True)
            self.assertTrue(waiting.wait(2))
            deadline = time.monotonic() + 3
            while imagegen.active_jobs()[0]["phase"] != "waiting for power" and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(imagegen.active_jobs(), [
                {"id": start["id"], "status": "queued", "phase": "waiting for power", "progress": 0.0}])
            self.assertEqual((start["size"], start["steps"], start["count"]), (512, 4, 1))
            self.assertEqual(imagegen.cancel(start["id"])["status"], "cancelled")
            self.assertEqual(imagegen.active_jobs(), [])
            render.assert_not_called()

    def test_clean_png_preserves_pixels_and_omits_creation_metadata(self):
        source = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("Description", "Private prompt")
        pixels = Image.new("RGBA", (3, 2), (32, 50, 120, 150))
        pixels.save(source, format="PNG", pnginfo=info)
        source.seek(0)
        with Image.open(io.BytesIO(imagegen.clean_png(source))) as saved:
            self.assertEqual(saved.tobytes(), pixels.tobytes())
            self.assertEqual(saved.info, {})

    def test_cancel_before_publication_and_repeated_cancel(self):
        reached, release = threading.Event(), threading.Event()
        def worker(job):
            reached.set()
            release.wait(2)
            imagegen._publish(job,Image.new("RGB",(8,8)),{"seed":1})
        with tempfile.TemporaryDirectory() as folder, patch.object(imagegen,"OUT_DIR",Path(folder)), \
             patch.object(imagegen,"JOBS",{}), patch.object(imagegen,"engines",return_value={"fast":True,"best":False}), \
             patch.object(imagegen,"_run_fast",worker):
            start=imagegen.start_job("fixture")
            self.assertTrue(reached.wait(2))
            try:
                self.assertEqual(imagegen.cancel(start["id"])["status"],"cancelled")
                self.assertEqual(imagegen.cancel(start["id"])["status"],"cancelled")
            finally:
                release.set()
            deadline=time.monotonic()+3
            job=imagegen.JOBS[start["id"]]
            while "seconds" not in job and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertIn("seconds",job)
            self.assertEqual((job["status"],job["images"]),("cancelled",[]))
            self.assertFalse(list(Path(folder).iterdir()))

    def test_same_seed_preserves_both_creations(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(imagegen,"OUT_DIR",Path(folder)):
            names=[imagegen._save(Image.new("RGB",(3,3),colour),"demo",{"seed":42}) for colour in ("red","blue")]
            self.assertNotEqual(*names)
            with Image.open(Path(folder)/names[0]) as first, Image.open(Path(folder)/names[1]) as second:
                self.assertEqual((first.getpixel((0,0)),second.getpixel((0,0))),((255,0,0),(0,0,255)))
