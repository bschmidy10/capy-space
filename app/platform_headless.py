"""Platform layer for systems without a native port yet (Linux): server and web UI only.

No screen capture or OCR (screen history stays off), encryption at rest from app/keystore.py, and no device unlock
(the web UI still needs the access token). See PORTING.md for the planned Linux pieces.
"""
from __future__ import annotations

import capyplatform as cp


class NoCapture(cp.ScreenCapture):
    def open(self):
        raise NotImplementedError("Screen capture is not available on this system yet")

    def foreground_window(self):
        return None

    def idle_seconds(self):
        return 0.0

    def permitted(self):
        return False


class NoOcr(cp.TextRecognizer):
    def lines(self, img):
        return []


class KeyFileCrypto(cp.DataProtector):
    def protect(self, data, profile):
        import keystore
        return keystore.transform(data, True, profile)

    def unprotect(self, data, profile):
        import keystore
        return keystore.transform(data, False, profile)


class NoUnlock(cp.Unlocker):
    name = "device check"

    def check(self):
        return cp.DEVICE_NOT_PRESENT

    def verify(self, message):
        return cp.DEVICE_NOT_PRESENT

    def session_active(self):
        return False

    def session_unlock(self):
        return cp.DEVICE_NOT_PRESENT

    def session_revoke(self):
        pass

    def session_grant(self):
        return None


def create() -> cp.Platform:
    return cp.Platform("headless", NoCapture(), NoOcr(), KeyFileCrypto(), NoUnlock())
