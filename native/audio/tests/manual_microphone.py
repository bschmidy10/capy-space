"""User-operated, local microphone qualification for the native audio and speech workers."""
import argparse
import hashlib
from pathlib import Path
import queue
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app"))
import sounddevice
import shieldspeech
import voiceinput

PHRASE = "the sky is blue"
SECONDS = 6
MAX_BYTES = SECONDS * shieldspeech.RATE * 2


def main(audio_dll):
    # Test the candidate audio DLL and the same fixed local speech worker used by Capy.
    voiceinput._NATIVE = audio_dll.resolve(strict=True)
    shieldspeech.require_available()
    if not voiceinput._staged() or len(shieldspeech._command()) != 1:
        raise RuntimeError("Both native components are required.")
    voiceinput._caption_driver()
    endpoint = voiceinput._microphone(sounddevice, voiceinput.default_input_options(sounddevice))
    if not endpoint:
        raise RuntimeError("Could not identify the default Windows WASAPI microphone.")
    pin = hashlib.sha256(audio_dll.read_bytes()).digest()

    app = tk.Tk()
    app.title("Capy Space · Local microphone check")
    app.resizable(False, False)
    content = ttk.Frame(app, padding=24)
    content.grid()
    ttk.Label(content, text="Check your microphone", font=("Segoe UI", 16, "bold")).grid(sticky="w")
    ttk.Label(content, text="Click Record, then say “The sky is blue.”\nCapy listens for up to six seconds. Audio stays in memory.", justify="left").grid(sticky="w", pady=(12, 4))
    device_name = sounddevice.query_devices(endpoint[0], kind="input")["name"]
    ttk.Label(content, text=f"Microphone: {device_name}", wraplength=385).grid(sticky="w", pady=(0, 8))
    state = tk.StringVar(value="Ready")
    ttk.Label(content, textvariable=state, wraplength=385, justify="left").grid(sticky="w", pady=4)
    events = queue.Queue()
    cancel = threading.Event()
    buttons = ttk.Frame(content)
    buttons.grid(sticky="w", pady=(12, 0))
    started = False
    finished = False

    def record():
        nonlocal started, finished
        if started:
            return
        started = True
        finished = False
        action.state(["disabled"])
        cancel.clear()
        state.set("Opening the local microphone…")
        # Device setup may take longer on first use. The same click owns the session.
        # A hard open timeout and a separate capture deadline bound both phases.
        open_deadline = time.monotonic() + 10

        def work():
            pcm = bytearray()
            result = "The microphone check ended before audio was available."
            code = "NO_AUDIO"
            phase = "opening the microphone"
            capture_deadline = None

            def permitted():
                until = open_deadline if capture_deadline is None else capture_deadline
                return not cancel.is_set() and time.monotonic() < until

            def listening():
                nonlocal phase, capture_deadline
                phase = "reading microphone audio"
                capture_deadline = time.monotonic() + SECONDS
                events.put(("state", "Listening — say “The sky is blue.”"))

            try:
                if hashlib.sha256(audio_dll.read_bytes()).digest() != pin:
                    raise RuntimeError("Audio candidate changed")
                def receive(chunk, gap):
                    if not permitted():
                        return False
                    pcm.extend(chunk[:MAX_BYTES - len(pcm)])
                    return len(pcm) < MAX_BYTES
                voiceinput._native_capture(0, endpoint, permitted, listening, receive)
                if pcm and not cancel.is_set():
                    phase = "transcribing the test phrase"
                    events.put(("state", "Microphone closed. Checking the phrase locally…"))
                    words = re.findall(r"[a-z]+", shieldspeech.transcribe(bytes(pcm)).lower())
                    match = " ".join(words) == PHRASE
                    code = "MATCH" if match else "DIFFERENT"
                    result = ("The microphone and local transcription matched the test phrase." if match
                              else "Audio reached the recognizer. The transcript differed from the test phrase.")
            except Exception as exc:
                code = "ERROR_" + type(exc).__name__ + " while " + phase
                windows_error = getattr(exc, "winerror", None)
                if windows_error is not None:
                    code += f" (Windows 0x{windows_error & 0xffffffff:08X})"
                diagnostic = re.search(r"([A-Za-z][A-Za-z0-9()_-]{1,40}): HRESULT (0x[0-9A-Fa-f]{8})", str(exc))
                if diagnostic:
                    code += f" [{diagnostic[1]} {diagnostic[2]}]"
                result = f"Capy stopped while {phase}. {exc}"
                # Show the device error in the local window. Keep test output free of
                # device names, paths and transcribed speech.
                result = result[:420]
            finally:
                pcm[:] = bytes(len(pcm))
                events.put(("done", (code, result)))

        threading.Thread(target=work, daemon=True).start()

    def close():
        cancel.set()
        if not finished:
            print("CANCELLED", flush=True)
        app.destroy()

    def poll():
        nonlocal started, finished
        while not events.empty():
            kind, value = events.get_nowait()
            if kind == "state":
                state.set(value)
            else:
                code, message = value
                finished = True
                state.set(message)
                print("RESULT", code, flush=True)
                if code == "MATCH":
                    app.after(6000, close)
                else:
                    started = False
                    action.configure(text="Record again")
                    action.state(["!disabled"])
        app.after(60, poll)

    action = ttk.Button(buttons, text="Record", command=record)
    action.grid(row=0, column=0)
    ttk.Button(buttons, text="Close", command=close).grid(row=0, column=1, padx=8)
    app.protocol("WM_DELETE_WINDOW", close)
    action.focus_set()
    app.after(100, lambda: print("READY", flush=True))
    app.after(60, poll)
    app.mainloop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio-dll", type=Path, default=ROOT / "native/target/release/capy_audio.dll",
                        help="Local release candidate for this user-operated test")
    args = parser.parse_args()
    main(args.audio_dll)
