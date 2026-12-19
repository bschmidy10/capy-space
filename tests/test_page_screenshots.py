"""Every page of the web UI renders, light and dark, without script errors (tools/visual/shoot.cjs).

The pull-request workflow .github/workflows/page-screenshots.yml takes the same pictures at three window sizes from
the base and the head and flags what changed. This test is the quick part that runs with the rest of the suite.
"""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from PIL import Image

import test_capyplugins_ui as browser_fixture

ROOT = Path(__file__).resolve().parents[1]


class PageScreenshots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = browser_fixture.PluginsBrowserTests
        cls.runtime.setUpClass()

    def test_every_page_renders_in_both_themes(self):
        out = Path(tempfile.mkdtemp(prefix="capy-shots-"))
        run = subprocess.run([self.runtime.node, str(ROOT / "tools" / "visual" / "shoot.cjs"), "--out", str(out),
                              "--browser", self.runtime.config["browser"], "--sizes", "1024x720"],
                             env=self.runtime.env, capture_output=True, encoding="utf-8", timeout=600)
        self.assertEqual(run.returncode, 0, run.stderr or run.stdout)
        pages = json.loads((out / "manifest.json").read_text())["pages"]
        self.assertGreaterEqual(len(pages), 25)
        self.assertEqual({name: page["errors"] for name, page in pages.items() if page["errors"]}, {})
        for name in pages:
            for theme in ("light", "dark"):
                with self.subTest(page=name, theme=theme):
                    image = Image.open(out / f"{name}-{theme}-1024x720.png").convert("L")
                    low, high = image.getextrema()
                    self.assertGreater(high - low, 40, "The page looks blank")
                    corner = image.getpixel((1023, 0))
                    self.assertTrue(corner > 128 if theme == "light" else corner < 128, f"Not in the {theme} theme")


if __name__ == "__main__":
    unittest.main()
