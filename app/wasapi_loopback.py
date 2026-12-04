"""Minimal WASAPI loopback recorder (captures what the speakers are playing) using only ctypes.

Works on Windows on ARM64, where the usual Python audio libraries either lack loopback or crash.
Yields mono float32 audio resampled to the requested rate.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
import uuid

import numpy as np

ole32 = ctypes.windll.ole32
HRESULT = ctypes.c_long
c_void_p = ctypes.c_void_p


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, s: str) -> "GUID":
        u = uuid.UUID(s)
        g = cls()
        ctypes.memmove(ctypes.byref(g), u.bytes_le, 16)
        return g


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD), ("nSamplesPerSec", wt.DWORD),
                ("nAvgBytesPerSec", wt.DWORD), ("nBlockAlign", wt.WORD), ("wBitsPerSample", wt.WORD),
                ("cbSize", wt.WORD)]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("Format", WAVEFORMATEX), ("wValidBitsPerSample", wt.WORD), ("dwChannelMask", wt.DWORD),
                ("SubFormat", GUID)]


CLSID_MMDeviceEnumerator = GUID.of("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = GUID.of("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioClient = GUID.of("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_IAudioCaptureClient = GUID.of("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = uuid.UUID("00000003-0000-0010-8000-00AA00389B71").bytes_le

CLSCTX_ALL = 0x17
AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
WAVE_FORMAT_IEEE_FLOAT, WAVE_FORMAT_EXTENSIBLE = 3, 0xFFFE


def _vcall(obj: c_void_p, index: int, *args, argtypes=()):
    """Call method #index of a COM interface pointer."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, *argtypes)(vtbl[index])
    hr = fn(obj, *args)
    if hr < 0:
        raise OSError(f"WASAPI call #{index} failed: HRESULT 0x{hr & 0xFFFFFFFF:08X}")
    return hr


def _release(obj):
    if obj:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(wt.ULONG, c_void_p)(vtbl[2])(obj)


class LoopbackRecorder:
    """with LoopbackRecorder(16000) as rec: chunk = rec.read()  -> np.float32 mono at 16 kHz."""

    def __init__(self, samplerate: int = 16000):
        self.out_rate = samplerate
        self.enum = c_void_p(); self.dev = c_void_p(); self.client = c_void_p(); self.capture = c_void_p()
        self.fmt_ptr = None

    def __enter__(self):
        ole32.CoInitializeEx(None, 0)  # MTA; harmless if already initialised
        hr = ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL,
                                    ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(self.enum))
        if hr < 0:
            raise OSError(f"CoCreateInstance failed 0x{hr & 0xFFFFFFFF:08X}")
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender=0, eConsole=0, &dev)
        _vcall(self.enum, 4, 0, 0, ctypes.byref(self.dev), argtypes=(ctypes.c_int, ctypes.c_int, ctypes.POINTER(c_void_p)))
        # IMMDevice::Activate(IID_IAudioClient, CLSCTX_ALL, NULL, &client)
        _vcall(self.dev, 3, ctypes.byref(IID_IAudioClient), CLSCTX_ALL, None, ctypes.byref(self.client),
               argtypes=(ctypes.POINTER(GUID), wt.DWORD, c_void_p, ctypes.POINTER(c_void_p)))
        # IAudioClient::GetMixFormat(&fmt)
        fmt = ctypes.POINTER(WAVEFORMATEX)()
        _vcall(self.client, 8, ctypes.byref(fmt), argtypes=(ctypes.POINTER(ctypes.POINTER(WAVEFORMATEX)),))
        self.fmt_ptr = fmt
        f = fmt.contents
        self.channels, self.rate, self.bits = f.nChannels, f.nSamplesPerSec, f.wBitsPerSample
        self.block = f.nBlockAlign
        if f.wFormatTag == WAVE_FORMAT_EXTENSIBLE:
            ext = ctypes.cast(fmt, ctypes.POINTER(WAVEFORMATEXTENSIBLE)).contents
            self.is_float = bytes(ext.SubFormat) == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
        else:
            self.is_float = f.wFormatTag == WAVE_FORMAT_IEEE_FLOAT
        # IAudioClient::Initialize(shared, loopback, 200 ms buffer, 0, fmt, NULL)
        _vcall(self.client, 3, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK, 2_000_000, 0, fmt, None,
               argtypes=(ctypes.c_int, wt.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.POINTER(WAVEFORMATEX), c_void_p))
        # IAudioClient::GetService(IID_IAudioCaptureClient, &capture)
        _vcall(self.client, 14, ctypes.byref(IID_IAudioCaptureClient), ctypes.byref(self.capture),
               argtypes=(ctypes.POINTER(GUID), ctypes.POINTER(c_void_p)))
        _vcall(self.client, 10)  # Start
        self._carry = np.zeros(0, dtype=np.float32)
        return self

    def __exit__(self, *exc):
        try:
            if self.client:
                _vcall(self.client, 11)  # Stop
        except OSError:
            pass
        for o in (self.capture, self.client, self.dev, self.enum):
            _release(o)
        if self.fmt_ptr:
            ole32.CoTaskMemFree(self.fmt_ptr)

    def _drain(self) -> np.ndarray:
        """Read every packet currently queued, as mono float32 at the device rate."""
        parts = []
        nxt = wt.UINT()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        frames, flags = wt.UINT(), wt.DWORD()
        while True:
            _vcall(self.capture, 5, ctypes.byref(nxt), argtypes=(ctypes.POINTER(wt.UINT),))  # GetNextPacketSize
            if nxt.value == 0:
                break
            _vcall(self.capture, 3, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags), None, None,
                   argtypes=(ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)), ctypes.POINTER(wt.UINT),
                             ctypes.POINTER(wt.DWORD), c_void_p, c_void_p))
            n = frames.value
            if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data:
                arr = np.zeros(n, dtype=np.float32)
            else:
                raw = ctypes.string_at(data, n * self.block)
                if self.is_float and self.bits == 32:
                    a = np.frombuffer(raw, dtype=np.float32)
                elif self.bits == 16:
                    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                elif self.bits == 32:
                    a = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
                else:
                    a = np.zeros(n * self.channels, dtype=np.float32)
                arr = a.reshape(-1, self.channels).mean(axis=1)
            _vcall(self.capture, 4, n, argtypes=(wt.UINT,))  # ReleaseBuffer
            parts.append(arr)
        return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)

    def read(self, min_seconds: float = 0.1) -> np.ndarray:
        """Block ~min_seconds, return new audio as mono float32 at self.out_rate.

        WASAPI loopback delivers nothing while nothing is playing; that gap is filled with silence."""
        t0 = time.time()
        time.sleep(min_seconds)
        x = self._drain()
        expected = int((time.time() - t0) * self.rate)
        if len(x) < expected * 0.5:  # device idle -> pad with silence so timing stays real
            x = np.concatenate([x, np.zeros(expected - len(x), dtype=np.float32)])
        return self._resample(x)

    def _resample(self, x: np.ndarray) -> np.ndarray:
        if self.rate == self.out_rate or not len(x):
            return x.astype(np.float32)
        x = np.concatenate([self._carry, x])
        ratio = self.rate / self.out_rate
        k = max(1, int(round(ratio)))
        if k > 1:  # simple anti-alias box filter before decimation
            x = np.convolve(x, np.ones(k, dtype=np.float32) / k, mode="same")
        n_out = int(len(x) / ratio)
        idx = np.arange(n_out) * ratio
        y = np.interp(idx, np.arange(len(x)), x).astype(np.float32)
        used = int(n_out * ratio)
        self._carry = x[used:].astype(np.float32)
        return y


if __name__ == "__main__":
    with LoopbackRecorder(16000) as r:
        print(f"device format: {r.rate} Hz, {r.channels} ch, {r.bits}-bit, float={r.is_float}")
        total = []
        t = time.time()
        while time.time() - t < 3:
            total.append(r.read(0.2))
        a = np.concatenate(total)
        print(f"captured {len(a) / 16000:.2f}s at 16 kHz, peak {float(np.abs(a).max()):.4f}")
