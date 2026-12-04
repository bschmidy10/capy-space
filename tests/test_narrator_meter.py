"""Synthetic Narrator meter qualification. Never open Windows processes or audio devices."""
import ctypes as c
import importlib.util
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "qualification" / "narrator_meter.py"
spec = importlib.util.spec_from_file_location("narrator_meter", path)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@unittest.skipUnless(sys.platform == "win32", "Windows ABI fixture")
class NarratorMeterTests(unittest.TestCase):
    def test_process_identity(self):
        for who, folder, sid, session, waiting, expected in [
            ("Narrator.exe", "System32", 20, 1, 258, True),
            ("Other.exe", "System32", 20, 1, 258, False),
            ("Narrator.exe", "Temp", 20, 1, 258, False),
            ("Narrator.exe", "System32", 21, 1, 258, False),
            ("Narrator.exe", "System32", 20, 2, 258, False),
            ("Narrator.exe", "System32", 20, 1, 0, False),
        ]:
            def image(handle, flags, buf, length):
                buf.value = f"C:\\Windows\\{folder}\\{who}"
                return 1

            def directory(buf, size):
                buf.value = r"C:\Windows\System32"
                return len(buf.value)

            def token(handle, rights, out):
                self.assertEqual(rights, 8)
                out.contents.value = handle + 10
                return 1

            def info(handle, kind, buf, length, needed):
                handle = handle.value
                if kind == 12:
                    buf.contents.value = session if handle == 110 else 1
                    return 1
                self.assertEqual(kind, 1)
                if buf is None:
                    needed.contents.value = 64
                    return 0
                c.c_void_p.from_buffer(buf).value = sid if handle == 110 else 20
                return 1

            def open_process(rights, inherit, pid):
                self.assertEqual((rights, inherit, pid), (0x101000, False, 9876))
                return 100

            api = {"OpenProcess": open_process, "GetCurrentProcess": lambda: 101,
                   "QueryFullProcessImageNameW": image, "GetSystemDirectoryW": directory,
                   "OpenProcessToken": token, "GetTokenInformation": info,
                   "EqualSid": lambda a, b: a.value == b.value, "CloseHandle": lambda h: 1,
                   "WaitForSingleObject": lambda handle, delay: waiting}
            with self.subTest(who=who, folder=folder, sid=sid, session=session, waiting=waiting):
                with patch.object(probe, "bind", side_effect=lambda dll, name, *args: api[name]), ExitStack() as held:
                    alive = probe.verified_target(9876, held)
                    self.assertEqual(bool(alive and alive()), expected)

    def test_unverified_process_never_opens_audio(self):
        with patch.object(probe, "verified_target", return_value=None), patch.object(probe, "bind") as bind:
            self.assertEqual(probe.measure(42, 1), {"peak": None, "active": False, "no_session": True})
            bind.assert_not_called()

    def test_discovery_and_sampling(self):
        # Fifth session has the right owner but exposes no meter. All objects are fictitious.
        owners = {50: (0, 777), 51: (0x0889000D, 777), 52: (0, 9), 53: (-1, 777), 54: (0, 777)}
        metered, released, acquired = [], Counter(), Counter()

        def fake_call(obj, slot, *args):
            obj = obj.value
            if slot == 2:
                released[obj] += 1
                return 1
            result = args[-1].contents
            if (obj, slot) == (1, 3):
                self.assertEqual([x.value for x in args[:2]], [0, 1])  # render only
                ref = 2
            elif (obj, slot) in ((2, 3), (5, 3)):
                result.value = 1 if obj == 2 else len(owners)
                return 0
            elif (obj, slot) == (2, 4):
                ref = 3
            elif (obj, slot) == (3, 3):
                self.assertIs(args[0], probe.MANAGER)
                ref = 4
            elif (obj, slot) == (4, 5):
                ref = 5
            elif (obj, slot) == (5, 4):
                ref = 10 + args[0].value
            elif obj in range(10, 15) and slot == 0:
                if args[0] is probe.CONTROL:
                    ref = obj + 40
                else:
                    self.assertIs(args[0], probe.METER)
                    metered.append(obj)
                    if obj == 14:
                        return -1
                    ref = 99
            elif obj in owners and slot == 14:
                hr, result.value = owners[obj]
                return hr
            elif (obj, slot) in ((50, 3), (99, 3)):
                result.value = 1 if obj == 50 else 0.25
                return 0
            else:
                self.fail(f"unexpected interface or slot {(obj, slot)}")
            result.value = ref
            acquired[ref] += 1
            return 0

        now = [0.]
        def delay(secs):
            now[0] += secs

        with patch.object(probe, "call", side_effect=fake_call), patch.object(probe, "time") as clock:
            clock.monotonic.side_effect = lambda: now[0]
            clock.sleep.side_effect = delay
            self.assertEqual(probe.observe(c.c_void_p(1), 777, lambda: True, 1),
                             {"peak": 0.25, "active": True, "no_session": False})
        self.assertEqual(metered, [10, 14] * 2)
        self.assertEqual(released, acquired)

    def test_ownership_and_state_changes(self):
        for states, owners, alive, peak, expected in [
            ([2], [True], [True], [], None),  # expired
            ([0], [True, True], [True, True], [0.], (0., False)),
            ([1], [True, True], [True, True], [0.], (0., True)),
            ([1], [True, False], [True, True], [0.5], None),  # attribution changed
            ([1], [True], [True, False], [0.5], None),  # original process exited
            ([1], [True], [True], [float("nan")], None),
        ]:
            readings = iter(states + peak)
            def call(obj, slot, out):
                self.assertEqual(slot, 3)
                out.contents.value = next(readings)
                return 0
            with self.subTest(expected=expected), patch.object(probe, "call", side_effect=call):
                with patch.object(probe, "single_owner", side_effect=owners):
                    self.assertEqual(probe.sample(1, 2, 777, iter(alive).__next__), expected)

    def test_native_call_abi_with_in_memory_vtable(self):
        p = c.c_void_p
        callback = c.WINFUNCTYPE(probe.w.LONG, p, c.POINTER(probe.w.DWORD))
        def owner(this, out):
            out[0] = 777
            return 0
        get_pid = callback(owner)
        slots = (p * 15)()
        slots[14] = c.cast(get_pid, p)
        obj = c.pointer(c.cast(slots, c.POINTER(p)))
        self.assertTrue(probe.single_owner(c.cast(obj, p), 777))


if __name__ == "__main__":
    unittest.main()
