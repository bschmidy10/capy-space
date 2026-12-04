"""Encryption at rest on macOS and Linux: what DPAPI does for Capy Space on Windows.

One random 256-bit key per user, kept where only that user can read it:
  macOS   the login Keychain (generic password, service "Capy Space", account "storage-key"), via /usr/bin/security
  Linux   a 0600 file under the Capy data folder (libsecret is the planned upgrade, see PORTING.md)

Records are sealed with AES-256-GCM: b"CAPY1" + 12-byte nonce + ciphertext+tag. The DPAPI profile number is bound in
as associated data, so a record sealed for one store (history vs memory/SIM) does not open in the other.

These records are not DPAPI blobs: data and backups do not move between Windows and other systems (PORTING.md).
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path

MAGIC = b"CAPY1"
_SERVICE = "Capy Space"
_ACCOUNT = "storage-key"
_lock = threading.Lock()
_key: bytes | None = None


def _keychain_key() -> bytes:
    found = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", _SERVICE, "-a", _ACCOUNT, "-w"],
                           capture_output=True, text=True)
    if found.returncode == 0 and found.stdout.strip():
        return bytes.fromhex(found.stdout.strip())
    key = secrets.token_bytes(32)
    # Created once on first run. The key is briefly visible on this command line to the same user (`ps`); a native
    # Security.framework call replaces this when the macOS platform layer lands.
    subprocess.run(["/usr/bin/security", "add-generic-password", "-s", _SERVICE, "-a", _ACCOUNT,
                    "-w", key.hex(), "-U"], check=True, capture_output=True)
    return key


def _file_key() -> bytes:
    path = Path(os.environ["LOCALAPPDATA"]) / "MyRecall" / "data" / ".storage-key"
    try:
        key = bytes.fromhex(path.read_text().strip())
        if len(key) == 32:
            return key
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex())
    return key


def key() -> bytes:
    global _key
    with _lock:
        if _key is None:
            _key = _keychain_key() if sys.platform == "darwin" else _file_key()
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
