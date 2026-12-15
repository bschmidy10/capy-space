"""Private pipes to the macOS app that launched this service."""
from contextlib import ExitStack
import os
import secrets
import select
import threading
import time


class HostChannel:
    def __init__(self, reader, writer):
        self.reader = reader
        self._writer = writer
        self._lock = threading.Lock()

    @classmethod
    def open(cls):
        # Keep the app's pipe ends private to this process. Helpers may inherit
        # ordinary stdin/stdout, so replace those before starting any of them.
        with ExitStack() as cleanup:
            reader = cleanup.enter_context(os.fdopen(os.dup(0), "rb", buffering=0))
            writer = cleanup.enter_context(os.fdopen(os.dup(1), "wb", buffering=0))
            with open(os.devnull, "rb") as null:
                os.dup2(null.fileno(), 0)
            os.dup2(2, 1)
            cleanup.pop_all()
        return cls(reader, writer)

    def send(self, message):
        self._writer.write(message.encode("ascii") + b"\n")

    def authenticate(self, purpose, timeout):
        """Return a LocalAuthentication result code from the native app."""
        if not self._lock.acquire(blocking=False):
            return -1004  # another prompt is in progress
        try:
            nonce = secrets.token_hex(16)
            self.send(f"CAPY_AUTH {nonce} {purpose}")
            prefix = f"CAPY_AUTH_RESULT {nonce} ".encode("ascii")
            fd = self.reader.fileno()
            deadline = time.monotonic() + timeout
            buffer = b""
            while (remaining := deadline - time.monotonic()) > 0:
                if not select.select([fd], [], [], remaining)[0]:
                    break
                chunk = os.read(fd, 256)
                if not chunk:
                    return -10
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if line.startswith(prefix):
                        return int(line[len(prefix):])
                if len(buffer) > 256:
                    return -10
            return -9
        except (OSError, ValueError):
            return -10
        finally:
            self._lock.release()
