"""Encryption at rest on Linux: what DPAPI does for Capy Space on Windows.

macOS uses the platform layer instead (platform_macos.KeychainAesGcm: key in the login Keychain via Security.framework).
Here one random 256-bit key per user is kept in a 0600 file under the Capy data folder (libsecret is the planned
upgrade, see PORTING.md).

Records are sealed with AES-256-GCM: b"CAPY1" + 12-byte nonce + ciphertext+tag. The DPAPI profile number is bound in
as associated data, so a record sealed for one store (history vs memory/SIM) does not open in the other.

These records are not DPAPI blobs, so the data folder itself does not move between systems. Backups do: backup.py
decrypts each record and re-seals it with the passphrase, and restore re-encrypts it for the new device.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path

MAGIC = b"CAPY1"
_lock = threading.Lock()
_key: bytes | None = None


def _read_key(path: Path) -> bytes:
    raw = path.read_text().strip()
    try:
        key = bytes.fromhex(raw)
    except ValueError:
        key = b""
    if len(key) != 32:
        # Never replace it: everything sealed so far needs this key. Say what's wrong instead.
        raise OSError(f"Capy Space's storage key file is damaged: {path}. Restore it from a backup of that folder.")
    return key


def _file_key() -> bytes:
    path = Path(os.environ["LOCALAPPDATA"]) / "MyRecall" / "data" / ".storage-key"
    try:
        return _read_key(path)
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another Capy process created it a moment ago: use theirs
        for _ in range(20):
            try:
                return _read_key(path)
            except OSError:
                time.sleep(0.05)  # still being written
        return _read_key(path)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex())
    return key


def key() -> bytes:
    global _key
    with _lock:
        if _key is None:
            _key = _file_key()
        return _key


def transform(data: bytes, protect: bool, profile: int) -> bytes:
    """Seal (protect=True) or open a record. Same contract as nativestorage.try_dpapi."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    aad = MAGIC + bytes([profile])
    if protect:
        nonce = secrets.token_bytes(12)
        return MAGIC + nonce + AESGCM(key()).encrypt(nonce, data, aad)
    if not data.startswith(MAGIC) or len(data) < len(MAGIC) + 12 + 16:
        raise ValueError("not a Capy Space sealed record")
    nonce = data[len(MAGIC):len(MAGIC) + 12]
    return AESGCM(key()).decrypt(nonce, data[len(MAGIC) + 12:], aad)
