"""'Hey Capy' on macOS: a small listener process, the counterpart of the Windows wake-word worker.

Run by shieldspeech.start_wake_listener. It waits for "LISTEN" on stdin, then streams the microphone into Apple's
on-device recognizer and prints "READY", then "WAKE <confidence> <phrase>" when it hears the wake phrase. Audio never
leaves the Mac and nothing is stored. The recognizer only runs while someone is speaking: a simple loudness gate
(VoiceGate) starts a session when the level rises well above the room's background noise, hands it the half second
before that too, and ends it after 2 s of quiet, so a silent room costs a microphone stream and nothing more. A
session also ends after 50 seconds and after each wake, so the recognizer never holds a long transcript. Closing
stdin (or the parent going away) ends it.
"""
from __future__ import annotations

import math
import queue
import re
import sys
import threading
import time
from array import array
from collections import deque

PHRASE = re.compile(r"\b(hey|hi|okay|ok) (capy|cappy|kappy|cabby|capi)( space)?\b", re.I)
SESSION_SECONDS = 50
BLOCK_SECONDS = 0.1    # 1600 frames at 16 kHz
PREROLL_BLOCKS = 5     # the half second before the level rose: the start of "hey"
QUIET_END = 2.0        # seconds of quiet that end a recognition session
VOICE_MIN_RMS = 200    # int16 RMS; quieter than this is never speech at laptop distance
VOICE_OVER_FLOOR = 3.0


def rms(block: bytes) -> float:
    samples = array("h")
    samples.frombytes(block[:len(block) - len(block) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(x * x for x in samples) / len(samples))


class VoiceGate:
    """Is this block louder than the room? Tracks the background level with a slow average of quiet blocks."""

    def __init__(self, floor: float = 100.0):
        self.floor = floor

    def voice(self, level: float) -> bool:
        loud = level >= max(VOICE_MIN_RMS, self.floor * VOICE_OVER_FLOOR)
        if not loud:
            self.floor = 0.95 * self.floor + 0.05 * level
        return loud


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

    gate = VoiceGate()
    preroll: deque = deque(maxlen=PREROLL_BLOCKS)
    with sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600, callback=receive):
        print("READY", flush=True)
        while not stop.is_set():
            try:  # wait for someone to speak before waking the recognizer
                block = audio.get(timeout=0.2)
            except queue.Empty:
                continue
            if not gate.voice(rms(block)):
                preroll.append(block)
                continue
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
            for earlier in preroll:
                session.append(earlier)
            preroll.clear()
            session.append(block)
            began = last_voice = time.monotonic()
            while not stop.is_set() and not heard.is_set() and time.monotonic() - began < SESSION_SECONDS \
                    and time.monotonic() - last_voice < QUIET_END:
                try:
                    block = audio.get(timeout=0.2)
                except queue.Empty:
                    continue
                session.append(block)
                if gate.voice(rms(block)):
                    last_voice = time.monotonic()
            session.stop()
            reader.join(timeout=5)
            if heard.is_set():
                time.sleep(2)  # the conversation takes the microphone now
                while not audio.empty():
                    audio.get_nowait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
