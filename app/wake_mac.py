"""'Hey Capy' on macOS: a small listener process, the counterpart of the Windows wake-word worker.

Run by shieldspeech.start_wake_listener. It waits for "LISTEN" on stdin, then streams the microphone into Apple's
on-device recognizer and prints "READY", then "WAKE <confidence> <phrase>" when it hears the wake phrase. Audio never
leaves the Mac and nothing is stored. A fresh recognition session starts every 50 seconds and after each wake, so
the recognizer never holds a long transcript. Closing stdin (or the parent going away) ends it.
"""
from __future__ import annotations

import queue
import re
import sys
import threading
import time

PHRASE = re.compile(r"\b(hey|hi|okay|ok) (capy|cappy|kappy|cabby|capi)( space)?\b", re.I)
SESSION_SECONDS = 50


def main() -> int:
    import sounddevice as sd

    import speech_mac

    if sys.stdin.readline().strip() != "LISTEN":
        return 2
    audio: queue.Queue = queue.Queue(maxsize=200)
    stop = threading.Event()

    def stdin_closed():
        sys.stdin.read()  # returns at EOF: the server closed our stdin or exited
        stop.set()
    threading.Thread(target=stdin_closed, daemon=True).start()

    def receive(data, frames, when, status):
        try:
            audio.put_nowait(bytes(data))
        except queue.Full:
            pass

    with sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600, callback=receive):
        print("READY", flush=True)
        while not stop.is_set():
            session = speech_mac.LiveSession()
            session.HOLD_BACK = 0  # the wake phrase is short: act on partial results
            session.start()
            heard = threading.Event()

            def watch(session=session, heard=heard):
                text = ""
                for part in session.get_stream():
                    text = (text + part.content[0].text)[-200:]
                    match = PHRASE.search(text)
                    if match and not heard.is_set():
                        heard.set()
                        print(f"WAKE 0.95 {match.group(0).lower()}", flush=True)
            reader = threading.Thread(target=watch, daemon=True)
            reader.start()
            began = time.monotonic()
            while not stop.is_set() and not heard.is_set() and time.monotonic() - began < SESSION_SECONDS:
                try:
                    session.append(audio.get(timeout=0.2))
                except queue.Empty:
                    pass
            session.stop()
            reader.join(timeout=5)
            if heard.is_set():
                time.sleep(2)  # the conversation takes the microphone now
                while not audio.empty():
                    audio.get_nowait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
