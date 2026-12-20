"""Automatic reasoning must never silently override power or memory limits."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import chatroutes
import memguard
import power


class AdaptiveReasoningTests(unittest.TestCase):
    def test_only_fixed_writing_rules(self):
        self.assertIn("Prefer contractions", chatroutes.writing_guidance({"writing_style": 5}, "Draft an email"))
        self.assertEqual(chatroutes.writing_guidance({"writing_style": 5}, "What is 2+2?"), "")
        self.assertEqual(chatroutes.writing_guidance({"writing_style": "unsafe"}, "Write something"), "")

    def test_routing(self):
        info = dict(footprint_mb=240, soft_mb=2048, engines_mb={"chat": 2000})
        guard = Mock()
        guard.status.return_value = info

        def choose(q="Compare these options and evaluate their tradeoffs", enabled=True, available=True):
            return chatroutes.adaptive_reasoning({"llm_adaptive": enabled}, q, lambda: available)

        with patch.object(memguard, "GUARD", guard), patch.object(memguard, "total_memory", return_value=36*1024**3) as total, \
                patch.object(power, "mode", return_value="full") as mode, patch.object(power, "status", return_value={"ac": True}) as power_status:
            self.assertTrue(choose())
            self.assertFalse(choose("Write a short reply"))
            self.assertFalse(choose(enabled=False))
            self.assertFalse(choose(available=False))
            mode.return_value = "saver"
            self.assertFalse(choose())
            mode.return_value = "full"
            power_status.return_value = {"ac": False}
            self.assertFalse(choose())
            power_status.return_value = {"ac": True}
            total.return_value = 24*1024**3
            self.assertFalse(choose())
            total.return_value = 36*1024**3
            for value in (None, 2048, 5000):
                info["footprint_mb"] = value
                self.assertFalse(choose())

