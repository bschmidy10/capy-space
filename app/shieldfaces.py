"""Local face proposals for the Shield image reviewer, using the Windows inbox detector."""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import struct
import subprocess
import threading

from PIL import Image


_MAX_EDGE = 4096
_MAX_PIXELS = 4 * 1024 * 1024
_DETECT_EDGE = 1280
_MAX_FACES = 1024
_TIMEOUT = 8.0
_HEADER = struct.Struct("<H")
_BOX = struct.Struct("<4H")
_MAX_REPLY = _HEADER.size + _MAX_FACES * _BOX.size
_ORIENTATIONS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


class FaceDetectionUnavailable(RuntimeError):
    """The caller should offer manual face review when automatic review fails."""


def _command():
    native = Path(__file__).resolve().parents[1] / "bin" / "capy-faces.exe"
    if native.is_file():
        return [str(native)]
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
            str(Path(__file__).resolve().with_suffix(".ps1"))]


def _exchange(packet):
    if os.name != "nt":
        raise OSError
    with subprocess.Popen(_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        # Windows Python 3.11 writes stdin synchronously even with communicate(timeout=...).
        # Kill the child independently so a pipe write can time out during helper startup.
        watchdog = threading.Timer(_TIMEOUT, proc.kill)
        watchdog.daemon = True
        try:
            watchdog.start()
            with proc.stdin:
                proc.stdin.write(packet)
            reply = proc.stdout.read(_MAX_REPLY + 1)
            if len(reply) > _MAX_REPLY or proc.wait() != 0:
                raise ValueError
            return reply
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
            if watchdog.is_alive():
                watchdog.join()


def _map_boxes(reply, source_size, scaled_size, orientation, detector_size):
    if len(reply) < _HEADER.size:
        raise ValueError
    count, = _HEADER.unpack_from(reply)
    if count > _MAX_FACES or len(reply) != _HEADER.size + count * _BOX.size:
        raise ValueError
    width, height = source_size
    sw, sh = scaled_size  # before EXIF orientation
    dw, dh = (sh, sw) if orientation >= 5 else (sw, sh)
    boxes = []
    for x, y, w, h in _BOX.iter_unpack(reply[_HEADER.size:]):
        right, bottom = x + w, y + h
        if not w or not h or right > detector_size[0] or bottom > detector_size[1]:
            raise ValueError
        if x >= dw or y >= dh:  # Entirely in the padding of a very thin raster.
            continue
        right, bottom = min(right, dw), min(bottom, dh)
        # Undo the EXIF transform on pixel EDGES (right and bottom are exclusive).
        if orientation >= 5:
            x, y, right, bottom = y, x, bottom, right
        if orientation in (2, 3, 7, 8):
            x, right = sw - right, sw - x
        if orientation in (3, 4, 6, 7):
            y, bottom = sh - bottom, sh - y
        boxes.append((x * width // sw, y * height // sh,
                      (right * width + sw - 1) // sw, (bottom * height + sh - 1) // sh))
    return boxes


def detect_faces(pixels: Image.Image) -> list[tuple[int, int, int, int]]:
    """Return half-open face boxes on the supplied RGB raster, before any margin.

    EXIF orientation, if present, is applied for detection and undone for the boxes.
    An empty list means the detector ran and found no faces. Small, sideways, profile
    or obscured faces can be missed. Raise FaceDetectionUnavailable on failure.
    """
    try:
        if not isinstance(pixels, Image.Image) or pixels.mode != "RGB":
            raise ValueError
        width, height = pixels.size
        if min(width, height) < 1 or max(width, height) > _MAX_EDGE or width * height > _MAX_PIXELS:
            raise ValueError
        orientation = pixels.getexif().get(274, 1)
        if orientation not in range(1, 9):
            raise ValueError
        with ExitStack() as images:
            gray = images.enter_context(pixels.convert("L"))
            gray.thumbnail((_DETECT_EDGE, _DETECT_EDGE), Image.Resampling.LANCZOS)
            scaled_size = gray.size
            if orientation in _ORIENTATIONS:
                gray = images.enter_context(gray.transpose(_ORIENTATIONS[orientation]))
            # WinRT can fail on e.g. 1280 x 1. Keep all real pixels at the same
            # coordinates and pad only on the right and bottom.
            detector_size = (max(4, gray.width), max(4, gray.height))
            if detector_size != gray.size:
                padded = images.enter_context(Image.new("L", detector_size))
                padded.paste(gray)
                gray = padded
            packet = struct.pack("<2H", *detector_size) + gray.tobytes()
        return _map_boxes(_exchange(packet), pixels.size, scaled_size, orientation, detector_size)
    except Exception:
        # Never expose helper diagnostics, input metadata, paths or partial results.
        pass
    raise FaceDetectionUnavailable("Automatic face detection could not finish. Please review faces manually.")
