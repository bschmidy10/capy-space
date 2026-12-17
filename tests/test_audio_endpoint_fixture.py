"""Exercise the release DLL with an injected PortAudio endpoint backed only by fixture memory."""
import ctypes as C
from pathlib import Path
import struct
import sys
from threading import Thread
import unittest
from unittest.mock import patch

if sys.platform != "win32":
    raise unittest.SkipTest("the Windows audio DLL (WASAPI)")

import numpy as np

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import voiceinput
from wasapi_loopback import LoopbackRecorder

DLL = APP.parent / "native/target/release/capy_audio.dll"
P, U, I, Q = C.c_void_p, C.c_uint32, C.c_int32, C.c_uint64
Ptr = C.POINTER


class Interface:
    """A test-owned COM object whose vtable and callbacks stay alive for the whole call."""
    def __init__(self, methods):
        self.references = 1
        self.calls = []
        methods = {0: (self.query, P, Ptr(P)), 1: (self.retain,), 2: (self.release,), **methods}
        self.functions = []
        self.table = (P * (max(methods) + 1))()
        for slot, (call, *types) in methods.items():
            fn = C.WINFUNCTYPE(I, P, *types)(lambda _, *args, call=call: call(*args))
            self.functions.append(fn)
            self.table[slot] = C.cast(fn, P)
        self.vptr = C.cast(self.table, P)
        self.address = C.addressof(self.vptr)

    def query(self, iid, result):
        return -2147467262  # E_NOINTERFACE

    def retain(self):
        self.references += 1
        return self.references

    def release(self):
        self.references -= 1
        return self.references

    def provide(self, target):
        target[0] = self.address
        self.retain()
        return 0


class Endpoint:
    def __init__(self, direction=1, failures=None):
        self.failures = failures or {}
        self.modes = []
        self.events = []
        self.released_frames = []
        self.lookup_indices = []
        self.direction = direction
        # Distinct stereo channels exercise actual WASAPI downmix and 48 -> 16 kHz conversion.
        t = np.arange(4800) * (2 * np.pi * 240 / 48000)
        self.stereo = np.column_stack([np.sin(t) * 0.25 + 0.125, np.sin(t) * 0.50]).astype("<f4")
        self.capture = Interface({3: (self.buffer, Ptr(P), Ptr(U), Ptr(U), Ptr(Q), Ptr(Q)),
                                  4: (self.release_buffer, U), 5: (lambda n: self.assign(n, 4800), Ptr(U))})
        self.client = Interface({
            3: (self.initialize, I, U, C.c_int64, C.c_int64, P, P),
            4: (lambda n: self.assign(n, 4800), Ptr(U)), 8: (self.mix, Ptr(P)),
            10: (self.event("start"),), 11: (self.event("stop"),), 13: (self.event("set-event"), P),
            14: (lambda iid, result: self.capture.provide(result), P, Ptr(P)),
        })
        self.endpoint = Interface({3: (lambda result: self.assign(result, direction), Ptr(I))})
        self.device = Interface({0: (lambda iid, result: self.endpoint.provide(result), P, Ptr(P)),
                                 3: (lambda iid, ctx, params, result: self.client.provide(result), P, U, P, Ptr(P))})
        self.lookup = C.CFUNCTYPE(I, I, Ptr(P))(self.selected)

    @staticmethod
    def assign(result, value):
        result[0] = value
        return 0

    def event(self, name):
        def record(*args):
            self.events.append(name)
            errors = self.failures.get(name)
            return errors.pop(0) if errors else 0
        return record

    def initialize(self, share, flags, duration, period, fmt, session):
        self.modes.append((share, flags, duration, period))
        return self.event("initialize")()

    def selected(self, index, target):
        self.lookup_indices.append(index)
        return self.assign(target, self.device.address)  # PortAudio retains ownership.

    def mix(self, result):
        raw = struct.pack("<HHIIHHH", 3, 2, 48000, 384000, 8, 32, 0)  # WAVE_FORMAT_IEEE_FLOAT
        ole = C.WinDLL("ole32", winmode=0x800)
        ole.CoTaskMemAlloc.argtypes = (C.c_size_t,)
        ole.CoTaskMemAlloc.restype = P
        mem = ole.CoTaskMemAlloc(len(raw))
        C.memmove(mem, raw, len(raw))
        return self.assign(result, mem)

    def buffer(self, data, frames, flags, position, timestamp):
        data[0] = self.stereo.ctypes.data
        frames[0], flags[0], position[0] = 4800, 0, 0
        return 0

    def release_buffer(self, frames):
        self.released_frames.append(frames)
        return 0


@unittest.skipUnless(sys.platform == "win32" and DLL.is_file(), "Build the native audio DLL")
class EndpointTests(unittest.TestCase):
    def capture(self, endpoint, sta=False, com_after=None):
        seen, errors = [], []
        def run():
            ole = C.WinDLL("ole32", winmode=0x800)
            if sta:  # the thread already has COM in a single-threaded apartment (as PortAudio leaves it)
                self.assertEqual(ole.CoInitializeEx(None, 2), 0)
            try:
                voiceinput._native_capture(0, (19, C.cast(endpoint.lookup, P)), lambda: True,
                                           lambda: endpoint.events.append("ready"),
                                           lambda pcm, gap: seen.append((pcm, gap)) is not None)
            except Exception as exc:
                errors.append(exc)
            if sta:  # still initialized as the thread had it: S_FALSE (1), not reset by the DLL
                if com_after is not None:
                    com_after.append(C.c_long(ole.CoInitializeEx(None, 2)).value)
                    ole.CoUninitialize()
                ole.CoUninitialize()
        with patch.object(voiceinput, "_NATIVE", DLL):
            worker = Thread(target=run, daemon=True)
            worker.start()
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(endpoint.lookup_indices, [19])
        for obj in (endpoint.device, endpoint.endpoint, endpoint.client, endpoint.capture):
            self.assertEqual(obj.references, 1)
        return seen, errors

    def test_capture_joins_a_thread_already_in_a_single_threaded_apartment(self):
        # Regression (2026-12-03): mic then system-sound capture on one thread failed with
        # CoInitializeEx RPC_E_CHANGED_MODE (0x80010106) because the thread was already an STA.
        endpoint, after = Endpoint(), []
        seen, errors = self.capture(endpoint, sta=True, com_after=after)
        self.assertEqual(errors, [])
        self.assertTrue(seen)
        self.assertEqual(after, [1])  # the thread's own COM initialization survived the capture

    def test_bound_capture_downmix_resample_and_release_against_original(self):
        endpoint = Endpoint()
        seen, errors = self.capture(endpoint)
        self.assertEqual(errors, [])
        self.assertEqual(endpoint.events, ["initialize", "set-event", "start", "ready", "stop"])
        self.assertEqual(endpoint.released_frames, [4800])
        self.assertEqual(len(seen), 1)
        pcm, gap = seen[0]
        self.assertFalse(gap)
        native = np.frombuffer(pcm, dtype="<i2").astype(float)
        legacy = LoopbackRecorder()  # Only its pure numeric resampler is used.
        legacy.rate, legacy._carry = 48000, np.empty(0, np.float32)
        mono = endpoint.stereo.mean(axis=1)
        original = legacy._resample(mono) * 32767
        self.assertEqual(len(native), 1600)
        self.assertEqual(len(native), len(original))
        self.assertGreater(np.corrcoef(native, original)[0, 1], 0.999)
        oracle = np.rint(mono.reshape(-1, 3).mean(axis=1) * 32768)
        self.assertLessEqual(np.abs(native - oracle).max(), 1)

    def test_render_endpoint_cannot_be_activated_as_microphone(self):
        endpoint = Endpoint(direction=0)
        seen, errors = self.capture(endpoint)
        self.assertEqual(seen, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], OSError)
        self.assertEqual(endpoint.events, [])
        self.assertEqual(endpoint.released_frames, [])

    def test_event_rejection_reuses_selected_endpoint_before_only_start(self):
        for stage, code in (("initialize", 0x88890020), ("set-event", 0x88890011)):
            with self.subTest(stage=stage):
                endpoint = Endpoint(failures={stage: [C.c_int32(code).value]})
                seen, errors = self.capture(endpoint)
                self.assertEqual(errors, [])
                self.assertEqual(len(seen), 1)
                self.assertEqual(endpoint.modes, [(0, 0x40000, 0, 0), (0, 0, 2_000_000, 0)])
                self.assertEqual(endpoint.events.count("start"), 1)
                self.assertEqual(endpoint.events.count("stop"), 1)

    def test_native_stage_and_hresult_survive_thread_and_no_retry_after_start(self):
        for stage, label, code in (("initialize", "Initialize(event)", 0x80070005),
                                   ("set-event", "SetEventHandle", 0x88890004),
                                   ("start", "Start", 0x88890020)):
            with self.subTest(stage=stage):
                endpoint = Endpoint(failures={stage: [C.c_int32(code).value]})
                seen, errors = self.capture(endpoint)
                self.assertEqual(seen, [])
                self.assertEqual(len(errors), 1)
                self.assertIn(f"{label}: HRESULT 0x{code:08X}", str(errors[0]))
                self.assertEqual(len(endpoint.modes), 1)
                self.assertNotIn("ready", endpoint.events)

    def test_timer_failure_retains_both_diagnostics(self):
        endpoint = Endpoint(failures={"initialize": [C.c_int32(0x88890020).value, C.c_int32(0x80070005).value]})
        seen, errors = self.capture(endpoint)
        self.assertEqual(seen, [])
        self.assertIn("Initialize(timer): HRESULT 0x80070005", str(errors[0]))
        self.assertIn("after Initialize(event): 0x88890020", str(errors[0]))
        self.assertNotIn("start", endpoint.events)
