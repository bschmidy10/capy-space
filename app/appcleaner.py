"""App uninstaller for macOS, like AppCleaner: pick or drop an app, see the files it left around the Mac, and send the
ones you keep checked to the Trash. Nothing is deleted outright, so Undo (or Finder's Put Back) brings it all back.

How leftovers are found. Only well-known places are read, and only entries whose names match the app:
  * the bundle id (com.example.App), a child id (com.example.App.helper) or the id plus a known ending
    (.plist, .savedState, .binarycookies)
  * in Application Support, Caches and Logs also the app's own name ("Example"), marked "Matched by name"
  * app groups the app declares in its code signature (Group Containers); these are left unchecked when their name
    doesn't contain the bundle id, because other apps from the same developer may share them
  * launch agents and daemons whose file name starts with the bundle id
Files in /Library belong to all users; macOS asks for an administrator password before they go to the Trash.

What it never does: touch anything outside those places, remove apps that are part of macOS (/System, Safari),
remove Capy Space itself, or trust a path from the page. The page sends the app's path and the leftovers it wants
removed; the server scans the app again and only removes paths that scan found.
"""
from __future__ import annotations

import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from xml.parsers.expat import ExpatError

from osenv import profile_root

log = logging.getLogger("appcleaner")
IS_MAC = sys.platform == "darwin"
UNDO = profile_root() / "data" / "appcleaner_last.json"
SELF_IDS = ("io.github.bschmidy10.capyspace",)
PROTECTED_IDS = ("com.apple.Safari", "com.apple.finder", "com.apple.systempreferences", "com.apple.AppStore")
NAME_PLACES = {"Application Support", "Caches", "Logs"}
_picker = threading.Lock()
_icons: dict[tuple[str, float], bytes] = {}


def home() -> Path:
    return Path.home()


def app_dirs() -> list[Path]:
    return [Path("/Applications"), home() / "Applications"]


# Where leftovers live: (folder, label, how to match). "user" folders are under ~/Library, "system" under /Library.
PLACES = [
    ("Application Support", "Application support"), ("Caches", "Caches"), ("Preferences", "Preferences"),
    ("Preferences/ByHost", "Preferences"), ("Containers", "Sandbox container"), ("Group Containers", "Shared app group"),
    ("Saved Application State", "Saved window state"), ("Logs", "Logs"), ("HTTPStorages", "Web data"),
    ("WebKit", "Web data"), ("Cookies", "Cookies"), ("Application Scripts", "App scripts"),
    ("LaunchAgents", "Starts at login"), ("Logs/DiagnosticReports", "Crash reports"),
]
SYSTEM_PLACES = [
    ("Application Support", "Application support (all users)"), ("Caches", "Caches (all users)"),
    ("Preferences", "Preferences (all users)"), ("LaunchAgents", "Starts at login (all users)"),
    ("LaunchDaemons", "Background service"), ("PrivilegedHelperTools", "Helper tool"), ("Logs", "Logs (all users)"),
]


# --------------------------------------------------------------------------- reading an app

def read_app(path: str | Path) -> dict:
    """{"path", "name", "id", "version", "executable"} for an .app bundle, or ValueError."""
    p = Path(os.path.realpath(os.fspath(path)))
    if p.suffix.lower() != ".app" or not (p / "Contents" / "Info.plist").is_file():
        raise ValueError("Choose an app (a .app bundle).")
    try:
        with open(p / "Contents" / "Info.plist", "rb") as f:
            info = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError, ExpatError):  # ExpatError: malformed XML
        raise ValueError("This app's Info.plist couldn't be read.") from None
    if not isinstance(info, dict):
        raise ValueError("This app's Info.plist couldn't be read.")
    bundle_id = str(info.get("CFBundleIdentifier") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-_]{2,200}", bundle_id) or "." not in bundle_id:
        raise ValueError("This app has no usable bundle identifier.")
    name = str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or p.stem).strip() or p.stem
    return {"path": str(p), "name": name, "file_name": p.stem, "id": bundle_id,
            "version": str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or ""),
            "executable": str(info.get("CFBundleExecutable") or "")}


def refusal(app: dict) -> str:
    """Why this app can't be removed here, or ''."""
    path = app["path"]
    if path.startswith(("/System/", "/Library/Apple/", "/usr/")):
        return "This app is part of macOS and can't be removed."
    if app["id"] in SELF_IDS:
        return "To remove Capy Space, use Remove Capy Space from This Mac in the Capy menu."
    if app["id"] in PROTECTED_IDS:
        return "This app is part of macOS and can't be removed."
    return ""


def list_apps() -> list[dict]:
    """Installed apps in /Applications (one folder deep) and ~/Applications, sorted by name."""
    seen, out = set(), []
    for root in app_dirs():
        candidates = []
        try:
            for e in os.scandir(root):
                if e.name.endswith(".app"):
                    candidates.append(e.path)
                elif e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
                    try:
                        candidates += [x.path for x in os.scandir(e.path) if x.name.endswith(".app")]
                    except OSError:
                        pass
        except OSError:
            continue
        for c in candidates:
            try:
                a = read_app(c)
            except ValueError:
                continue
            if a["path"] in seen or refusal(a):
                continue
            seen.add(a["path"])
            out.append({k: a[k] for k in ("path", "name", "id", "version")})
    return sorted(out, key=lambda a: a["name"].lower())


def code_groups(app_path: str) -> list[str]:
    """App groups declared in the app's code signature (com.apple.security.application-groups)."""
    try:
        r = subprocess.run(["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", app_path],
                           capture_output=True, timeout=10)
        data = r.stdout
        start = data.find(b"<?xml")
        if start < 0:
            return []
        groups = plistlib.loads(data[start:]).get("com.apple.security.application-groups") or []
        return [g for g in groups if isinstance(g, str) and re.fullmatch(r"[A-Za-z0-9.\-_]{3,200}", g)]
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException, AttributeError):
        return []


# --------------------------------------------------------------------------- finding leftovers

def _size(p: Path, budget: list[int]) -> int:
    """Bytes on disk under p, stopping after budget[0] entries (big caches)."""
    try:
        st = p.lstat()
    except OSError:
        return 0
    if not p.is_dir() or p.is_symlink():
        return getattr(st, "st_blocks", 0) * 512 or st.st_size
    total = 0
    for dirpath, dirnames, filenames in os.walk(p, onerror=lambda e: None):
        for f in filenames:
            budget[0] -= 1
            if budget[0] <= 0:
                return total
            try:
                s = os.lstat(os.path.join(dirpath, f))
                total += getattr(s, "st_blocks", 0) * 512 or s.st_size
            except OSError:
                pass
    return total


def _match(entry: str, app: dict, place: str, groups: list[str]) -> tuple[bool, str, bool] | None:
    """(matched, reason, checked by default) for one folder entry, or None."""
    bid = app["id"].lower()
    e = entry.lower()
    base = re.sub(r"\.(plist|savedstate|binarycookies|lockfile)$", "", e)
    if place == "Preferences/ByHost":
        base = re.sub(r"\.[0-9a-f\-]{8,}$", "", base)
    if place == "Logs/DiagnosticReports":
        exe = (app.get("executable") or "").lower()
        if exe and re.match(re.escape(exe) + r"[-_][0-9]{4}-", e):
            return True, "Crash report", True
        return None
    if base == bid or base.startswith(bid + "."):
        return True, "Matched by bundle id", True
    if place in ("Group Containers", "Application Scripts"):
        for g in groups:
            if e == g.lower():
                return True, ("Matched by bundle id" if bid in e else
                              "Shared app group: other apps from this developer may use it"), bid in e
        if e.endswith("." + bid):
            return True, "Matched by bundle id", True
    if place in ("LaunchAgents", "LaunchDaemons", "PrivilegedHelperTools") and e.startswith(bid):
        return True, "Matched by bundle id", True
    if place in NAME_PLACES:
        names = {app["name"].lower(), app.get("file_name", "").lower()}
        if e in {n for n in names if len(n) >= 3}:
            return True, "Matched by name", True
    return None


def scan(path: str, size_budget: int = 200_000) -> dict:
    """The app and its leftovers: {"app": {...}, "items": [{"path","kind","reason","checked","bytes","admin"}], ...}."""
    app = read_app(path)
    why = refusal(app)
    if why:
        raise PermissionError(why)
    groups = code_groups(app["path"])
    budget = [size_budget]
    items = [{"path": app["path"], "kind": "App", "reason": "The app itself", "checked": True,
              "bytes": _size(Path(app["path"]), budget), "admin": not os.access(os.path.dirname(app["path"]), os.W_OK)}]
    roots = [(home() / "Library", PLACES, False), (Path("/Library"), SYSTEM_PLACES, True)]
    seen = {app["path"]}
    for root, places, system in roots:
        for place, label in places:
            folder = root / place
            try:
                entries = sorted(os.listdir(folder))
            except OSError:
                continue
            for entry in entries:
                m = _match(entry, app, place, groups)
                if not m:
                    continue
                p = folder / entry
                if str(p) in seen:
                    continue
                seen.add(str(p))
                items.append({"path": str(p), "kind": label, "reason": m[1], "checked": m[2],
                              "bytes": _size(p, budget), "admin": system and not os.access(folder, os.W_OK)})
    app["running"] = is_running(app)
    return {"app": app, "items": items, "total_bytes": sum(i["bytes"] for i in items)}


def is_running(app: dict) -> bool:
    try:
        out = subprocess.run(["/bin/ps", "-axo", "comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    prefix = app["path"].rstrip("/") + "/Contents/"
    return any(line.strip().startswith(prefix) for line in out.splitlines())


def quit_app(path: str) -> dict:
    app = read_app(path)
    subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e", "tell application id (item 1 of argv) to quit",
                    "-e", "end run", app["id"]], capture_output=True, timeout=30)
    for _ in range(20):
        if not is_running(app):
            return {"running": False}
        time.sleep(0.25)
    return {"running": True}


# --------------------------------------------------------------------------- removing (to the Trash) and undo

def _trash(path: str) -> str | None:
    """Move one item to the Trash. Returns where it went, or None when Finder moved it (Put Back works there).
    Raises OSError if neither could."""
    try:
        from Foundation import NSFileManager, NSURL
        ok, where, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(path), None, None)
        if ok:
            return str(where.path()) if where is not None else None
    except ImportError:
        pass
    # Owned by root or another user (App Store apps, /Library): Finder asks for an administrator password.
    r = subprocess.run(["/usr/bin/osascript", "-e", "on run argv",
                        "-e", 'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)',
                        "-e", "end run", path], capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or os.path.lexists(path):
        raise OSError("cancelled" if "-128" in r.stderr else (r.stderr.strip() or "Finder couldn't move it"))
    return None


def remove(path: str, chosen: list[str]) -> dict:
    """Send the chosen items to the Trash. `chosen` must be paths this server's own scan of the app found."""
    if not isinstance(chosen, list) or not chosen or not all(isinstance(c, str) for c in chosen):
        raise ValueError("Choose at least one item.")
    result = scan(path, size_budget=1)
    found = {i["path"] for i in result["items"]}
    unknown = [c for c in chosen if c not in found]
    if unknown:
        raise ValueError("The list changed. Scan the app again.")
    if result["app"]["path"] in chosen and result["app"]["running"]:
        raise PermissionError(f"Quit {result['app']['name']} first.")
    moved, failed = [], []
    # Leftovers first, the app last: if the app can't go, its files are still in the Trash to Put Back.
    for p in sorted(chosen, key=lambda c: c == result["app"]["path"]):
        try:
            moved.append({"original": p, "trashed": _trash(p)})
        except OSError as e:
            failed.append({"path": p, "error": "Cancelled" if str(e) == "cancelled" else "Couldn't move it to the Trash"})
    if moved:
        UNDO.parent.mkdir(parents=True, exist_ok=True)
        UNDO.write_text(json.dumps({"app": result["app"]["name"], "t": time.time(), "items": moved}), encoding="utf-8")
    return {"moved": len(moved), "failed": failed, "app": result["app"]["name"], "can_undo": bool(moved)}


def last() -> dict | None:
    try:
        d = json.loads(UNDO.read_text(encoding="utf-8"))
        return {"app": d["app"], "t": d["t"], "count": len(d["items"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def undo() -> dict:
    """Put the last removal back where it was. Items Finder moved need Put Back in the Trash."""
    try:
        d = json.loads(UNDO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise LookupError("There's nothing to undo.") from None
    trash = (home() / ".Trash").resolve()
    restored, put_back = 0, []
    for it in d.get("items", []):
        src, dst = it.get("trashed"), it.get("original")
        if not dst or os.path.lexists(dst):
            continue
        if not src or not os.path.lexists(src):
            put_back.append(os.path.basename(dst))
            continue
        try:
            # Only ever from the Trash, back to where it came from.
            if not Path(src).resolve().is_relative_to(trash) and "/.Trashes/" not in src:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            restored += 1
        except OSError:
            put_back.append(os.path.basename(dst))
    UNDO.unlink(missing_ok=True)
    return {"restored": restored, "put_back": put_back, "app": d.get("app", "")}


# --------------------------------------------------------------------------- picker and icons

def pick() -> str | None:
    """Finder's Choose dialog, apps only, starting in /Applications."""
    if not _picker.acquire(blocking=False):
        raise ValueError("A chooser is already open.")
    try:
        script = ('const app = Application.currentApplication(); app.includeStandardAdditions = true; '
                  'app.chooseFile({withPrompt: "Choose an app to uninstall", ofType: ["com.apple.application-bundle"], '
                  'defaultLocation: Path("/Applications")}).toString();')
        r = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True,
                           timeout=600)
        if r.returncode == 0:
            return r.stdout.strip().rstrip("/") or None
        if "(-128)" in r.stderr:
            return None
        raise ValueError("macOS couldn't open the chooser.")
    finally:
        _picker.release()


def icon_png(path: str, size: int = 64) -> bytes | None:
    """The app's Finder icon as PNG. Only for apps that list_apps() or a scan would accept."""
    app = read_app(path)
    if refusal(app):
        return None
    key = (app["path"], os.path.getmtime(app["path"]))
    if key in _icons:
        return _icons[key]
    try:
        from AppKit import NSBitmapImageRep, NSPNGFileType, NSWorkspace, NSGraphicsContext, NSMakeRect, NSCompositingOperationCopy
        img = NSWorkspace.sharedWorkspace().iconForFile_(app["path"])
        rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, size, size, 8, 4, True, False, "NSCalibratedRGBColorSpace", 0, 0)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
        img.drawInRect_fromRect_operation_fraction_(NSMakeRect(0, 0, size, size), NSMakeRect(0, 0, 0, 0),
                                                   NSCompositingOperationCopy, 1.0)
        NSGraphicsContext.restoreGraphicsState()
        data = bytes(rep.representationUsingType_properties_(NSPNGFileType, {}))
    except Exception as e:
        log.info("icon: %s", e)
        return None
    if len(_icons) > 400:
        _icons.clear()
    _icons[key] = data
    return data


# --------------------------------------------------------------------------- API (toolboxroutes)

def dispatch_get(action: str, qs: dict) -> dict:
    if not IS_MAC:
        return {"supported": False, "error": "The app uninstaller is for macOS. On Windows use Settings › Apps."}
    if action == "apps":
        return {"supported": True, "apps": list_apps(), "last": last()}
    raise LookupError("Unknown uninstaller action.")


def dispatch_post(action: str, body: dict) -> dict:
    if not IS_MAC:
        raise PermissionError("The app uninstaller is for macOS.")
    if action == "pick":
        return {"path": pick()}
    if action == "undo":
        return undo()
    path = body.get("path")
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError("Choose an app.")
    if action == "scan":
        return scan(path)
    if action == "quit":
        return quit_app(path)
    if action == "remove":
        return remove(path, body.get("items") or [])
    raise LookupError("Unknown uninstaller action.")
