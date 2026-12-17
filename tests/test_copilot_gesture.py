"""Exercise the actual F23 hook callback without sending keyboard input to the user's desktop."""
import ctypes
from pathlib import Path
import queue
import sys
import unittest
from unittest.mock import Mock, patch

if sys.platform != "win32":
    raise unittest.SkipTest("the Windows Copilot key hook; the Mac app has its own shortcuts")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import clicktodo
import hubwin


class CopilotGesture(unittest.TestCase):
    def test_tap_hold_repeat_and_delayed_timer(self):
        events = queue.Queue()
        timers = []
        clock = [0.0]
        hook = {}

        def new_timer(delay, callback):
            timer = Mock()
            self.assertEqual(delay, .350)
            timer.fire = callback
            timers.append(timer)
            return timer

        def install(kind, callback, module, thread):
            hook["callback"] = callback
            return 1

        key = hubwin.KBDLLHOOKSTRUCT(vkCode=hubwin.VK_F23)
        def press(message):
            self.assertEqual(hook["callback"](0, message, ctypes.addressof(key)), 1)

        def fixture_messages(*_):
            press(hubwin.WM_KEYUP)                     # stale release
            press(hubwin.WM_SYSKEYDOWN)
            clock[0] = .12
            press(hubwin.WM_SYSKEYUP)                  # short tap
            press(hubwin.WM_KEYDOWN)
            timers[0].fire()                           # stale timer from first tap
            press(hubwin.WM_KEYDOWN)                   # hardware auto-repeat
            clock[0] = .51
            timers[1].fire()                           # hold fires while still down
            self.assertEqual(list(events.queue), [("hub", None), ("toggle-active-mode", None)])
            press(hubwin.WM_KEYDOWN)
            press(hubwin.WM_KEYUP)
            press(hubwin.WM_KEYUP)
            press(hubwin.WM_KEYDOWN)
            clock[0] += .45
            press(hubwin.WM_KEYUP)                     # timer was late, release handles hold
            timers[2].fire()
            self.assertEqual(len(timers), 3)
            return 0

        with patch.object(hubwin.threading, "Timer", side_effect=new_timer), \
             patch.object(hubwin.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(hubwin.user32, "SetWindowsHookExW", side_effect=install), \
             patch.object(hubwin.user32, "GetMessageW", side_effect=fixture_messages), \
             patch.object(hubwin.user32, "UnhookWindowsHookEx"):
            hubwin.copilot_key_thread(events)
        self.assertEqual(list(events.queue), [("hub", None), ("toggle-active-mode", None),
                                               ("toggle-active-mode", None)])

    def test_hold_dispatch_calls_only_mode_endpoint(self):
        app = clicktodo.App.__new__(clicktodo.App)
        app.q, app.root = queue.Queue(), Mock()
        app.overlay = None
        app._api = Mock(side_effect=[{"enabled": True}, {"enabled": False}])
        app._pill, app._pill_hide = Mock(), Mock()

        def immediate(*, target, **_):
            return Mock(start=target)

        with patch.object(clicktodo.threading, "Thread", side_effect=immediate), \
             patch.object(hubwin, "is_hub_foreground", return_value=True), patch.object(hubwin, "hide_hub") as hide:
            for _ in range(2):
                app.q.put(("toggle-active-mode", None))
                app.poll()
        self.assertEqual([call.args for call in app._api.call_args_list], [("/api/active-overlay/toggle-mode", {})] * 2)
        self.assertEqual([call.args[0] for call in app._pill.call_args_list], ["Active Overlay on", "Active Overlay off"])
        hide.assert_called_once()
