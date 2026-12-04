"""Battery watt budget (powermodes.tick) against a plant fitted to the 2026-12-03 physical battery test:
draw = 5 + 3.3 * GHz^2 under a 6-core load, reported by Windows two 20 s ticks late. No power plans are written."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import power
import powermodes as pm


class WattBudget(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(pm, "STATE", tmp / "power_modes.json"))
        self.enterContext(patch.object(pm, "active_plan", return_value=pm.CAPY_PLAN))
        self.written = []
        self.enterContext(patch.object(pm, "write_plan", side_effect=lambda plan, ac, dc: self.written.append(dict(dc))))
        self.enterContext(patch.object(pm, "_pc", return_value=""))
        self.enterContext(patch.object(pm, "read", return_value={"dc": 0}))
        self.enterContext(patch.object(power, "_override", {"ac": False, "percent": 70, "saver": False}))
        self.enterContext(patch.dict(pm._loop, {"cap": None, "draw_w": None, "note": "", "hold": 0, "written": None}, clear=True))
        self.true_draw = []
        self.enterContext(patch.object(pm, "battery", side_effect=lambda: {
            "ac": power._override["ac"], "percent": power._override["percent"],
            "draw_w": self.true_draw[-3] if len(self.true_draw) >= 3 else 21.0, "left_wh": 40}))

    def run_ticks(self, n, mode="efficiency", budget=10.0, step_down=False):
        pm._save({**pm.DEFAULT, "mode": mode, "budget_w": budget, "step_down": step_down})
        caps = []
        for _ in range(n):
            pm.tick({})
            cap = pm._loop["cap"] or 2600
            caps.append(cap)
            self.true_draw.append(5 + 3.3 * (cap / 1000) ** 2)
        return caps

    def test_settles_near_the_budget_despite_late_readings(self):
        caps = self.run_ticks(30)
        tail = self.true_draw[-10:]
        self.assertTrue(all(8.5 <= d <= 10.5 for d in tail), tail)  # the old controller sat at 8.3 W on the floor
        self.assertGreater(caps[-1], 1000)

    def test_never_looser_than_the_modes_own_cap_after_a_step_down(self):
        self.run_ticks(12)
        power._override["percent"] = 12  # battery low: step down to Max battery saver (1.8 GHz cap)
        pm._save({**pm.DEFAULT, "mode": "efficiency", "budget_w": 10.0, "step_down": True})
        pm.tick({})
        self.assertLessEqual(self.written[-1]["freq_cap"] or 3400, pm.PRESETS["saver"]["dc"]["freq_cap"])

    def test_plugging_in_resets_the_loop(self):
        self.run_ticks(6)
        power._override["ac"] = True
        pm.tick({})
        self.assertIsNone(pm._loop["cap"])
        self.assertEqual(pm._loop["hold"], 0)


if __name__ == "__main__":
    unittest.main()
