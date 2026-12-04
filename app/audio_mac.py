"""System audio on macOS ("what the other people in the meeting say"): ScreenCaptureKit's audio capture, the Mac
counterpart of wasapi_loopback.LoopbackRecorder. Same interface: a context manager whose read() returns mono float32
at the requested rate.

It needs the Screen Recording permission Capy already has for screen history; no extra driver (BlackHole etc.).
Capy's own audio (spoken answers) is excluded.
"""
from __future__ import annotations

import queue
import threading
import time

import numpy as np

CAPTURE_RATE = 48000
_WAIT = 15


def _make_output_class():
    import objc
    import Foundation

    protocol = objc.protocolNamed("SCStreamOutput")

    class CapyAudioOutput(Foundation.NSObject, protocols=[protocol]):
        def initWithSink_(self, sink):
            self = objc.super(CapyAudioOutput, self).init()
            if self is None:
                return None
            self.sink = sink
            return self

        def stream_didOutputSampleBuffer_ofType_(self, stream, sample, kind):
            import ScreenCaptureKit as SCK
            if kind == SCK.SCStreamOutputTypeAudio:
                self.sink(sample)
    return CapyAudioOutput


_output_class = None


def _pcm(sample) -> np.ndarray:
    """A CMSampleBuffer of mono float32 PCM -> numpy."""
    import CoreMedia
    block = CoreMedia.CMSampleBufferGetDataBuffer(sample)
    if block is None:
        return np.zeros(0, np.float32)
    length = CoreMedia.CMBlockBufferGetDataLength(block)
    status, data = CoreMedia.CMBlockBufferCopyDataBytes(block, 0, length, None)
    if status != 0 or not data:
        return np.zeros(0, np.float32)
    return np.frombuffer(bytes(data), dtype=np.float32).copy()


class MacLoopbackRecorder:
    def __init__(self, samplerate: int = 16000):
        self.out_rate = samplerate
        self._chunks: queue.Queue = queue.Queue(maxsize=1000)
        self._stream = None
        self._output = None

    def _sink(self, sample):
        try:
            self._chunks.put_nowait(_pcm(sample))
        except queue.Full:
            pass

    def __enter__(self):
        global _output_class
        import CoreMedia
        import Quartz
        import ScreenCaptureKit as SCK

        done, box = threading.Event(), {}

        def got(content, error):
            box["content"], box["error"] = content, error
            done.set()
        SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, got)
        if not done.wait(_WAIT) or box.get("content") is None:
            raise PermissionError(f"Recording system audio needs Screen Recording permission ({box.get('error')})")
        displays = list(box["content"].displays())
        if not displays:
            raise OSError("No display to attach the audio capture to")
        main = Quartz.CGMainDisplayID()
        display = next((d for d in displays if d.displayID() == main), displays[0])
        content_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        config = SCK.SCStreamConfiguration.alloc().init()
        config.setCapturesAudio_(True)
        config.setExcludesCurrentProcessAudio_(True)
        config.setSampleRate_(CAPTURE_RATE)
        config.setChannelCount_(1)
        config.setWidth_(2)  # audio is what we want; keep the (required) video stream as cheap as possible
        config.setHeight_(2)
        config.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, 1))  # one tiny frame a second
        _output_class = _output_class or _make_output_class()
        self._output = _output_class.alloc().initWithSink_(self._sink)
        stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(content_filter, config, None)
        ok, error = stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self._output, SCK.SCStreamOutputTypeAudio, None, None)
        if not ok:
            raise OSError(f"System audio capture is unavailable ({error})")
        started, box2 = threading.Event(), {}

        def began(error):
            box2["error"] = error
            started.set()
        stream.startCaptureWithCompletionHandler_(began)
        if not started.wait(_WAIT) or box2.get("error") is not None:
            raise OSError(f"System audio capture didn't start ({box2.get('error')})")
        self._stream = stream
        return self

    def __exit__(self, *exc):
        stream, self._stream = self._stream, None
        if stream is not None:
            stopped = threading.Event()
            stream.stopCaptureWithCompletionHandler_(lambda error: stopped.set())
            stopped.wait(5)
        return False

    def read(self, min_seconds: float = 0.1) -> np.ndarray:
        """Block about min_seconds; return the new audio as mono float32 at out_rate."""
        deadline = time.monotonic() + min_seconds
        parts = []
        while time.monotonic() < deadline:
            try:
                parts.append(self._chunks.get(timeout=max(0.0, deadline - time.monotonic())))
            except queue.Empty:
                break
        while not self._chunks.empty():
            parts.append(self._chunks.get_nowait())
        x = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        return resample(x, CAPTURE_RATE, self.out_rate)


def resample(x: np.ndarray, rate_in: int, rate_out: int) -> np.ndarray:
    """Linear-interpolation resampling (speech only needs up to 8 kHz; 48 -> 16 kHz is plenty)."""
    if rate_in == rate_out or not len(x):
        return x.astype(np.float32)
    n = int(round(len(x) * rate_out / rate_in))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
