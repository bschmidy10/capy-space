"""Copied images are saved by default, like Maccy; an older install keeps the choice it had."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import myrecall as mr  # noqa: E402


class ClipboardImagesDefaultTests(unittest.TestCase):
    def load(self, saved):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.json"
            if saved is not None:
                path.write_text(json.dumps(saved), encoding="utf-8")
            with patch.object(mr, "CONFIG_PATH", path):
                return mr.load_config()

    def test_new_install_saves_copied_images(self):
        self.assertTrue(mr.clip_images_enabled(self.load(None)))

    def test_existing_choices_are_kept(self):
        self.assertFalse(mr.clip_images_enabled(self.load({"clipboard_images": False})))
        # Installs from before the separate image switch inherit their formatting choice, as before.
        self.assertFalse(mr.clip_images_enabled(self.load({"clipboard_media": False})))
        self.assertTrue(mr.clip_images_enabled(self.load({"clipboard_media": True})))


if __name__ == "__main__":
    unittest.main()
