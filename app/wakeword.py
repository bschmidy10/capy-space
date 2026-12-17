"""The "Hey Capy" wake word: runs the speech listener while the profile is unlocked and calls back on a match.

Moved out of myrecall.py. `grant` is the profile's grant-id callable (myrecall.utility_context(...)["grant_id"]).
"""
import logging
import re
import subprocess
import threading

import power

log = logging.getLogger("myrecall")


class WakeWord:
    _event = re.compile(r"WAKE (0[.,][89]\d|1[.,]00) (hey (?:cappy|capy)(?: space)?|hi cappy|okay cappy|hey (?:my )?recall|okay recall|hi recall)")

    def __init__(self):
        self.proc = None
        self.last = ""

    def run(self, cfg, stop: threading.Event, on_wake, grant):
        import shieldspeech

        import shieldpolicy


        def permission():
            if stop.is_set() or not cfg.get("wake_word", True) or power.mode(cfg) == "saver":
                return None
            revision = shieldpolicy.revision()
            if revision == "invalid":
                return None
            identity = grant()
            return (revision, identity) if identity is not None else None

        original = None
        try:
            while not stop.wait(3):
                current = permission()
                if self.proc is not None and (current != original or self.proc.poll() is not None):
                    self._close()
                if current is not None and self.proc is None:
                    original = current
                    allowed = lambda expected=current: permission() == expected
                    try:
                        proc = shieldspeech.start_wake_listener(permitted=allowed)
                    except (OSError, RuntimeError) as exc:
                        log.warning("wake listener unavailable: %s", type(exc).__name__)
                        continue
                    self.proc = proc
                    threading.Thread(target=self._read, args=(proc, allowed, on_wake),
                                     daemon=True, name="wake-read").start()
        finally:
            self._close()

    def _close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        except OSError:
            log.warning("wake listener stopped during cleanup")

    def _read(self, proc, permitted, on_wake):
        ready = False
        with proc.stdout as lines:
            for line in lines:
                if self.proc is not proc or not permitted():
                    return
                line = line.rstrip("\r\n")
                if line == "READY":
                    ready = True
                elif ready and self._event.fullmatch(line):
                    self.last = line
                    try:
                        on_wake()
                    except Exception:
                        log.exception("wake")


WAKE = WakeWord()
