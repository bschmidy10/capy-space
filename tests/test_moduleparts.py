"""websearch is kept in several files (moduleparts): each load reads its own parts, and patches on it reach them."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"


class ModuleParts(unittest.TestCase):
    def load(self):
        sys.modules.pop("websearch", None)
        import websearch
        self.addCleanup(websearch.POOL.shutdown)
        self.addCleanup(websearch.STORE.c.close)
        return websearch

    def test_each_load_reads_its_own_parts_and_patches(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=folder, USERPROFILE=folder, MYRECALL_ROOT=folder))
        self.enterContext(patch.object(sys, "path", [str(APP), *sys.path]))
        self.enterContext(patch.dict(sys.modules))
        first, second = self.load(), self.load()
        self.assertIsNot(first.geocode, second.geocode)
        self.assertIs(first.geocode.__globals__["web"], first)
        self.assertIs(second.geocode.__globals__["web"], second)
        self.assertEqual(first.geocode.__module__, "websearch.webweather")
        self.enterContext(patch.object(first.shieldpolicy, "enabled", return_value=False))
        self.enterContext(patch.object(second._S, "get", side_effect=AssertionError("network")))
        with patch.object(first, "fetch", return_value={"results": []}) as fetch:
            self.assertIsNone(first.geocode("Nowhere Special"))
        fetch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
