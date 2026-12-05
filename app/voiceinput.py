"""Explicitly owned microphone and loopback capture. PCM is mono 16 kHz signed little-endian."""
import ctypes
from pathlib import Path
import threading

import shieldpolicy


_NATIVE = Path(__file__).absolute().parents[1] / "bin" / "capy_audio.dll"


def default_input_options(sd):
    """Select the default shared WASAPI input before opening a single stream."""
    try:
        hosts = sd.query_hostapis()
    except (sd.PortAudioError, OSError):
        return {}
    for host in hosts:
        if "WASAPI" in host["name"] and host["default_input_device"] >= 0:
            return {"device": host["default_input_device"],
                    "extra_settings": sd.WasapiSettings(exclusive=False, auto_convert=True)}
    return {}


def _staged():
    shieldpolicy.require_local_storage_path(_NATIVE)
    try:
        _NATIVE.stat()
    except FileNotFoundError:
        return False
    return True


def _caption_driver():
    dll = ctypes.CDLL(str(_NATIVE), winmode=0x900)
    try:
        capture = dll.capy_audio_capture_v2
    except AttributeError:
        raise OSError("The staged audio DLL does not support endpoint-bound capture.") from None
    gate = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
    sink = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
    capture.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, gate, gate, sink)
    capture.restype = ctypes.c_int
    diagnostic = getattr(dll, "capy_audio_error_v1", None)
    if diagnostic is not None:
        diagnostic.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        diagnostic.restype = ctypes.c_size_t
    capture.diagnostic = diagnostic
    return capture, gate, sink


def _wasapi_export(sd):
    # Resolve against the *already loaded* PortAudio module that owns the device indices.
    # An installation using an ambiguous loader name retains its existing stream.
    path = Path(sd._libname)
    if not path.is_absolute():
        return None
    kernel = ctypes.WinDLL("kernel32", winmode=0x800)
    get_module = kernel.GetModuleHandleW
    get_module.argtypes = (ctypes.c_wchar_p,)
    get_module.restype = ctypes.c_void_p
    module = get_module(str(path))
    if not module:
        return None
    get_proc = kernel.GetProcAddress
    get_proc.argtypes = (ctypes.c_void_p, ctypes.c_char_p)
    get_proc.restype = ctypes.c_void_p
    return get_proc(module, b"PaWasapi_GetIMMDevice")


def _microphone(sd, options):
    info = sd.query_devices(options.get("device"), kind="input")
    if sd.query_hostapis(info["hostapi"])["name"] != "Windows WASAPI":
        return None
    export = _wasapi_export(sd)
    return (info["index"], export) if export else None


def _native_capture(source, endpoint, allowed, ready, on_chunk):
    capture, gate_type, sink_type = _caption_driver()
    failure = []
    stopped = False

    def guarded(fn):
        def callback(*args):
            nonlocal stopped
            if stopped:
                return 0
            try:
                if allowed() and fn(*args) is not False:
                    return 1
            except BaseException as exc:
                failure.append(exc)
            stopped = True
            return 0
        return callback

    def receive(_, pointer, frames, gap):
        if not pointer or not 0 < frames <= 1600 or gap not in (0, 1):
            raise OSError("Invalid native audio block.")
        return on_chunk(ctypes.string_at(pointer, frames * 2), bool(gap))

    index, export = endpoint
    result = capture(source, index, export, None, gate_type(guarded(lambda _: True)),
                     gate_type(guarded(lambda _: ready())), sink_type(guarded(receive)))
    if failure:
        raise failure[0]
    if result:
        detail = ""
        diagnostic = vars(capture).get("diagnostic")
        if diagnostic is not None:
            buffer = ctypes.create_string_buffer(256)
            size = diagnostic(buffer, len(buffer))
            if 0 < size < len(buffer):
                detail = " at " + buffer.raw[:size].decode("ascii", errors="replace")
        raise OSError(f"Native audio endpoint failed{detail} (capture {result}).")


def run_caption_capture(source, *, permitted, on_chunk, revision=None, microphone=None):
    """Capture until the original caption/meeting owner or Shield-off revision expires."""
    if source not in ("mic", "system", "loopback") or not callable(permitted) or not callable(on_chunk):
        raise ValueError("Choose a capture source and supply the recording callbacks.")
    if not permitted():
        return
    revision = shieldpolicy.require_unprotected(revision)

    def allowed():
        if not permitted():
            return False
        shieldpolicy.require_unprotected(revision)
        return True

    staged = _staged()
    if source == "mic":
        import sounddevice as sd
        options = {}
        if microphone is not None:
            index, name = microphone
            if sd.query_devices(index, kind="input")["name"] != name:
                raise ValueError("The selected microphone changed. Choose it again.")
            options["device"] = index
        endpoint = _microphone(sd, options) if staged else None
        if not endpoint:
            # The configured input may be MME, DirectSound or ASIO. Preserve that exact host.
            done = threading.Event()
            errors = []

            def receive(data, frames, timestamp, status):
                try:
                    if allowed() and on_chunk(bytes(data), bool(status.input_overflow)) is not False:
                        return
                except Exception as exc:
                    errors.append(exc)
                done.set()
                raise sd.CallbackStop

            if allowed():
                with sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600,
                                    callback=receive, finished_callback=done.set, **options):
                    while allowed() and not done.wait(0.05):
                        pass
            if errors:
                raise errors[0]
            return
    else:
        endpoint = (-1, None)
        if not staged:
            import sys

            import numpy as np
            if sys.platform == "darwin":  # ScreenCaptureKit audio (audio_mac.py)
                from audio_mac import MacLoopbackRecorder as LoopbackRecorder
            else:
                from wasapi_loopback import LoopbackRecorder
            if allowed():
                with LoopbackRecorder(16000) as recorder:
                    while allowed():
                        data = recorder.read(0.1)
                        if not allowed():
                            break
                        if len(data) and on_chunk((np.clip(data, -1, 1) * 32767).astype("<i2").tobytes(), False) is False:
                            break
            return
    _native_capture(int(source != "mic"), endpoint, allowed, lambda: True, on_chunk)


class _NativeMic:
    def __init__(self, endpoint, on_chunk):
        self.ready = threading.Event()
        self.cancelled = threading.Event()
        self.error = None

        def record():
            try:
                _native_capture(0, endpoint, lambda: not self.cancelled.is_set(), self.ready.set, on_chunk)
            except Exception as exc:
                self.error = exc
            finally:
                self.ready.set()
        self.thread = threading.Thread(target=record, name="voice-audio", daemon=True)

    def start(self):
        self.thread.start()
        if not self.ready.wait(10):
            self.cancelled.set()
            raise OSError("Microphone start timed out.")
        if self.error:
            raise self.error

    def close(self):
        self.cancelled.set()
        if self.thread.ident is not None:
            self.thread.join(2)
            if self.thread.is_alive():
                raise OSError("Microphone has not finished stopping.")

    def stop(self):
        self.close()
        if self.error:
            raise self.error


def native_microphone(sd, options, on_chunk):
    """Return a capture session only when the selected device maps to its WASAPI endpoint."""
    endpoint = _microphone(sd, options) if _staged() else None
    return _NativeMic(endpoint, on_chunk) if endpoint else None


def voice_stream(on_chunk):
    """Open only the chosen push-to-talk device. The caller owns transcription policy."""
    import sounddevice as sd
    options = default_input_options(sd)
    native = native_microphone(sd, options, on_chunk)
    if native is not None:
        return native
    return sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600,
                          callback=lambda data, frames, time, status: on_chunk(bytes(data), False), **options)
