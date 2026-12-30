"""Exercise the actual F23 hook callback without sending keyboard input to the user's desktop."""
import ctypes
from pathlib import Path
import queue
import sys
import unittest
from unittest.mock import patch

if sys.platform != "win32":
    raise unittest.SkipTest("the Windows Copilot key hook; the Mac app has its own shortcuts")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import hubwin


class CopilotGesture(unittest.TestCase):
    def test_release_opens_the_hub_once_however_long_it_was_held(self):
        events, shown, hook = queue.Queue(), [], {}

        def install(kind, callback, module, thread):
            hook["callback"] = callback
            return 1

        key = hubwin.KBDLLHOOKSTRUCT(vkCode=hubwin.VK_F23)

        def press(message):
            self.assertEqual(hook["callback"](0, message, ctypes.addressof(key)), 1)

        def fixture_messages(*_):
            press(hubwin.WM_KEYUP)                     # stale release
            press(hubwin.WM_SYSKEYDOWN)
            press(hubwin.WM_SYSKEYUP)                  # short tap
            press(hubwin.WM_KEYDOWN)
            press(hubwin.WM_KEYDOWN)                   # hardware auto-repeat
            press(hubwin.WM_KEYUP)
            return 0

        class Immediate:
            def __init__(self, *, target, daemon):
                self.start = target

        with patch.object(hubwin.user32, "SetWindowsHookExW", side_effect=install), \
             patch.object(hubwin.user32, "GetMessageW", side_effect=fixture_messages), \
             patch.object(hubwin.user32, "UnhookWindowsHookEx"), \
             patch.object(hubwin.threading, "Thread", Immediate):
            hubwin.copilot_key_thread(events, on_down=lambda: shown.append(1))
        self.assertEqual(list(events.queue), [("hub", None), ("hub", None)])
        self.assertEqual(len(shown), 2)  # prepared once per press, not per repeat
