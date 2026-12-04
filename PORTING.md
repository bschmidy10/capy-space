# Running Capy Space beyond Snapdragon

What already works anywhere Windows runs, what is Windows-only, and what each piece becomes on other systems.
Status: groundwork (2026-11-27). Engine selection and hardware detection are done (`app/llmbackend.py`);
everything else below is the map for the port.

## The AI engine (done)

`app/llmbackend.py` picks how Capy's chat model runs. Everything above it talks OpenAI-style HTTP to `llm_url`,
so engines are interchangeable.

| PC | Engine | Notes |
|---|---|---|
| Snapdragon X, plugged in | llama.cpp on the Oryon CPU | ~26 tok/s (measured), same Gemma GGUF + vision projector |
| Snapdragon X, on battery or a battery power mode | GenieX on the Hexagon NPU | ~14 tok/s, far less power, fastest prompt reading |
| Intel / AMD with a GPU | llama.cpp GPU build (`bin\llama-vulkan` or `bin\llama-cuda`) | falls back to the CPU build if the GPU build fails to start |
| Intel / AMD, no GPU build | llama.cpp CPU build (`bin\llama-server.exe`, x64) | |
| Intel Core Ultra NPU / AMD Ryzen AI NPU | (later) OpenVINO GenAI / AMD Lemonade | both serve OpenAI-style HTTP: add a branch in `llmbackend.command()` |
| macOS (Apple Silicon) | llama.cpp with Metal | fastest of all non-NPU options |
| Linux | llama.cpp (Vulkan/CUDA/CPU) | |

Config: `llm_backend` = `auto` (default) | `geniex` | `llamacpp`; `llm_gguf` / `llm_mmproj` point at the model files
when there's no GenieX cache (any non-Snapdragon PC); `llm_fast_cpu: false` keeps Snapdragon on the NPU always.

## macOS: what runs today (2026-12)

`install-mac.sh` + `myrecall.sh` run the Python server and web UI headless on macOS (and Linux). Verified on Linux
against a stand-in llama-server; first run on a real Mac still to do.

- `app/osenv.py`: OS flags; on macOS/Linux sets `LOCALAPPDATA` (~/Library/Application Support, or XDG data) and
  `USERPROFILE` (home) so every `...\MyRecall` path resolves, and drops Windows-only `creationflags` from `Popen`.
- Engine: `llmbackend` uses `bin/llama-server` (the llama.cpp macOS arm64 build, Metal built in) with `-ngl 99`;
  hardware from `sysctl`. Same GGUF location as Windows (`~/.cache/geniex/models/local/capy-chat-vl`).
- Encryption at rest: `app/keystore.py` (AES-256-GCM, key in the login Keychain; a 0600 file on Linux), wired in at
  `nativestorage.try_dpapi`, so history, memory and SIM all use it. Not DPAPI-compatible by design.
- Local engine identity (`trustedlocal`): `lsof` finds the process on the server end of the loopback socket, libproc
  (`proc_pidpath`) / `/proc/<pid>/exe` gives its executable, checked against `bin/llama-server` as on Windows.
- Shield's local-drive rule: no symlinks, no `..`, only the system and home volumes, no iCloud placeholders.
- Battery: `pmset` (macOS) / `/sys/class/power_supply` (Linux). Idle time: `ioreg` HIDIdleTime. Dark mode: `defaults`.
- Off on macOS for now (gated by `IS_WINDOWS`): screen capture loop, foreground window tracking and "what's on my
  screen", clipboard listener, call detection, wake word, overlay / Active Overlay, power plans, Win32 helpers
  (fileindex runs), "Do it for me", changing settings, Windows Hello (treated as not set up, so the UI is unlocked;
  the access token still guards it). Backups still need a non-CNG format.

## Portable already

Python server and web UI (`myrecall.py` HTTP + `app/web`), web answers (`websearch.py`), SIM (`sim.py`), Capy's memory
logic (`capymem.py`, except encryption), briefing logic, file text extraction and search index, embeddings
(llama.cpp `llama-server`), Kokoro TTS, Whisper ASR (onnx/ctranslate2), image models (stable-diffusion.cpp builds exist
for every OS).

## The platform layer (macOS started)

`app/capyplatform.py` defines one interface for the OS services the server needs; `capyplatform.current()` loads
`app/platform_windows.py` or `app/platform_macos.py`. `myrecall.py`, `capymem.py` and `sim.py` no longer call
Win32, DPAPI, Windows OCR or Windows Hello directly.

| Service | Interface | Windows | macOS |
|---|---|---|---|
| Screen capture | `ScreenCapture` (`open()` -> `grab_display_at`/`grab_main`, `foreground_window`, `idle_seconds`, `permitted`) | mss + Win32 (unchanged) | ScreenCaptureKit `SCScreenshotManager` (macOS 14+), NSWorkspace + CGWindowList, CGEventSource; Capy's own windows are excluded |
| Screen text | `TextRecognizer.lines(img)` | capy_vision.dll, else Windows.Media.Ocr (unchanged) | Vision `VNRecognizeTextRequest` (accurate), per-word boxes |
| Encryption at rest | `DataProtector.protect/unprotect(data, profile)` with `HISTORY` / `MEMORY_AND_SIM` | DPAPI, same flags and entropy (unchanged) | AES-256-GCM; one 256-bit key in the login Keychain (this device only, readable while unlocked), an HKDF subkey per profile, profile bound as associated data. Envelope: `CSK1` + 12-byte nonce + ciphertext and tag |
| Unlock | `Unlocker` (`check`, `verify`, `session_unlock/active/revoke/grant`) | hello.ps1 + hello_session broker (unchanged) | LocalAuthentication `DeviceOwnerAuthentication` (Touch ID, password fallback); the session ends when the screen locks or the user switches away |

macOS Python packages: `requirements-macos.txt`. Unit tests for the OS-independent parts: `tests/test_capyplatform.py`.
Still to do on macOS: data paths (`LOCALAPPDATA` is assumed in several modules), the process-exclusion list uses
Windows exe names, private-browsing detection (UI Automation), `screenctx.py` (Accessibility API), and everything
in the table below from "Overlay window" down.

## Windows-specific pieces and their replacements

| Piece (file) | Windows today | x64 Windows | macOS | Linux | Android |
|---|---|---|---|---|---|
| Screen capture (`myrecall.py`) | DXGI/GDI via mss + window titles | same | ScreenCaptureKit | X11: same; Wayland: xdg portal (asks each session) | MediaProjection (persistent notification) |
| Screen text (`screenctx.py`, `myrecall.ocr`) | UI Automation TextPattern, Windows OCR | same | Accessibility API (AXUIElement), Vision OCR | AT-SPI, Tesseract/PaddleOCR | AccessibilityService, ML Kit |
| Encryption at rest (`capymem.py`, `backup.py`, `sim.py`: DPAPI) | DPAPI (entropy `b"MyRecall-v1"`, keep as is) | same | Keychain-wrapped key + AES-GCM | libsecret-wrapped key | Android Keystore |
| Unlock (`hello.ps1`, `HelloLock`) | Windows Hello | same | Touch ID (LocalAuthentication) | polkit / password | BiometricPrompt |
| Overlay window (`overlay/` .NET WinForms + WebView2) | WebView2, DWM cloak, capture exclusion | rebuild for x64 (`-p:Platform=x64`) | Swift + WKWebView menu-bar app (`macos/`) | Tauri / GTK WebKit | the app itself |
| Tray, hotkeys, Copilot key (`tray.py`, `hubwin.py`, `clicktodo.py`) | Win32 | same | menu-bar app + Carbon hotkey (`macos/`) | AppIndicator, global shortcuts portal | quick-settings tile |
| Mini bar (`minibar.py`, Tk) | Tk + Win32 tweaks | same | Tk works; tweaks differ | Tk works | n/a |
| Settings agent (`settings_agent.py`) | ms-settings:, WMI, WinRT radios | same | System Settings URLs, `osascript` | gsettings / nmcli / bluetoothctl | Settings intents |
| Power modes (`powermodes.py`) | power plans via powercfg (CPU caps, EPP) | same + real TDP: Intel (RAPL) / AMD (ryzenadj) | `pmset` (low power mode) | power-profiles-daemon, RAPL | n/a |
| Battery telemetry (`power.py`) | GetSystemPowerStatus, root\wmi BatteryStatus | same | IOKit (IOPSCopyPowerSourcesInfo) | /sys/class/power_supply | BatteryManager |
| "Do it for me" agent (`agent.py`) | UI Automation + SendInput | same | Accessibility API + CGEvent | AT-SPI + xdotool/ydotool | AccessibilityService |
| System audio for meetings (`wasapi_loopback.py`) | WASAPI loopback | same | ScreenCaptureKit audio | PipeWire monitor | not allowed for other apps |
| Wake word (`wakeword.ps1`) | Windows offline speech recognizer | same | (port) openWakeWord | openWakeWord | openWakeWord |
| Live captions, Click to Do (`livecaptions.py`, `clicktodo.py`) | Win32 overlays | same | NSPanel | layer-shell / X11 | overlay permission |
| Command Palette extension (`cmdpal/`) | Windows only | x64 build | Spotlight/Raycast extension | KRunner / Ulauncher | n/a |
| Shortcuts, `capy:` links (`myrecall.ps1`) | Start menu, registry | same | `.app` bundle, URL scheme in Info.plist (`macos/`) | `.desktop` file, `x-scheme-handler` | intent filter |
| Python env (`install.ps1`, `requirements.txt`) | ARM64 wheels | x64 wheels (simpler) | arm64 (`install-mac.sh`; Windows-only packages have `sys_platform` markers) | manylinux | (not Python: Kotlin) |

## Order of work

1. **x64 Windows** (cheapest): x64 Python venv, x64 llama.cpp build (+ Vulkan), `llm_gguf` download in the installer,
   rebuild the overlay and Command Palette for x64. Everything Windows-specific above already works.
2. **macOS**: platform layer for capture, OCR, Keychain, Touch ID (started, see above); then accessibility, data paths; overlay in Swift or Tauri.
3. **Linux**: the same layer with AT-SPI / portals / libsecret.
4. **Android**: a separate native app reusing the web UI and server logic ideas, not the Python code.

Backups stay DPAPI (Windows account bound) - moving data between OSes needs a separate export format.
