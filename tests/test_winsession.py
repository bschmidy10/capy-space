"""Session watcher regressions. Run venv/Scripts/python.exe -B tests/test_winsession.py."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
from queue import Queue
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import winsession as ws


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.events = []
        self.m = ws._Monitor(self.stop, lambda: self.events.append(("revoke", ws.check_available())),
                             lambda: self.events.append(("ready", ws.check_available())))
        self.enterContext(patch.object(ws, "_current", self.m))

    def test_identity_stable_only_within_one_verified_interval(self):
        self.assertIsNone(ws.check_available())
        state = (1, 2, 3)
        self.m.sample(state)
        first = ws.check_available()
        self.assertIsNotNone(first)
        self.m.sample(state)
        self.assertIs(first, ws.check_available())
        self.m.sample((1, 4, 3))  # missed disconnect/reconnect, new ConnectTime
        second = ws.check_available()
        self.assertIsNotNone(second)
        self.assertIsNot(first, second)
        self.assertEqual(self.events, [("ready", first), ("revoke", None), ("ready", second)])
        self.m.sample(None)
        self.assertIsNone(ws.check_available())

    def test_stalled_monitor_and_stop_fail_closed(self):
        with patch.object(ws.time, "monotonic", return_value=1):
            self.m.sample((1, 2, 3))
            old = ws.check_available()
        with patch.object(ws.time, "monotonic", return_value=1 + ws._MAX_AGE):
            self.assertIsNone(ws.check_available())
            self.m.sample((1, 2, 3))
            self.assertIsNotNone(ws.check_available())
            self.assertIs(ws.check_available(), old)
            self.assertEqual(self.events, [("ready", old)])
        self.stop.set()
        self.assertIsNone(ws.check_available())

    def test_disconnect_and_lock_are_independent(self):
        state = (1, 2, 3)
        self.m.sample(state)
        self.m.change(ws._LOCK)
        self.m.change(ws._REMOTE_DISCONNECT)
        self.m.change(ws._REMOTE_CONNECT)
        self.m.sample(state)
        self.assertIsNone(ws.check_available())
        self.m.change(ws._UNLOCK)
        self.m.sample(None)  # Windows has not confirmed the unlock yet.
        self.assertIsNone(ws.check_available())
        self.m.sample(state)
        self.assertIsNotNone(ws.check_available())


@unittest.skipUnless(sys.platform == "win32", "native Windows APIs")
class StateQueryTests(unittest.TestCase):
    def test_validates_native_response_and_frees_each_buffer(self):
        api = ws._Windows.__new__(ws._Windows)
        api.session = 4
        api.free = Mock()
        info = ws._InfoEx()
        info.level = 1
        info.data.session, info.data.state, info.data.flags, info.data.logon = 4, 0, 1, 5
        size = c.sizeof(info)

        def query(server, session, kind, output, length):
            self.assertIsNone(server)
            self.assertEqual((session, kind), (api.session, 25))
            c.cast(output, c.POINTER(c.c_void_p))[0] = c.addressof(info)
            c.cast(length, c.POINTER(w.DWORD))[0] = size
            return 1

        api.query = query
        self.assertEqual(api.state(), (5, 0, 0))
        for owner, field, value, error in (
            (info.data, "flags", 0, False), (info.data, "state", 4, False),
            (info, "level", 2, True), (info.data, "session", 7, True),
            (info.data, "flags", -1, True), (info.data, "state", 99, True),
            (info.data, "logon", 0, True),
        ):
            with self.subTest(field=field, value=value):
                before, old = api.free.call_count, getattr(owner, field)
                setattr(owner, field, value)
                if error:
                    with self.assertRaises(OSError):
                        api.state()
                else:
                    self.assertIsNone(api.state())
                setattr(owner, field, old)
                self.assertEqual(api.free.call_count, before + 1)
        size -= 1
        with self.assertRaises(OSError):
            api.state()
        self.assertEqual(api.free.call_count, 9)

    def test_real_process_session_query(self):
        # Read no names, session contents, or desktop information.
        state = ws._Windows().state()
        self.assertTrue(state is None or len(state) == 3)


@unittest.skipUnless(sys.platform == "win32", "native Windows message pump")
class NativeWatcherTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.events = Queue()
        self.errors = []
        self.api = ws._Windows()
        self.real_state = self.api.state
        self.api.state = Mock(return_value=(1, 2, 3))
        self.api.register = Mock(wraps=self.api.register)
        self.hwnds = []
        create = self.api.create

        def record_window(*args):
            hwnd = create(*args)
            self.hwnds.append(hwnd)
            return hwnd

        self.api.create = record_window
        self.enterContext(patch.object(ws, "_Windows", return_value=self.api))
        self.enterContext(patch.object(ws, "_POLL", 0.15))
        user32 = c.WinDLL("user32", use_last_error=True)
        self.post = ws._bind(user32, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.is_window = ws._bind(user32, "IsWindow", w.BOOL, w.HWND)
        self.visible = ws._bind(user32, "IsWindowVisible", w.BOOL, w.HWND)

    def start(self, ready=None):
        def report(kind):
            self.events.put((kind, ws.check_available()))

        def run():
            try:
                ws.watch(self.stop, lambda: report("revoke"), ready or (lambda: report("ready")))
            except BaseException as exc:
                self.errors.append(exc)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.addCleanup(self.finish)

    def finish(self):
        ws.request_stop(self.stop)
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive(), "monitor failed to return")
        self.assertFalse(self.errors, self.errors)
        self.assertIsNone(ws.check_available())
        self.assertFalse(any(self.is_window(hwnd) for hwnd in self.hwnds))

    def expect(self, kind):
        actual, token = self.events.get(timeout=5)
        self.assertEqual(actual, kind)
        if kind == "ready":
            self.assertIsNotNone(token)
        else:
            self.assertIsNone(token)
        return token

    def send(self, msg, wp, lp):
        self.assertTrue(self.post(self.hwnds[0], msg, wp, lp))

    def event(self, event, session=None):
        self.send(ws._WM_WTSSESSION_CHANGE, event, self.api.session if session is None else session)

    def returned(self):
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive(), "watcher required an external stop")

    def test_fast_lock_unlock_between_samples_changes_identity(self):
        with patch.object(ws, "_POLL", 60):
            self.start()
            first = self.expect("ready")
            self.assertEqual(self.api.register.call_args.args, (self.hwnds[0], 0))
            self.assertFalse(any(self.visible(hwnd) for hwnd in self.hwnds))
            self.event(ws._LOCK, self.api.session + 1)  # A different session.
            self.event(0x0F)  # DESKTOP_READY alone is not a lock/unlock boundary.
            self.event(ws._LOCK)
            self.event(ws._UNLOCK)
            self.expect("revoke")
            second = self.expect("ready")
            self.assertIsNot(first, second)
            ws.request_stop(self.stop)
            self.expect("revoke")

    def test_real_state_and_registration_together(self):
        if self.real_state() is None:
            self.skipTest("requires an already active, unlocked process session")
        self.api.state = self.real_state
        self.start()
        first = self.expect("ready")
        self.event(ws._LOCK)
        self.event(ws._UNLOCK)
        self.expect("revoke")
        self.assertIsNot(first, self.expect("ready"))

    def test_sent_notification_is_handled_inside_peekmessage(self):
        # A Windows sent message can invoke WndProc without appearing as a MSG.
        send = ws._bind(c.WinDLL("user32"), "SendMessageTimeoutW", w.LPARAM, w.HWND, w.UINT,
                        w.WPARAM, w.LPARAM, w.UINT, w.UINT, c.POINTER(c.c_size_t))
        self.start()
        first = self.expect("ready")
        result = c.c_size_t()
        for event, session in ((ws._LOCK, self.api.session + 1), (0x0F, self.api.session)):
            self.assertTrue(send(self.hwnds[0], ws._WM_WTSSESSION_CHANGE, event, session,
                                 2, 2000, c.byref(result)))
            self.assertIs(ws.check_available(), first)
        self.assertTrue(send(self.hwnds[0], ws._WM_WTSSESSION_CHANGE, ws._CONSOLE_DISCONNECT,
                             self.api.session, 2, 2000, c.byref(result)))
        self.expect("revoke")
        self.assertIsNone(ws.check_available())
        self.event(ws._CONSOLE_CONNECT)
        self.expect("ready")

    def test_logoff_revokes_and_returns(self):
        self.start()
        self.expect("ready")
        self.event(ws._LOGOFF)
        self.expect("revoke")
        self.returned()

    def test_shutdown_cancellation_and_committed_shutdown(self):
        self.start()
        first = self.expect("ready")
        self.send(ws._WM_QUERYENDSESSION, 0, 0)
        self.expect("revoke")
        self.send(ws._WM_ENDSESSION, 0, 0)
        self.assertIsNot(first, self.expect("ready"))
        self.send(ws._WM_ENDSESSION, 1, 0)
        self.expect("revoke")
        self.returned()

    def test_lost_registration_even_with_healthy_poll_revokes_and_returns(self):
        with patch.object(ws, "_AUDIT", 0.5):
            self.start()
            self.expect("ready")
            self.assertTrue(self.api.unregister(self.hwnds[0]))  # Only our private HWND.
            self.expect("revoke")
            self.returned()

    def test_audit_covers_primary_registration_check(self):
        unregister = self.api.unregister
        posted = threading.Event()

        def release(hwnd):
            ok = unregister(hwnd)
            if ok and hwnd == self.hwnds[0] and len(self.hwnds) == 2 and not posted.is_set():
                standby = self.hwnds[1]
                for event in (ws._LOCK, ws._UNLOCK):
                    if not self.post(standby, ws._WM_WTSSESSION_CHANGE, event, self.api.session):
                        raise c.WinError(c.get_last_error())
                posted.set()
            return ok

        self.api.unregister = release
        with patch.object(ws, "_AUDIT", 0.5):
            self.start()
            first = self.expect("ready")
            self.expect("revoke")
            self.assertIsNot(first, self.expect("ready"))
            self.assertTrue(posted.is_set())
            self.assertEqual(self.api.register.call_args.args, (self.hwnds[0], 0))

    def test_state_failure_revokes_and_returns(self):
        self.start()
        self.expect("ready")
        self.api.state.side_effect = OSError("WTS unavailable")
        self.expect("revoke")
        self.returned()

    def test_periodic_queries_detect_a_missed_lock(self):
        self.api.state.return_value = None
        initial = threading.Event()
        def sample():
            initial.set()
            return self.api.state.return_value

        self.api.state.side_effect = sample
        self.start()
        self.assertTrue(initial.wait(5))
        self.assertIsNone(ws.check_available())
        self.api.state.return_value = (1, 2, 3)
        self.expect("ready")
        self.api.state.return_value = None
        self.expect("revoke")

    def test_initial_registration_failure_never_ready(self):
        self.api.register.side_effect = OSError("registration failed")
        self.start()
        self.expect("revoke")
        self.returned()
        self.api.state.assert_not_called()

    def test_idle_wait_uses_poll_deadline_and_wakes_immediately_on_stop(self):
        entered_wait = threading.Event()
        real_wait = self.api.wait
        intervals = []

        def wait(count, handles, ms, mask, flags):
            intervals.append(ms)
            entered_wait.set()
            return real_wait(count, handles, ms, mask, flags)

        self.api.wait = wait
        with patch.object(ws, "_POLL", 60):
            self.start()
            self.expect("ready")
            self.assertTrue(entered_wait.wait(5))
            self.assertGreater(intervals[0], 50000)
            self.assertEqual(len(self.hwnds), 1)
            self.api.register.assert_called_once_with(self.hwnds[0], 0)
            ws.request_stop(self.stop)
            self.thread.join(1)
            self.assertFalse(self.thread.is_alive())

    def test_delayed_monitor_rechecks_subscription_and_recovers_same_identity(self):
        clock = Mock()
        elapsed = 0
        clock.monotonic.side_effect = lambda: time.monotonic() + elapsed
        self.enterContext(patch.object(ws, "time", clock))
        started, resume, recovered = (threading.Event() for _ in range(3))
        real_wait = self.api.wait

        def wait(*args):
            if resume.is_set() and ws.check_available() is not None:
                recovered.set()
            return real_wait(*args)

        def delayed_query():
            started.set()
            resume.wait(5)
            return (1, 2, 3)

        self.api.wait = wait
        self.start()
        first = self.expect("ready")
        self.api.state.side_effect = delayed_query
        self.assertTrue(started.wait(5))
        try:
            elapsed = ws._MAX_AGE + 1
            self.assertIsNone(ws.check_available())
        finally:
            resume.set()
        self.assertTrue(recovered.wait(5))
        self.assertIs(ws.check_available(), first)
        self.assertTrue(self.events.empty())
        self.assertGreater(self.api.register.call_count, 1)

    def test_late_query_drains_queued_lock_unlock_before_recovery(self):
        entered, release = threading.Event(), threading.Event()
        self.start()
        first = self.expect("ready")

        def delayed():
            entered.set()
            release.wait(5)
            return (1, 2, 3)

        self.api.state.side_effect = delayed
        self.assertTrue(entered.wait(5))
        try:
            with ws._guard:
                ws._current.expires = 0  # Simulate a scheduling gap past the TTL.
            self.assertIsNone(ws.check_available())
            self.event(ws._LOCK)
            self.event(ws._UNLOCK)
        finally:
            release.set()
        self.expect("revoke")
        self.assertIsNot(first, self.expect("ready"))

    def test_lost_window_revokes_and_returns(self):
        self.start()
        self.expect("ready")
        self.send(ws._WM_CLOSE, 0, 0)
        self.expect("revoke")
        self.returned()


if __name__ == "__main__":
    unittest.main()
