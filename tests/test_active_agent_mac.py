"""Active Overlay "Do it" on macOS: one approved Accessibility operation on the bound control. All synthetic."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import agent  # noqa: E402
import agent_mac  # noqa: E402
import activecontext  # noqa: E402


class FakeAX:
    """The few AXUIElement calls PointedControl makes, on dict-backed elements."""

    def __init__(self):
        self.calls = []

    def AXUIElementCopyAttributeValue(self, element, name, _):
        return (0, element[name]) if name in element else (-25205, None)

    def AXUIElementGetPid(self, element, _):
        return 0, element["pid"]

    def AXUIElementIsAttributeSettable(self, element, name, _):
        return 0, element.get("settable", False)

    def AXUIElementPerformAction(self, element, action):
        self.calls.append(("action", action))
        if element["AXRole"] == "AXCheckBox":
            element["AXValue"] = 1 - element["AXValue"]
        return 0

    def AXUIElementSetAttributeValue(self, element, name, value):
        self.calls.append(("set", name, value))
        element[name] = value
        return 0


class MacActiveAgentTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(root), MYRECALL_ROOT=str(root)))
        self.enterContext(patch.object(agent.shieldpolicy, "_STATE_PATH", root / "shield.json"))
        agent.shieldpolicy.set_enabled(False)
        self.enterContext(patch.object(agent, "MAC", True))
        self.enterContext(patch.object(agent.time, "sleep"))
        self.target = activecontext._Binding(hwnd=88, pid=22, x=140, y=90)
        self.front = 22
        self.changed = False
        self.element = {"AXRole": "AXTextField", "AXValue": "draft", "settable": True, "pid": 22}
        self.ax = FakeAX()
        self.control = agent_mac.PointedControl(ax=self.ax, appkit=Mock(), front_pid=lambda: self.front)
        self.plan = {"tool": "type_text", "args": {"id": "pointed", "text": "ready"}}
        self.capture = {"target": self.target, "source": "ax", "text": "draft",
                        "verify": self.verify, "resolve_element": self.resolve}
        self.ctx = {"active_mode": "act", "active_target": self.target, "active_context": self.capture,
                    "active_think": self.think, "locked": lambda: False}
        self.approval = threading.Event()
        request = agent.AgentRun._request

        def notify(run, pending):
            self.approval.set()
            return request(run, pending)
        self.enterContext(patch.object(agent.AgentRun, "_request", notify))
        forbidden = Mock(side_effect=AssertionError("unscoped desktop access"))
        for name in ("_execute", "_run", "_windows", "_init_desktop"):
            self.enterContext(patch.object(agent.AgentRun, name, forbidden))
        self.enterContext(patch.object(agent, "_with_pointed_uia", forbidden))

    def verify(self):
        if self.changed:
            raise PermissionError("changed")

    def resolve(self):
        self.verify()
        return self.element

    def think(self, system, messages):
        return json.dumps(self.plan)

    def run_and_approve(self, task="Replace this field with ready", approve=True):
        run = agent.AgentRun(task, self.ctx)
        self.assertIsInstance(run._pointed, agent._MacPointedAction)
        run._pointed.control = self.control
        self.addCleanup(lambda: (run.stop(), run._thread.join(2)))
        self.assertTrue(self.approval.wait(2))
        for _ in range(200):
            with run._lock:
                card = run.pending and run.pending.copy()
            if card:
                break
            run._thread.join(.005)
        self.assertTrue(run.decide(approve, decision_id=card["id"]))
        run._thread.join(2)
        self.assertFalse(run._thread.is_alive())
        return run

    def test_text_is_set_only_after_approval_and_read_back(self):
        run = self.run_and_approve()
        self.assertEqual([("set", "AXValue", "ready")], self.ax.calls)
        self.assertEqual("verified", run.outcome)

    def test_skipping_changes_nothing(self):
        run = self.run_and_approve(approve=False)
        self.assertEqual([], self.ax.calls)
        self.assertEqual("skipped", run.outcome)

    def test_checkbox_toggle_is_observed(self):
        self.element = {"AXRole": "AXCheckBox", "AXValue": 0, "pid": 22}
        self.plan = {"tool": "click", "args": {"id": "pointed"}}
        run = self.run_and_approve("Tick this box")
        self.assertEqual([("action", "AXPress")], self.ax.calls)
        self.assertEqual("verified", run.outcome)

    def test_plain_button_press_is_never_claimed_verified(self):
        self.element = {"AXRole": "AXButton", "pid": 22}
        self.plan = {"tool": "click", "args": {"id": "pointed"}}
        run = self.run_and_approve("Press this")
        self.assertEqual([("action", "AXPress")], self.ax.calls)
        self.assertEqual("partial", run.outcome)

    def scroll_view(self, value=0.0, settable=True):
        bar = {"AXRole": "AXScrollBar", "AXValue": value, "settable": settable, "pid": 22}
        area = {"AXRole": "AXScrollArea", "AXVerticalScrollBar": bar, "AXSize": (400, 300),
                "AXContents": [{"AXSize": (400, 3300)}], "pid": 22}
        self.element = {"AXRole": "AXStaticText", "AXParent": {"AXRole": "AXTextArea", "AXParent": area, "pid": 22},
                        "pid": 22}
        return bar

    def test_scroll_moves_the_pointed_scroll_view_about_a_screen_and_is_observed(self):
        bar = self.scroll_view(0.5)
        self.plan = {"tool": "scroll", "args": {"id": "pointed", "direction": "down"}}
        run = self.run_and_approve("Scroll down")
        self.assertEqual(1, len(self.ax.calls))
        self.assertEqual(("set", "AXValue"), self.ax.calls[0][:2])
        self.assertAlmostEqual(0.5 + 0.85 * 300 / 3000, bar["AXValue"])
        self.assertEqual("verified", run.outcome)

    def test_scroll_refusals_dispatch_nothing(self):
        for value, settable, direction, words in ((0.0, True, "up", "already at the top"),
                                                  (1.0, True, "down", "already at the bottom"),
                                                  (0.3, False, "down", "cannot scroll"),
                                                  (0.3, True, "left", "cannot scroll in that direction")):
            with self.subTest(direction=direction, value=value):
                self.ax.calls.clear()
                self.approval.clear()
                self.scroll_view(value, settable)
                self.plan = {"tool": "scroll", "args": {"id": "pointed", "direction": direction}}
                run = self.run_and_approve("Scroll")
                self.assertEqual([], self.ax.calls)
                self.assertEqual("refused", run.outcome)
                self.assertIn(words, run.summary)

    def test_scroll_never_reaches_past_the_controls_own_scroll_view(self):
        area = {"AXRole": "AXScrollArea", "AXVerticalScrollBar": {"AXRole": "AXScrollBar", "AXValue": 0.2,
                                                                  "settable": True, "pid": 22}, "pid": 22}
        node = {"AXRole": "AXGroup", "AXParent": area, "pid": 22}
        for _ in range(4):
            node = {"AXRole": "AXGroup", "AXParent": node, "pid": 22}
        self.element = node
        self.plan = {"tool": "scroll", "args": {"id": "pointed", "direction": "down"}}
        run = self.run_and_approve("Scroll down")
        self.assertEqual([], self.ax.calls)
        self.assertEqual("refused", run.outcome)

    def test_refusals_dispatch_nothing(self):
        cases = [({"AXRole": "AXSecureTextField", "settable": True, "pid": 22}, None),
                 ({"AXRole": "AXTextField", "AXSubrole": "AXSecureTextField", "settable": True, "pid": 22}, None),
                 ({"AXRole": "AXTextField", "settable": False, "pid": 22}, "read-only"),
                 ({"AXRole": "AXLink", "pid": 22}, "Links"),
                 ({"AXRole": "AXTextField", "AXEnabled": False, "settable": True, "pid": 22}, None),
                 ({"AXRole": "AXTextField", "settable": True, "pid": 99}, None)]
        for element, words in cases:
            with self.subTest(element=element):
                self.ax.calls.clear()
                self.approval.clear()
                self.element = element
                run = self.run_and_approve()
                self.assertEqual([], self.ax.calls)
                self.assertEqual("refused", run.outcome)
                if words:
                    self.assertIn(words, run.summary)

    def test_another_app_in_front_or_a_changed_target_stops_it(self):
        self.control.bring_forward = lambda pid: False
        run = self.run_and_approve()
        self.assertEqual([], self.ax.calls)
        self.assertEqual("refused", run.outcome)
        self.control = agent_mac.PointedControl(ax=self.ax, appkit=Mock(), front_pid=lambda: self.front)
        self.approval.clear()
        self.changed = True
        run = agent.AgentRun("Replace this field with ready", self.ctx)
        run._thread.join(2)
        self.assertEqual("refused", run.outcome)  # refused before any card
        self.assertEqual([], self.ax.calls)

    def test_image_only_context_cannot_act(self):
        self.capture["source"] = "image"
        run = agent.AgentRun("Replace this field with ready", self.ctx)
        run._thread.join(2)
        self.assertEqual("refused", run.outcome)


if __name__ == "__main__":
    unittest.main()
