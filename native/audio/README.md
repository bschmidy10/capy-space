# Native audio input

Stage `native/target/release/capy_audio.dll` at `bin/capy_audio.dll` alongside the updated Python callers. The blocking `capy_audio_capture_v2` ABI accepts a source, PortAudio device index, optional `PaWasapi_GetIMMDevice` function pointer, user pointer, gate, ready callback and sink. It returns zero after a requested stop and a negative value on failure.

For the microphone, source 0 requires the selected WASAPI input's index and the export from the PortAudio module that owns it. The worker checks that the resulting endpoint is a capture device before activation. For loopback, source 1 requires index -1 and a null resolver and opens eRender/eConsole, matching the original recorder. Ready fires after the selected client starts. Both capture and COM teardown run on the same thread. Source or device loss ends the session.

The sink receives 1?1,600 signed mono PCM16 frames at 16 kHz and a discontinuity flag. Resampling carries integer phase across packets and resets on discontinuity. A false gate or sink cancels delivery and discards partial audio. The v1 default-endpoint ABI remains available to existing explicit callers.

Captions and meetings call `voiceinput.run_caption_capture(source, permitted=..., on_chunk=..., revision=...)` with their original recording owner and Shield-off revision. Push-to-talk uses `voiceinput.voice_stream(on_chunk)` and retains its separate protected transcription policy. An unstaged install or a microphone selected through a non-WASAPI host uses the existing stream. A failed native stream ends the attempt.

Run the locked offline `capy-audio` package tests and the Python suites `test_audio_endpoint_fixture`, `test_voiceinput_native`, and `test_capture_callers`. The endpoint fixture supplies a memory-backed IMMDevice, feeds the release DLL 48 kHz stereo samples, compares the result with the original resampler and counts resource releases. These tests do not use the machine's audio endpoints.
