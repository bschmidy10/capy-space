"""What Capy asks a Mac browser, and when it doesn't ask at all."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import browser  # noqa: E402


class MacBrowser(unittest.TestCase):
    def test_safari_is_not_asked_for_an_address_that_wont_be_used(self):
        with patch.object(browser, "_osascript", return_value="https://example.org") as script:
            found = browser._mac_inspect("safari", True, True)
            self.assertTrue(found["private_unknown"])
            self.assertIsNone(found["url"])
            script.assert_not_called()
            found = browser._mac_inspect("safari", True, False)  # private windows allowed: the address decides
            self.assertEqual((found["url"], found["private_unknown"]), ("https://example.org", False))


if __name__ == "__main__":
    unittest.main()
