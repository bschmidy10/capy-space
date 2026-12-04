# Protected desktop dictation

Stage `native/target/release/capy-speech.exe` at `bin/capy-speech.exe`. Each worker accepts one raw 16 kHz mono PCM16-LE utterance from stdin, up to 60 seconds, and writes up to 16 KiB of UTF-8 after SAPI reports end-of-stream. Exit 2 identifies an unavailable approved engine. Other failures exit 1. The host can cancel by terminating the specific worker process.

The worker pins the inbox SAPI and recognizer DLLs under the OS system directory, verifies the machine token and effective engine registration, creates an in-process recognizer, and verifies adaptation is disabled before reading audio. Recognition uses a memory stream and consumes results across pauses. Unstaged installations use the existing PowerShell helper.

Run `cargo test --manifest-path native/Cargo.toml --locked --offline -p capy-speech` and build the release executable. Then run `venv\Scripts\python.exe -B -m unittest discover -s tests -p test_shieldspeech.py`. Set `CAPY_SPEECH_BENCHMARK=1` for five alternating transcriptions of the same public in-memory TTS sample.

## Wake phrases

The same executable accepts `--wake` for the opt-in supervisor. `shieldspeech.start_wake_listener()` starts it with an owned stdin pipe and writes the seven bytes `LISTEN\n`. Keep the pipe open while listening is authorized. Closing it, sending another byte, or terminating this child stops the worker. The compatibility launcher uses the shipped wakeword.ps1 when the native executable is absent.

The worker binds the machine US English recognizer and disables adaptation before resolving the default machine SAPI AudioInput token. It requires the inbox MMAudioIn class and binds the selected token to that class through the pinned SAPI DLL. It emits `READY` once active and `WAKE <confidence> <phrase>` only for a match in the ten fixed phrases at confidence 0.80 or higher. The competing dictation grammar has weight 0.3. Its recognized words are discarded.

`--wake-pcm` accepts one bounded in-memory PCM stream from stdin, exercises the same grammars, and exits at end of stream. It never resolves a physical input. Run `test_native_wake.py` after building the release executable to compare public synthesized samples with the shipped System.Speech grammar.
