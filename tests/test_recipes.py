"""Saved "Do it for me" recipes: only verified runs are saved, sealed on disk, and a run is guided, not pre-approved."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import recipes


def seal(b):
    return b"S" + bytes(x ^ 0x5A for x in b)


def unseal(b):
    return bytes(x ^ 0x5A for x in b[1:])


RUN = {"task": "Open Notepad and write a shopping list", "outcome": "verified", "steps": [
    {"tool": "list_windows", "args": {}, "thought": "See what is open", "status": "ok"},
    {"tool": "open_app", "args": {"name": "Notepad"}, "thought": "Open Notepad", "status": "verified"},
    {"tool": "type_text", "args": {"text": "eggs, milk", "_label": "Text editor"}, "thought": "Type the list",
     "status": "verified"},
    {"tool": "click", "args": {"element": "e4"}, "thought": "Skipped by the user", "status": "skipped"},
    {"tool": "done", "args": {}, "thought": "", "status": "verified"}]}


class Recipes(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_save_list_run_guide_rename_delete(self):
        saved = recipes.save_run(self.data, RUN, "  Shopping   list ", seal, unseal)
        self.assertEqual(saved["name"], "Shopping list")
        self.assertEqual([s["tool"] for s in saved["steps"]], ["list_windows", "open_app", "type_text"])
        self.assertNotIn(b"Notepad", (self.data / "recipes.bin").read_bytes())
        full = recipes.get(self.data, saved["id"], unseal)
        self.assertEqual(full["steps"][2]["args"], {"text": "eggs, milk"}, "private (_) arguments are dropped")
        guide = recipes.guide(full["steps"])
        self.assertIn('2. open_app {"name": "Notepad"} (Open Notepad)', guide)
        self.assertIn("still approves each change", guide)
        recipes.mark_run(self.data, saved["id"], seal, unseal)
        self.assertEqual(recipes.list_recipes(self.data, unseal)[0]["runs"], 1)
        self.assertEqual(recipes.rename(self.data, saved["id"], "Groceries", seal, unseal)["name"], "Groceries")
        recipes.delete(self.data, saved["id"], seal, unseal)
        self.assertEqual(recipes.list_recipes(self.data, unseal), [])
        with self.assertRaises(KeyError):
            recipes.get(self.data, saved["id"], unseal)

    def test_only_verified_runs_with_steps_and_a_name(self):
        for status in ({**RUN, "outcome": "partial"}, {**RUN, "task": ""},
                       {**RUN, "steps": [{"tool": "done", "status": "verified"}]}):
            with self.assertRaises(ValueError):
                recipes.save_run(self.data, status, "Name", seal, unseal)
        with self.assertRaises(ValueError):
            recipes.save_run(self.data, RUN, " ", seal, unseal)
        with self.assertRaises(ValueError):
            recipes.save_run(self.data, RUN, "x" * 81, seal, unseal)

    def test_recipe_count_is_capped(self):
        for i in range(recipes.MAX_RECIPES):
            recipes.save_run(self.data, RUN, f"R{i}", seal, unseal)
        with self.assertRaises(ValueError):
            recipes.save_run(self.data, RUN, "One more", seal, unseal)


if __name__ == "__main__":
    unittest.main()
