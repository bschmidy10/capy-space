"""The web UI and the Mac menu-bar hub share one set of design tokens (design/tokens.json)."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design_tokens  # noqa: E402

WEB = ROOT / "app" / "web"
HUB = [ROOT / "macos" / "Sources" / "CapySpace" / name
       for name in ("StatusPopover.swift", "MenuBarHubViews.swift", "ClipboardMenuView.swift")]


class DesignTokenTests(unittest.TestCase):
    def test_generated_files_are_current(self):
        for path, text in design_tokens.outputs(design_tokens.load()).items():
            with self.subTest(path=path.name):
                self.assertEqual(path.read_text(encoding="utf-8"), text,
                                 "Run python3 tools/design_tokens.py after editing design/tokens.json")

    def test_tokens_load_before_every_other_sheet(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        sheets = re.findall(r'<link rel="stylesheet" href="/([\w.-]+\.css)">', html)
        self.assertEqual(sheets[0], "tokens.css")
        self.assertEqual(sheets[-1], "theme.css")

    def test_theme_reads_shared_sizes_from_tokens(self):
        theme = (WEB / "theme.css").read_text(encoding="utf-8")
        root = theme.split(":root {", 1)[1].split("\n}", 1)[0]
        for name in ("--control-radius", "--field-radius", "--surface-radius", "--composer-radius",
                     "--control-height", "--field-height", "--type-label", "--type-page-title"):
            with self.subTest(name=name):
                self.assertRegex(root, rf"{name}: var\(--(radius|density|text-size)-[a-z-]+\);")
        self.assertIn("font-size: var(--answer-text-size)", theme)

    def test_menu_bar_hub_uses_the_shared_scale(self):
        sizes = {int(v) for v in design_tokens.load()["text"].values()}
        for path in HUB:
            source = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                raw = [m for m in re.findall(r"systemFont\(ofSize: (\d+)\b", source) if int(m) in sizes]
                self.assertEqual(raw, [], "use CapyDesign.TextSize for sizes on the shared scale")
                self.assertNotRegex(source, r"cornerRadius = (5|8|10|12|18)\n")
        self.assertIn("CapyDesign.Radius.large", HUB[0].read_text(encoding="utf-8"))

    def test_density_and_answer_size_are_preferences(self):
        sys.path.insert(0, str(ROOT / "app"))
        import myrecall
        self.assertEqual(myrecall.PREF_CHOICES["density"], tuple(design_tokens.DENSITIES))
        self.assertEqual(myrecall.PREF_CHOICES["text_size"], tuple(design_tokens.ANSWER_SIZES))
        self.assertEqual((myrecall.DEFAULT_CONFIG["density"], myrecall.DEFAULT_CONFIG["text_size"]), ("comfortable", "standard"))


if __name__ == "__main__":
    unittest.main()
