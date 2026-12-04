"""Local Windows clipboard capture and restore for Capy Space.

Text capture uses the source's history permissions and secret detector. Rich formats
require explicit media consent. The storage caller applies app and session exclusions.
"""
from __future__ import annotations


from contextlib import contextmanager
import ctypes
import ctypes.wintypes as wt
from html import escape, unescape
from html.parser import HTMLParser
import io
import json
import logging
from pathlib import PureWindowsPath
import re
import struct
import threading
import time
import zlib

from clipstore import MAX_IMAGE_BYTES as MAX_PNG, MAX_IMAGE_PIXELS as MAX_PIXELS, MAX_IMAGE_SIDE as MAX_SIDE


log = logging.getLogger("clipboard")
# Private binding objects keep our pointer signatures independent of other Capy helpers.
user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")
user32.GetClipboardData.restype = wt.HANDLE
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = (wt.HANDLE,)
kernel32.GlobalUnlock.argtypes = (wt.HANDLE,)
kernel32.GlobalSize.argtypes = (wt.HANDLE,)
kernel32.GlobalSize.restype = ctypes.c_size_t
user32.CreateWindowExW.restype = wt.HWND
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
CF_UNICODETEXT, WM_CLIPBOARDUPDATE, HWND_MESSAGE = 13, 0x031D, wt.HWND(-3)
MAX_CHARS = 20_000  # UTF-16 code units, excluding the terminator
MAX_FILES = 128
MAX_RICH = 128 * 1024
MAX_HTML = 512 * 1024
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_DIB = MAX_PIXELS * 4 + 4096
CF_BITMAP = 2
CF_DIB, CF_HDROP, CF_DIBV5 = 8, 15, 17
PRIVACY_FLAGS = (
    ("ExcludeClipboardContentFromMonitorProcessing", 1),
    ("Clipboard Viewer Ignore", 1),
    ("CanIncludeInClipboardHistory", 0),
    ("CanUploadToCloudClipboard", 0),
)

# HGLOBAL, HWND and SetClipboardData's return value are pointer-sized on ARM64/x64.
kernel32.GlobalAlloc.argtypes = (wt.UINT, ctypes.c_size_t)
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalFree.argtypes = (wt.HGLOBAL,)
kernel32.GlobalFree.restype = wt.HGLOBAL
kernel32.GetModuleHandleW.argtypes = (wt.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wt.HMODULE
user32.CreateWindowExW.argtypes = (wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
user32.DestroyWindow.argtypes = (wt.HWND,)
user32.OpenClipboard.argtypes = (wt.HWND,)
user32.GetClipboardData.argtypes = (wt.UINT,)
user32.SetClipboardData.argtypes = (wt.UINT, wt.HANDLE)
user32.SetClipboardData.restype = wt.HANDLE
user32.RegisterClipboardFormatW.argtypes = (wt.LPCWSTR,)
user32.RegisterClipboardFormatW.restype = wt.UINT
user32.GetClipboardOwner.restype = wt.HWND
user32.GetClipboardSequenceNumber.restype = wt.DWORD
user32.GetForegroundWindow.restype = wt.HWND
user32.AddClipboardFormatListener.argtypes = (wt.HWND,)
user32.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
user32.GetWindowThreadProcessId.restype = wt.DWORD


class _Message(ctypes.Structure):
    _fields_ = [("hwnd", wt.HWND), ("message", wt.UINT), ("wParam", wt.WPARAM),
                ("lParam", wt.LPARAM), ("time", wt.DWORD), ("pt", wt.POINT), ("private", wt.DWORD)]


class _Bitmap(ctypes.Structure):
    _fields_ = [("type", wt.LONG), ("width", wt.LONG), ("height", wt.LONG), ("stride", wt.LONG),
                ("planes", wt.WORD), ("depth", wt.WORD), ("bits", ctypes.c_void_p)]


user32.RemoveClipboardFormatListener.argtypes = (wt.HWND,)
user32.PeekMessageW.argtypes = (ctypes.POINTER(_Message), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(_Message),)
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.MsgWaitForMultipleObjectsEx.argtypes = (wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.DWORD, wt.DWORD, wt.DWORD)
user32.MsgWaitForMultipleObjectsEx.restype = wt.DWORD

gdi32 = ctypes.WinDLL("gdi32")
gdi32.GetObjectW.argtypes = (wt.HANDLE, ctypes.c_int, ctypes.POINTER(_Bitmap))
gdi32.CreateCompatibleDC.argtypes = (wt.HDC,)
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.DeleteDC.argtypes = (wt.HDC,)
gdi32.GetDIBits.argtypes = (wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT)

# Stable, content-free values suitable for local diagnostics. Empty means the last read succeeded.
SKIP_REASONS = frozenset({
    "", "ignored copy", "busy", "no supported format", "not text", "unreadable",
    "clipboard format unavailable", "empty or invalid text", "text too long or incomplete",
    "sensitive content", "app asked not to be recorded", "unreadable history permission",
    "invalid or unsupported clipboard format", "clipboard unavailable", "foreground unavailable",
    "clipboard sequence unavailable", "foreground or clipboard changed", "clipboard changed",
    "capture disabled", "media capture disabled", "listener unavailable",
})


class _Skipped(ValueError):
    """Only static, non-content reasons may reach watcher status."""


def _safe_text(text):
    if not isinstance(text, str) or len(text) > MAX_CHARS or "\0" in text or not text.strip():
        raise _Skipped("empty or invalid text")
    if len(text.encode("utf-16-le")) > 2 * MAX_CHARS:
        raise _Skipped("text too long or incomplete")
    _screen(text)
    return text


def _screen(text):
    import redact
    if redact.PRIVATE_KEY.search(text) or any(redact.find(line) for line in text.splitlines()):
        raise _Skipped("sensitive content")


class _BasicHTML(HTMLParser):
    """Rebuild basic formatting from visible text. Never serialize input attributes."""
    tags = {"b", "strong", "em", "i", "u", "s", "sub", "sup", "code", "pre", "div", "p", "ul", "ol", "li", "br"}
    blocks = {"div", "p", "ul", "ol", "li", "pre"}

    def __init__(self, has_plain):
        super().__init__(convert_charrefs=True)
        self.has_plain = has_plain
        self.output = []
        self.words = []
        self.open_tags = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript", "head", "svg", "iframe", "object", "textarea"}:
            raise ValueError("unsupported rich content")
        # Without a plain alternative we cannot establish what styled/unknown elements displayed.
        if not self.has_plain and (attrs or tag not in self.tags | {"html", "body", "div", "span"}):
            raise ValueError("unverified rich text")
        if tag in self.blocks or tag == "br":
            self.words.append("\n")
        if tag in self.tags:
            self.output.append("<" + tag + ">")
            if tag != "br":
                if len(self.open_tags) >= 64:
                    raise ValueError("deep rich content")
                self.open_tags.append(tag)

    def handle_endtag(self, tag):
        if tag in self.tags and tag != "br":
            if not self.open_tags or self.open_tags.pop() != tag:
                raise ValueError("unbalanced rich content")
            self.output.append("</" + tag + ">")
        if tag in self.blocks:
            self.words.append("\n")

    def handle_data(self, data):
        self.words.append(data)
        self.output.append(escape(data, quote=False))

    def sanitized(self, fragment, plain):
        self.feed(fragment)
        self.close()
        if self.open_tags:
            raise ValueError("unbalanced rich content")
        visible = _safe_text("".join(self.words).strip())
        if plain is not None and visible.split() != plain.split():
            raise ValueError("rich and plain text differ")
        payload = "".join(self.output).encode("utf-8")
        if len(payload) > MAX_RICH:
            raise ValueError("rich content too large")
        return "rich", plain or visible, payload


_HTML_START = b"<!--StartFragment-->"
_HTML_END = b"<!--EndFragment-->"


def _capture_html(raw, plain):
    raw = raw.rstrip(b"\0")
    if b"\0" in raw:
        raise ValueError("invalid HTML")
    _screen(unescape(raw.decode("utf-8")))
    # CF_HTML offsets count UTF-8 bytes, including the ASCII header.
    header = raw[:min(len(raw), raw.find(b"<") if b"<" in raw else len(raw), 8192)]
    offsets = {key.lower(): int(value) for key, value in re.findall(
        rb"(?im)^(StartHTML|EndHTML|StartFragment|EndFragment):[ \t]*(-?\d{1,10})[ \t]*\r?$", header)}
    start, end = offsets.get(b"startfragment", -1), offsets.get(b"endfragment", -1)
    if (start, end) == (-1, -1):
        start = raw.index(_HTML_START) + len(_HTML_START)
        end = raw.index(_HTML_END, start)
    html_start = offsets.get(b"starthtml", -1)
    html_end = offsets.get(b"endhtml", -1)
    if html_start != -1 and not len(header) <= html_start <= start:
        raise ValueError("invalid HTML start")
    if html_end != -1 and not end <= html_end <= len(raw):
        raise ValueError("invalid HTML end")
    if not len(header) <= start < end <= len(raw):
        raise ValueError("invalid HTML offsets")
    if plain is None:
        # Only inert wrappers can establish visibility without an independent plain representation.
        if not re.fullmatch(rb"\s*(?:<html>\s*)?(?:<body>\s*)?(?:<!--StartFragment-->)?\s*",
                            raw[len(header):start], re.I) or not re.fullmatch(
                rb"\s*(?:<!--EndFragment-->\s*)?(?:</body>\s*)?(?:</html>\s*)?", raw[end:], re.I):
            raise ValueError("unverified HTML context")
    return _BasicHTML(plain is not None).sanitized(raw[start:end].decode("utf-8"), plain)


def _windows_html(fragment):
    template = b"Version:1.0\r\nStartHTML:%010d\r\nEndHTML:%010d\r\nStartFragment:%010d\r\nEndFragment:%010d\r\n"
    start_html = len(template % (0, 0, 0, 0))
    front, back = b"<html><body>" + _HTML_START, _HTML_END + b"</body></html>"
    start = start_html + len(front)
    end = start + len(fragment)
    return template % (start_html, end + len(back), start, end) + front + fragment + back + b"\0"


def _file_list(paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_FILES:
        raise ValueError("invalid file count")
    for name in paths:
        if not isinstance(name, str) or not name or len(name) > MAX_CHARS or any(ord(c) < 32 for c in name):
            raise ValueError("invalid path")
        path = PureWindowsPath(name)
        if not path.is_absolute() or name.replace("/", "\\").startswith(("\\\\.\\", "\\\\?\\")):
            raise ValueError("invalid path")
        if ".." in path.parts or any(c in str(path)[len(path.anchor):] for c in ':*?"<>|'):
            raise ValueError("invalid path")
    # A path is clipboard data. Never resolve, stat, expand or open the referenced files.
    text = _safe_text("\n".join(paths))
    return "files", text, json.dumps(paths, ensure_ascii=False).encode("utf-8")


def _capture_drop(data):
    if len(data) < 20:
        raise ValueError("short DROPFILES")
    offset, _, _, _, wide = struct.unpack_from("<IiiII", data)
    if not 20 <= offset < len(data) or (wide and offset % 2):
        raise ValueError("invalid DROPFILES offset")
    names = data[offset:].decode("utf-16-le" if wide else "mbcs")
    paths, end, padding = names.partition("\0\0")
    if not end or padding.strip("\0"):
        raise ValueError("unterminated DROPFILES")
    return _file_list(paths.split("\0"))


def _windows_drop(paths):
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")


def _check_dimensions(width, height):
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and width * height <= MAX_PIXELS):
        raise ValueError("image dimensions out of bounds")


def _png_raster(data, max_bytes):
    """Drop ancillary metadata before Pillow can expand a compressed profile or comment."""
    magic = b"\x89PNG\r\n\x1a\n"
    if len(data) > max_bytes or not data.startswith(magic):
        raise ValueError("invalid PNG")
    raster = bytearray(magic)
    pos = len(magic)
    for _ in range(4096):
        if pos + 12 > len(data):
            break
        size, chunk = struct.unpack_from(">I4s", data, pos)
        end = pos + size + 12
        if end > len(data) or (pos == 8 and (chunk != b"IHDR" or size != 13)):
            break
        expected_crc, = struct.unpack_from(">I", data, end - 4)
        if zlib.crc32(memoryview(data)[pos + 4:end - 4]) != expected_crc:
            break
        if chunk == b"IHDR":
            if pos != 8:
                break
            _check_dimensions(*struct.unpack_from(">II", data, pos + 8))
        if chunk in (b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("animated clipboard image")
        if chunk in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"):
            raster.extend(data[pos:end])
        elif not chunk[0] & 32:
            break  # Unknown critical chunk.
        if chunk == b"IEND":
            if size or data[end:].strip(b"\0"):
                break
            return bytes(raster)
        pos = end
    raise ValueError("incomplete PNG")


def _image(data, fmt, *, capture=False):
    from PIL import Image
    if fmt == "PNG":
        data = _png_raster(data, MAX_SOURCE_BYTES if capture else MAX_PNG)
    elif fmt in ("BMP", "DIB"):
        # A registered BMP file has a 14-byte file header ahead of its DIB header.
        offset = 14 if fmt == "BMP" else 0
        if not 40 + offset <= len(data) <= MAX_DIB or (offset and not data.startswith(b"BM")):
            raise ValueError("invalid bitmap")
        size, width, height, planes, depth, compression = struct.unpack_from("<IiiHHI", data, offset)
        if size not in (40, 52, 56, 108, 124) or size + offset > len(data) or planes != 1 or compression not in (0, 3):
            raise ValueError("unsupported bitmap")
        _check_dimensions(width, abs(height))
        if depth not in (1, 4, 8, 16, 24, 32) or ((width * depth + 31) // 32) * 4 * abs(height) > len(data) - size - offset:
            raise ValueError("incomplete bitmap")
    try:
        source = Image.open(io.BytesIO(data), formats=[fmt])
    except Image.DecompressionBombError as exc:
        raise ValueError("image dimensions out of bounds") from exc
    with source:
        _check_dimensions(*source.size)
        has_alpha = "A" in source.getbands() or "transparency" in source.info
        pixels = source.convert("RGBA" if has_alpha else "RGB")
    pixels.info.clear()
    return pixels


def _image_label(pixels):
    return f"Image · {pixels.width} × {pixels.height}"


def _valid_image_label(text, pixels):
    label = _image_label(pixels)
    if text == label:
        return True
    match = re.fullmatch(re.escape(label) + r" \(from ([1-9]\d{0,4}) × ([1-9]\d{0,4})\)", text)
    if not match:
        return False
    width, height = map(int, match.groups())
    _check_dimensions(width, height)
    return (width >= pixels.width and height >= pixels.height and (width, height) != pixels.size
            and abs(width * pixels.height - height * pixels.width) <= max(width, height))


class _PngTooLarge(ValueError):
    pass


class _PngBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_PNG:
            raise _PngTooLarge("image too large")
        return super().write(data)


def _encode_png(pixels):
    with _PngBuffer() as out:
        pixels.save(out, format="PNG")
        return out.getvalue()


def _bitmap_open():
    """Copy CF_BITMAP's borrowed HBITMAP using a memory DC. No desktop pixels or file access."""
    handle = user32.GetClipboardData(CF_BITMAP)
    bitmap = _Bitmap()
    if not handle or gdi32.GetObjectW(handle, ctypes.sizeof(bitmap), ctypes.byref(bitmap)) != ctypes.sizeof(bitmap):
        raise ValueError("unreadable bitmap handle")
    width, height = bitmap.width, bitmap.height
    _check_dimensions(width, height)
    stride = (width * 3 + 3) & ~3
    size = stride * height
    header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 24, 0, size, 0, 0, 0, 0)
    info = ctypes.create_string_buffer(header)
    bits = ctypes.create_string_buffer(size)
    dc = gdi32.CreateCompatibleDC(None)
    if not dc:
        raise OSError("memory DC unavailable")
    try:
        if gdi32.GetDIBits(dc, handle, 0, height, bits, info, 0) != height:
            raise ValueError("incomplete bitmap transfer")
        return header + bits.raw
    finally:
        gdi32.DeleteDC(dc)


def _capture_image(raw, decoder):
    """Keep original pixels when they fit. Report the actual dimensions of every stored PNG."""
    with _image(raw, decoder, capture=True) as source:
        original = source.size
        try:
            png = _encode_png(source)
        except _PngTooLarge:
            # Even uncompressible pixels at this size fit with room for filtered rows/chunks.
            budget = MAX_PNG * 0.90 / len(source.getbands())
            ratio = min(0.9, (budget / (source.width * source.height)) ** 0.5)
            source.thumbnail((max(1, int(source.width * ratio)), max(1, int(source.height * ratio))))
            png = _encode_png(source)
        label = _image_label(source)
        if source.size != original:
            label += f" (from {original[0]} × {original[1]})"
        return "image", label, png


def _image_formats():
    return (
        (_fmt("PNG"), "PNG", MAX_SOURCE_BYTES), (_fmt("image/png"), "PNG", MAX_SOURCE_BYTES),
        (CF_DIBV5, "DIB", MAX_DIB), (CF_DIB, "DIB", MAX_DIB),
        (_fmt("image/bmp"), "BMP", MAX_SOURCE_BYTES),
        (_fmt("JFIF"), "JPEG", MAX_SOURCE_BYTES), (_fmt("JPEG"), "JPEG", MAX_SOURCE_BYTES),
        (_fmt("image/jpeg"), "JPEG", MAX_SOURCE_BYTES), (CF_BITMAP, "DIB", MAX_DIB),
    )


def _windows_dib(pixels):
    from PIL import Image
    if pixels.mode == "RGBA":
        rgb = Image.new("RGB", pixels.size, "white")
        rgb.paste(pixels, mask=pixels.getchannel("A"))
    else:
        rgb = pixels
    out = io.BytesIO()
    rgb.save(out, format="BMP")
    return out.getvalue()[14:]  # CF_DIB omits the 14-byte BMP file header.


def _fmt(name: str) -> int:
    fmt = user32.RegisterClipboardFormatW(name)
    if not fmt:
        raise _Skipped("clipboard format unavailable")
    return fmt


@contextmanager
def _opened(owner=None, *, current=None):
    # Let a writer finish a multi-format publication. Retry acquisition only while
    # the notification's original foreground and clipboard generation are current.
    delays = (0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.5, 0.5)
    for attempt in range(len(delays) + 1):
        if user32.OpenClipboard(owner):
            break
        if attempt == len(delays):
            raise _Skipped("busy")
        if current is not None:
            current()
        time.sleep(delays[attempt])
    reading = False
    try:
        if current is not None:
            current.acquired()
            reading = True
        yield
    finally:
        if not user32.CloseClipboard():
            raise OSError("could not close clipboard")
        if reading:
            current.read_complete()


def _check_permission():
    for name, _ in PRIVACY_FLAGS[:2]:
        if user32.IsClipboardFormatAvailable(_fmt(name)):
            raise _Skipped("app asked not to be recorded")
    fmt = _fmt("CanIncludeInClipboardHistory")
    if user32.IsClipboardFormatAvailable(fmt):
        handle = user32.GetClipboardData(fmt)
        address = kernel32.GlobalLock(handle) if handle and kernel32.GlobalSize(handle) >= 4 else None
        if not address:
            raise _Skipped("unreadable history permission")
        try:
            if ctypes.c_uint32.from_address(address).value != 1:
                raise _Skipped("app asked not to be recorded")
        finally:
            kernel32.GlobalUnlock(handle)


def _unicode_open():
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    handle = user32.GetClipboardData(CF_UNICODETEXT)
    address = kernel32.GlobalLock(handle) if handle else None
    if not address:
        raise _Skipped("unreadable")
    try:
        units = min(kernel32.GlobalSize(handle) // 2, MAX_CHARS + 1)
        text, terminator, _ = ctypes.wstring_at(address, units).partition("\0")
        if not terminator:
            raise _Skipped("text too long or incomplete")
        return text
    finally:
        kernel32.GlobalUnlock(handle)


def read_text(*, current=None) -> tuple[str | None, str]:
    """Read only Windows Unicode text, honoring source history permissions."""
    try:
        with _opened(current=current):
            _check_permission()
            text = _unicode_open()
            return (text, "") if text is not None else (None, "not text")
    except _Skipped as exc:
        return None, str(exc)
    except (OSError, ValueError):
        return None, "unreadable"


def _bytes_open(fmt, maximum):
    handle = user32.GetClipboardData(fmt)
    size = kernel32.GlobalSize(handle) if handle else 0
    if not 0 < size <= maximum:
        raise ValueError("clipboard format outside bounds")
    address = kernel32.GlobalLock(handle)
    if not address:
        raise ValueError("unreadable format")
    try:
        return ctypes.string_at(address, size)
    finally:
        kernel32.GlobalUnlock(handle)


def _read_snapshot(*, text, media, images, current):
    """Opt-in structured snapshot. Fallbacks may only inspect the same publication."""
    failed_images = set()
    sequence = None
    try:
        while True:
            with _opened(current=current):
                now = user32.GetClipboardSequenceNumber()
                if failed_images and (not sequence or sequence != now):
                    raise _Skipped("clipboard changed")
                sequence = now
                _check_permission()
                # Explorer can provide a thumbnail alongside a file list. It is a file copy.
                files = user32.IsClipboardFormatAvailable(CF_HDROP)
                candidate = None
                if images and not files:
                    candidate = next((fmt for fmt in _image_formats()
                                      if fmt[0] not in failed_images and user32.IsClipboardFormatAvailable(fmt[0])), None)
                if candidate is None and failed_images:
                    raise _Skipped("invalid or unsupported clipboard format")
                if candidate is None and not (text or media):
                    raise _Skipped("no supported format")
                # Only fetch accompanying text for an eligible entry. Screen it even when
                # used solely to exclude secrets on a mixed-format image publication.
                plain = _unicode_open()
                if plain and plain.strip():
                    _safe_text(plain)
                else:
                    plain = None
                if files and media:
                    return _capture_drop(_bytes_open(CF_HDROP, MAX_CHARS * 2 + 1024)), plain
                if candidate is not None:
                    fmt, decoder, maximum = candidate
                    try:
                        raw = _bitmap_open() if fmt == CF_BITMAP else _bytes_open(fmt, maximum)
                    except (OSError, ValueError):
                        failed_images.add(fmt)
                        continue
                elif media and user32.IsClipboardFormatAvailable(_fmt("HTML Format")):
                    raw = _bytes_open(_fmt("HTML Format"), MAX_HTML)
                elif text and plain:
                    return ("text", plain, b""), plain
                else:
                    raise _Skipped("no supported format")

            if candidate is not None:
                try:
                    return _capture_image(raw, decoder), plain
                except (ValueError, OSError, SyntaxError, struct.error):
                    failed_images.add(fmt)
                    del raw
                    continue
            try:
                return _capture_html(raw, plain), plain
            except _Skipped:
                raise
            except (ValueError, AssertionError):
                if text and plain:
                    return ("text", plain, b""), plain
                raise
    except _Skipped:
        raise
    except (OSError, ValueError, SyntaxError, struct.error, MemoryError, OverflowError, AssertionError):
        raise _Skipped("invalid or unsupported clipboard format") from None


def read_entry():
    """Return an opted-in item and an empty reason, or (None, static skip reason)."""
    try:
        entry, _ = _read_snapshot(text=True, media=True, images=True, current=None)
        return entry, ""
    except _Skipped as exc:
        return None, str(exc)


def _restore_formats(kind, text, payload, plain):
    _safe_text(text)
    if kind == "text":
        if payload not in (None, b""):
            raise ValueError("unexpected text payload")
    elif type(payload) is not bytes or not 0 < len(payload) <= MAX_PNG:
        raise ValueError("invalid clipboard payload")
    elif kind == "rich":
        if len(payload) > MAX_RICH:
            raise ValueError("rich content too large")
        fragment = payload.decode("utf-8")
        _screen(unescape(fragment))
        _, _, clean = _BasicHTML(True).sanitized(fragment, text)
        if not plain:
            return [(_fmt("HTML Format"), _windows_html(clean)), (CF_UNICODETEXT, _windows_text(text))]
    elif kind == "files":
        if len(payload) > MAX_RICH:
            raise ValueError("file list too large")
        paths = json.loads(payload.decode("utf-8"))
        _, names, _ = _file_list(paths)
        if names != text:
            raise ValueError("file list differs from display text")
        if not plain:
            return [(CF_HDROP, _windows_drop(paths)), (CF_UNICODETEXT, _windows_text(text))]
    elif kind == "image":
        with _image(payload, "PNG") as pixels:
            if not _valid_image_label(text, pixels):
                raise ValueError("image differs from description")
            if not plain:
                return [(_fmt("PNG"), _encode_png(pixels)), (CF_DIB, _windows_dib(pixels))]
    else:
        raise ValueError("unsupported clipboard kind")
    return [(CF_UNICODETEXT, _windows_text(text))]


def _windows_text(text):
    return text.encode("utf-16-le") + b"\0\0"


def _allocate(data):
    handle = kernel32.GlobalAlloc(0x0042, len(data))  # GMEM_MOVEABLE | GMEM_ZEROINIT
    if not handle:
        raise MemoryError
    try:
        address = kernel32.GlobalLock(handle)
        if not address:
            raise OSError("could not lock clipboard allocation")
        try:
            ctypes.memmove(address, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        return handle
    except BaseException:
        kernel32.GlobalFree(handle)
        raise


def restore_entry_with_sequence(kind, text, payload, plain=False, *, allowed=None) -> int:
    """Return this publication's nonzero Windows clipboard sequence, or zero on failure."""
    handles = {}
    owner = None
    try:
        if type(plain) is not bool:
            return 0
        formats = _restore_formats(kind, text, payload, plain)
        markers = [(_fmt(name), struct.pack("<I", value)) for name, value in PRIVACY_FLAGS]
        # Validate and allocate every block before replacing the current clipboard.
        for fmt, data in markers + formats:
            handles[fmt] = _allocate(data)
        owner = user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
        if not owner:
            return 0
        with _opened(owner):
            if allowed is not None:
                try:
                    if allowed() is not True:
                        return 0
                except Exception:
                    return 0
            if not user32.EmptyClipboard():
                return 0
            for fmt in list(handles):
                if not user32.SetClipboardData(fmt, handles[fmt]):
                    user32.EmptyClipboard()  # Drop any partly published entry while still holding the clipboard.
                    return 0
                del handles[fmt]  # The system now owns this block.
        # Windows may finalize its sequence at CloseClipboard. Keep this publication's
        # unique owner window alive and check that it owned the same sequence throughout.
        sequence = user32.GetClipboardSequenceNumber()
        if not sequence or user32.GetClipboardOwner() != owner or user32.GetClipboardSequenceNumber() != sequence:
            return 0
    except (OSError, ValueError, MemoryError, OverflowError, RecursionError, AssertionError, SyntaxError, struct.error):
        return 0
    finally:
        for handle in handles.values():
            kernel32.GlobalFree(handle)
        if owner:
            user32.DestroyWindow(owner)
    # Releasing the temporary HWND must not make a newer sequence eligible for paste.
    return sequence if user32.GetClipboardSequenceNumber() == sequence else 0


def restore_entry(kind, text, payload, plain=False) -> bool:
    return bool(restore_entry_with_sequence(kind, text, payload, plain=plain))


def _foreground_stamp():
    hwnd = user32.GetForegroundWindow()
    pid = wt.DWORD()
    if not hwnd or not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
        raise _Skipped("foreground unavailable")
    sequence = user32.GetClipboardSequenceNumber()
    if not sequence:
        raise _Skipped("clipboard sequence unavailable")
    return hwnd, pid.value, sequence


class _Rendered(Exception):
    """Delayed rendering advanced the sequence during a read from the same source."""

    def __init__(self, stamp, owner):
        self.stamp = stamp
        self.owner = owner


def _owner():
    hwnd = user32.GetClipboardOwner()
    pid = wt.DWORD()
    if hwnd and user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
        return hwnd, pid.value
    return None


class _Origin:
    def __init__(self, stamp, required_owner=None):
        self.stamp = stamp
        self.owner = required_owner

    def __call__(self):
        if _foreground_stamp() != self.stamp or (self.owner and _owner() != self.owner):
            raise _Skipped("foreground or clipboard changed")

    def acquired(self):
        self()
        if self.owner is None:
            self.owner = _owner()

    def read_complete(self):
        fresh = _foreground_stamp()
        if fresh[:2] != self.stamp[:2] or (self.owner and _owner() != self.owner):
            raise _Skipped("foreground or clipboard changed")
        if fresh[2] != self.stamp[2]:
            if self.owner:
                raise _Rendered(fresh, self.owner)
            raise _Skipped("clipboard changed")


class ClipWatcher:
    def __init__(self, on_text, on_item=None, allow_media=None, ignore_next=None, *,
                 allow_text=None, on_image=None, allow_images=None):
        """All gates are zero-argument callbacks. on_image(label, png) is independent
        of history. Without on_image, an explicit allow_images gates images for on_item.
        Omitting both preserves the legacy allow_media gate for every structured kind.
        """
        self.on_text = on_text
        self.on_item = on_item
        self.allow_media = allow_media
        self.ignore_next = ignore_next
        self.on_image = on_image
        self.allow_images = allow_images
        self.allow_text = allow_text
        self.listening = False
        self._last_render = None
        self.skipped = ""

    def run(self, stop: threading.Event):
        retry = 1
        while not stop.is_set():
            try:
                self._listen(stop)
                return
            except OSError as exc:
                self.skipped = "listener unavailable"
                log.warning("clipboard listener unavailable (Win32 %s)", exc.winerror)
                if stop.wait(retry):
                    return
                retry = min(retry * 2, 30)

    def _listen(self, stop):
        # Windows posts WM_CLIPBOARDUPDATE to each registered HWND. A system STATIC
        # class needs no process-global Python window class or callback lifetime.
        hwnd = user32.CreateWindowExW(0, "STATIC", "Capy Space clipboard", 0, 0, 0, 0, 0,
                                      HWND_MESSAGE, None, None, None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not user32.AddClipboardFormatListener(hwnd):
                raise ctypes.WinError(ctypes.get_last_error())
            self.listening = True
            self.skipped = ""
            try:
                msg = _Message()
                while not stop.is_set():
                    # Wake on new messages, with an idle timeout solely to observe stop.set().
                    result = user32.MsgWaitForMultipleObjectsEx(0, None, 1000, 0x04FF, 0x0004)
                    if result not in (0, 258):
                        raise ctypes.WinError(ctypes.get_last_error())
                    while not stop.is_set() and user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                        if msg.message == 0x0012:  # WM_QUIT
                            return
                        if msg.hwnd == hwnd and msg.message == WM_CLIPBOARDUPDATE:
                            self._wndproc(hwnd, msg.message, msg.wParam, msg.lParam)
                        else:
                            user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                self.listening = False
                user32.RemoveClipboardFormatListener(hwnd)
        finally:
            user32.DestroyWindow(hwnd)

    def _text_allowed(self):
        return self.on_text is not None and (self.allow_text is None or self.allow_text() is True)

    def _media_allowed(self):
        return self.on_item is not None and self.allow_media is not None and self.allow_media() is True

    def _images_allowed(self):
        return (self.on_image is not None or self.on_item is not None) and (
            self.allow_images is not None and self.allow_images() is True)

    def _update(self, retry=None):
        if retry is not None:
            _Origin(retry.stamp, retry.owner)()
        if self.ignore_next is not None:
            sequence = user32.GetClipboardSequenceNumber()
            if self.ignore_next():
                raise _Skipped("ignored copy")
        else:
            sequence = None
        origin = _foreground_stamp()
        if sequence is not None and origin[2] != sequence:
            raise _Skipped("clipboard changed")

        if retry is not None and origin != retry.stamp:
            raise _Skipped("clipboard changed")
        current = _Origin(origin, retry.owner if retry else None)
        if self._last_render == origin:
            return  # A queued notification for the fresh sequence already delivered.
        self._last_render = None

        text = self._text_allowed()
        media = self._media_allowed()
        independent = self._images_allowed()
        # With an explicit image flag and a single on_item sink, that flag controls images.
        legacy_images = media and (self.allow_images is None or self.on_image is not None)
        if not (text or media or independent):
            raise _Skipped("capture disabled")
        if media or independent:
            entry, companion = _read_snapshot(text=text, media=media, images=legacy_images or independent,
                                              current=current)
            self.skipped = ""
            kind, label, payload = entry
        else:
            label, self.skipped = read_text(current=current)
            if label is None:
                return
            _safe_text(label)
            kind = "text"

        if kind == "image":
            delivered = False
            if independent and self._images_allowed():
                current()
                if self.on_image is None:
                    self.on_item(kind, label, payload)
                else:
                    try:
                        self.on_image(label, payload)
                    except Exception as exc:
                        # A secondary consumer must not take down the existing history sink.
                        self.skipped = "clipboard unavailable"
                        log.warning("clipboard image callback failed (%s)", type(exc).__name__)
                delivered = True
            if legacy_images and self._media_allowed():
                current()
                self.on_item(kind, label, payload)
                delivered = True
            if not delivered:
                raise _Skipped("media capture disabled")
            if self.on_image is not None and companion and text and not media and self._text_allowed():
                # Preserve text-only history alongside the independent image sink.
                current()
                self.on_text(companion)
        elif kind == "text":
            if not self._text_allowed():
                raise _Skipped("capture disabled")
            current()
            self.on_text(label)
        elif media and self._media_allowed():
            current()
            self.on_item(kind, label, payload)
        else:
            raise _Skipped("media capture disabled")
        if retry is not None:
            self._last_render = origin

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg != WM_CLIPBOARDUPDATE:
            return user32.DefWindowProcW(hwnd, msg, wp, lp)
        try:
            try:
                self._update()
            except _Rendered as fresh:
                # Discard the old read, including all bytes already fetched. A browser
                # may have rendered delayed formats, or the same app made another copy.
                self._update(retry=fresh)
        except _Rendered:
            self.skipped = "clipboard changed"
        except _Skipped as exc:
            self.skipped = str(exc)
        except Exception as exc:
            self.skipped = "clipboard unavailable"
            log.warning("clipboard update failed (%s)", type(exc).__name__)
        return 0
