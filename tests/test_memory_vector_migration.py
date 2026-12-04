"""Persisted memories remain usable when the local embedder changes dimension."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "app"))
import capymem


class MemoryVectors(unittest.TestCase):
    def test_different_non_latin_notes_have_distinct_keys(self):
        self.assertNotEqual(capymem._norm("Lives in 大阪."),capymem._norm("Lives in 東京."))
        self.assertNotEqual(capymem._norm("りんご"),capymem._norm("みかん"))

    def test_mixed_dimensions_refresh_retrieve_and_forget(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(capymem, "PATH",Path(folder)/"fixture.dat"), \
                patch.object(capymem, "_cache",{}), patch.object(capymem,"EMBED",return_value=[[1.,0.]]):
            first=capymem.add("Collects toy trains")
            self.assertEqual(first["vec"],[1.,0.])
            with patch.object(capymem,"EMBED",return_value=[[0.,0.,1.]]):
                second=capymem.add("Likes orange paint")
                self.assertNotEqual(first["id"],second["id"])
                with patch.object(capymem,"EMBED",return_value=[[1.,0.,0.]]):
                    self.assertEqual(capymem.relevant("toy trains",1)[0]["id"],first["id"])
                    refreshed=capymem.add("Collects toy trains")
                    self.assertEqual((refreshed["id"],refreshed["vec"]),(first["id"],[1.,0.,0.]))
                with patch.object(capymem,"EMBED",return_value=[[0.,1.,0.,0.]]):
                    self.assertEqual(capymem.forget_matching("orange paint"),["Likes orange paint."])
                self.assertEqual([x["id"] for x in capymem.load()["items"]],[first["id"]])
            for bad in ([float("nan"),0.],["x","y"],[],None):
                self.assertIsNone(capymem._similarity([1.,0.],bad))
