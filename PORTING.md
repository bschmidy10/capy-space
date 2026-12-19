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

### Model choices for the desktop app

Use one Gemma 4 baseline across platforms and choose the runtime and optional model by hardware.

| Hardware | Daily model | Candidate to qualify separately |
|---|---|---|
| Apple Silicon laptop with 16 GB or more | Gemma 4 E4B (Google's QAT Q4_0) with its matching vision projector, llama.cpp Metal | Offered: Gemma 4 26B A4B on Macs with at least 32 GB unified memory, Qwen4-35B-A3B with 48 GB or more, as an optional download (see below). Battery draw is still to be measured. |
| Apple Silicon with 8 GB, and CPU-only Windows | Gemma 4 E2B for constrained machines | E4B when the machine meets the interactive latency target and has enough memory left for other apps. |
| Windows on Snapdragon X | Gemma 4 E4B with GenieX on battery and Capy's existing llama.cpp performance path on AC | Qualify any replacement on the NPU before changing the default, including screenshot questions. |
| Windows with a discrete GPU | Gemma 4 E4B with CUDA or Vulkan as the portable starting point | Gemma 4 12B or 26B A4B where weights, vision buffers and context fit the available VRAM with room for the desktop. |

#### Smarter chat on 32 GB and 48 GB Macs

**Media setup… › Download smarter chat** (or `install-mac.sh --smart-model-only`) installs the smarter model for the
Mac's memory (`llmbackend.SMART_TIERS`; `ModelSetup.swift` and the installer use the same tiers), pinned to one
revision and checked by SHA-256:

| Memory | Model | Files (`models/…`) | Download |
|---|---|---|---|
| 32 GB or more | Gemma 4 26B A4B (MoE, ~4B active), Google's QAT Q4_0 + vision projector | `chat-26b/` | ~15.6 GB |
| 48 GB or more | Qwen4-35B-A3B (MoE, ~3B active), Unsloth UD-Q4_K_XL in two parts + F16 vision projector | `chat-35b/` | ~37 GB |

The second Qwen4 part is its n-gram embedding table: llama.cpp maps it and reads rows on demand (`--lazy-mode auto`
does this for tensors over 4 GiB), so about 21-25 GB is in use rather than 37 GB. Qwen4 gets its makers' settings for
answers without thinking (`--temp 0.7 --top-p 0.8 --top-k 20 --presence-penalty 1.5`). The installer marks the folder
`downloading` until every file is verified, checks up front that the whole download fits with 5 GB to spare, and
then removes `chat-12b/`: Gemma 4 12B, which earlier versions offered here, is still used where it is the only smarter
model installed. Once a tier is complete `llmbackend.gguf_paths` uses it in place of E4B. **Settings › Advanced ›
Local model tuning › Use the smarter chat model** switches back (`llm_smart: false`) and unloads the running model so
the next question loads the other one. An explicit `llm_gguf` still wins.

The Gemma 4 12B measurements that led here, on an M3 Pro with 36 GB, plugged in, llama.cpp b12966 Metal, Capy's launch flags
([results](qualification/smart_model/results-m3pro-36gb.json), [script](qualification/smart_model/bench_12b.py)):

| | Gemma 4 E4B Q4_0 | Gemma 4 12B Q4_0 |
|---|---|---|
| Checkable questions right (28: arithmetic, dates, extraction, logic) | 21 | 27 |
| Synthetic invoice screenshot read correctly | yes | yes |
| Writing speed | 27 tok/s | 14-15 tok/s |
| Reading speed (prompt) | 779 tok/s | 190 tok/s |
| First word, short question (warm) | 0.05-0.08 s | 0.10-0.29 s |
| First word, new ~2,900-token prompt | 3.7 s | 15.4 s |
| Screenshot question, whole answer | 1.4 s | 3.2 s |
| Load time | 3.6 s | 4.8 s |
| Resident memory while loaded | 5.6-5.7 GB | 9.1-9.5 GB |

The 12B model answers noticeably better but writes at half the speed and reads long context four times more slowly,
so questions that pull in a lot of screen history wait longer for the first word. That is why it stays an opt-in
download rather than the default. Still to measure: battery draw over equal intervals, and memory pressure beside a
busy desktop.

#### Gemma 4 QAT, Qwen3.5 and the 26B A4B, measured

Measured on an M3 Pro with 36 GB, plugged in, with Capy itself running, llama.cpp b12966 Metal, Capy's launch flags
and thinking off ([results](qualification/smart_model/results-ab-m3pro.json),
[script](qualification/smart_model/ab_models.py), which downloads, checks and deletes one model at a time). "Questions"
is the 28 checkable questions above; "first steps" is 12 "Do it for me" tasks against the agent's real system prompt.
The 26B row is Unsloth's UD-IQ4_XS (13 GB) with Google's projector, as a stand-in for Google's 14.4 GB QAT Q4_0 that
Capy downloads (the disk was too full for both).

| | E2B (PTQ) | E2B QAT | Qwen3.5-4B | E4B (PTQ) | E4B QAT | Qwen3.5-9B | 26B A4B |
|---|---|---|---|---|---|---|---|
| Questions right (of 28) | 22 | 22 | 20 | 21 | 20 | 24 | 26 |
| Right first steps (of 12) | 11 | 11 | 10 | 11 | 11 | 11 | 10 |
| Invoice screenshot read correctly | yes | yes | no (name only) | yes | yes | yes | yes |
| Writing speed (tok/s) | 65-67 | 68-70 | 40-41 | 35-37 | 37-38 | 23-24 | 33-35 |
| Reading speed (prompt tok/s) | 3,333 | 3,303 | 594 | 950 | 993 | 334 | 575 |
| First word, new ~2,900-token prompt | 0.9 s | 0.9 s | 4.5 s | 3.1 s | 2.9 s | 7.9 s | 5.1 s |
| Screenshot question, whole answer | 0.8 s | 0.7 s | 1.8 s | 1.3 s | 1.2 s | 3.8 s | 2.5 s |
| Resident memory while loaded | 3.8 GB | 4.3 GB | 5.8 GB | 5.8 GB | 6.3 GB | 8.8 GB | 13.6 GB |

- **QAT vs post-training Q4_0**: no difference these 28 questions can see, the same tool choices, and 3-7% faster
  writing, for about 0.5 GB more file and memory (Google's QAT files keep some tensors at higher precision). Capy
  downloads the QAT builds for new installs on Google's measured quality gain; existing installs keep their weights.
- **Qwen3.5 stays out of the defaults.** With thinking off, the 9B gets 3 more questions right than E4B but writes a
  third slower, reads prompts at a third of the speed (8 s before the first word on a long history question), and
  holds 3 GB more. The 4B is worse than E2B on every line here: fewer right answers and first steps, misread the
  invoice, and about 5x slower prompt reading. With thinking on, both answered correctly after 13-15 s.
- **26B A4B for 32 GB Macs**: the most right answers, writing as fast as E4B (twice the 12B's 14-15 tok/s) and
  reading prompts three times faster than the 12B, for 13.6 GB loaded.

#### Deep think on 36 GB Macs

**Media setup… › Download deep think** (or `install-mac.sh --deep-model-only`) installs Inkling 2 Mini as Unsloth's
UD-Q4_K_XL GGUF (17.6 GB), its F16 vision projector and its DSpark draft model (about 18.8 GB in all, Apache-2.0,
pinned to one revision and checked by SHA-256) into `models/inkling2-mini/`, on Apple silicon with 36 GB or more. It
loads only when asked ("think hard", Deep Think in the agent, the SIM reviewer) and unloads after 15 idle minutes, as
on Windows. On a Mac every layer of the model and its drafter runs on the GPU through Metal (`-ngl 99`,
`--n-gpu-layers-draft 99`); Windows keeps the CPU. Macs with less than 48 GB get a 16K context instead of 32K so the
weights, the cache and the chat model stay inside the memory Metal may use. `llmbackend.DEEP` names the files, so a
different deep think model means changing that and the `DEEP_*` pins in `install-mac.sh`.

#### Natural voice on Mac

**Media setup… › Download natural voice** (or `install-mac.sh --voice-only`; a source install also offers it)
downloads Kokoro-82M (`kokoro-v1.0.onnx` and `voices-v1.0.bin`, 354 MB, Apache-2.0) from kokoro-onnx's GitHub release,
checked by SHA-256. `kokoro-onnx` and its eSpeak NG loader are in `requirements-macos.txt`. On an M3 Pro it speaks
5.9x faster than real time on the CPU with onnxruntime's default threads (5.4x with 8 threads; CoreML takes under half
the graph and was no faster). Without it, spoken answers use the Mac's system voice.

Use the same embedding model until a migration has been qualified. Changing the chat model does not require changing
the search index. Keep the vision projector matched to the selected GGUF. Sports scores continue to use provider data.

Run `python qualification/model_bench.py --port 18181 --model MODEL_ID --label E4B-metal` against each local
OpenAI-style endpoint. Run from a freshly restarted engine for a cold first sample, then compare the warm medians.
Record model revision, quantization, runtime build, context size, memory pressure, AC or battery, and screen capture
state. Repeat with a synthetic screenshot, a cited file answer and a real multi-turn transcript before promoting a
candidate. For battery, compare equal intervals with Capy quit, idle, capturing, indexing, and actively answering.

Official references: [Gemma 4 model card](https://github.com/google-gemma/docs/blob/main/docs/models/gemma-4/model-card.md),
[Qualcomm's E4B package](https://aihub.qualcomm.com/models/gemma_4_e4b_it), and
[llama.cpp build documentation](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md).

Config: `llm_backend` = `auto` (default) | `geniex` | `llamacpp`; `llm_gguf` / `llm_mmproj` point at the model files
when there's no GenieX cache (any non-Snapdragon PC); `llm_fast_cpu: false` keeps Snapdragon on the NPU always.

## macOS: what runs today (2026-12)

Install: the disk image on the GitHub release (Python, code and llama.cpp run from inside the signed app; it
downloads the models on first launch), or clone to `~/Library/Application Support/MyRecall`, run `./install-mac.sh`. It sets up Python, llama.cpp
(Metal) and the models, builds `Capy Space.app` (menu bar) and opens it; the app starts and supervises the server.
Verified on an Apple Silicon MacBook Pro with native overlay, document lock, and local chat tests. The Mac CI build
also tests the bundled runtime and packages the disk image.

- **Menu-bar app** (`macos/`): ⌥Space shows the hub as a full-screen panel over a live blur of the desktop
  (NSVisualEffectView; the page gets `bg: "native"` and only adds a tint), ⌃⌥V opens the clipboard
  (`mac_hotkey`, `mac_clipboard_hotkey` in config.json), `capy:` links, open at login (SMAppService).
  It runs `venv/bin/python app/myrecall.py` as a child, restarts it if it crashes (gives up after 5 crashes in
  3 minutes) and stops it with SIGTERM on Quit. A server started with `./myrecall.sh` is left alone.
- **Server → panel**: `app/hubmac.py` (installed as `hubwin` by `osenv`) sends `show [view]` / `toggle` / `hide`
  over `data/overlay.sock` (0600; the app checks the caller's uid with getpeereid). Opens the app if it isn't running.
- **Screen history**: the capture loop runs on macOS through the platform layer (ScreenCaptureKit + Vision). The
  frontmost window comes from CGWindowList (NSWorkspace doesn't update without a run loop). Capy's own windows are
  excluded by pid and bundle id. Without Screen Recording permission the loop idles with "needs Screen Recording
  permission" as the skip reason.
- **Exclusions**: `exclude_processes` matches bundle ids as well as app names; Mac defaults cover 1Password,
  Bitwarden, Proton Pass, KeePassXC, Keychain Access, Passwords and the login window. Private windows and excluded
  sites: Chrome-family browsers via AppleScript (`mode` = incognito, active tab URL), Safari URL via AppleScript,
  otherwise the window title (`browser.py`).
- **"What's on my screen"**: `screenctx` grabs the window you were using (ScreenCaptureKit, even under the panel) and
  reads its text with the Accessibility API (`platform_macos.window_text`), falling back to Vision OCR.
- **Clipboard history**: `app/clipboard_mac.py` polls NSPasteboard's changeCount. Text works by default, and
  users can opt in to supported images and HTML formatting. Copies marked
  `org.nspasteboard.ConcealedType` / `TransientType` (password managers) are never stored; restores are marked
  transient.
- **Encryption at rest**: one implementation, `platform_macos.KeychainAesGcm` (Security.framework, key never on a
  command line); `nativestorage.try_dpapi` routes to it on macOS. `app/keystore.py` (key file) is Linux only.
- **Touch ID**: `LOCK` uses the platform layer's `TouchId` with the Mac password as a fallback. Access pauses on
  the locked or inactive desktop. The same macOS login can resume access until Capy quits or the login ends.
- **Backups**: same PBKDF2 + AES-GCM record format via `cryptography`. A backup holds decrypted records sealed with
  the passphrase, and restore re-encrypts them with this device's key, so a Mac backup restores on Windows and back.
  (The data folder itself does not move: its records are sealed with a per-device key.)
- **Linux**: `platform_headless.py` (no capture, key-file encryption, no unlock): server and web UI only.
- `app/osenv.py`, engine, `trustedlocal`, Shield's local-drive rule, battery/idle/dark mode: as before.
- **Speech on the Mac**: Apple's on-device recognizer (`speech_mac.py`, SFSpeechRecognizer with
  requiresOnDeviceRecognition) replaces Foundry Local's models for voice input, meeting notes, live captions and the
  wake word. Long sessions hand over to a fresh recognizer every 55 s (`RollingSession`).
- **Meeting / system audio**: ScreenCaptureKit audio (`audio_mac.py`, needs Screen Recording, which capture already
  uses). Call detection: `calls_mac.py` asks Core Audio which processes take microphone input (macOS 14+, by bundle
  id; macOS 13 falls back to "a microphone is running" plus the running call apps), `meetings.CallWatcher` decides,
  and the menu-bar app shows "Take meeting notes?" (`macos/Sources/CapySpace/CallPromptPanel.swift`) and the
  started/ended notices.
- **Wake word** ("Hey Capy"): `wake_mac.py` listener process on the on-device recognizer. Off by default on a Mac
  (`wake_word` in Preferences) because it keeps the microphone open.
- **Live captions**: the caption engine runs in the server (`captions_mac.py`); the menu-bar app draws the caption
  bar (`macos/Sources/CapySpace/CaptionPanel.swift`, ⌃⌥L, `mac_captions_hotkey`). Translation uses the local chat model.
- **"Do it for me"**: `agent_mac.py` does the desktop half through the Accessibility API (windows, controls, AXPress,
  AXValue) and Quartz key events; `agent.py` keeps the plan, the approvals and the rails. Needs the Accessibility
  permission.
- **Active Overlay**: the menu-bar app is the companion (`ActiveCompanion.swift`: the Capy that follows the pointer,
  the target window by CGWindowList, the panel); `activemode.MacCompanion` tells it about changes over the control
  socket. `activecontext_mac.py` binds the point, window number and process id with the same checks as
  `activecontext.py`. Do it runs one approved Accessibility operation on that control (`agent._MacPointedAction`,
  `agent_mac.PointedControl`): press, select, expand or collapse, set a field's value, or scroll the pointed
  control's own scroll view about a screenful (its scroll bar's position, read back to verify).
  The Capy follows mouse events rather than a timer and looks up the window only once the pointer rests; the panel
  is Liquid Glass on macOS 26. Design and the Windows comparison: `macos/ACTIVE-OVERLAY.md`.
- **Mini bar**: the menu-bar app draws it (`macos/Sources/CapySpace/MiniBarPanel.swift`, ⌃⌥A,
  `mac_minibar_hotkey`) and streams `/api/quick` like the Tk bar. Setting requests open Mac System Settings pages. Explorer's right-click Summarize has no Finder twin yet; use Services › Ask Capy about this.
- **Click to Do**: the menu-bar app does it natively (`macos/Sources/CapySpace/ClickToDo.swift`, ⌃⌥Q,
  `mac_clicktodo_hotkey`): ScreenCaptureKit freezes the screen, Vision finds the text, and the boxes, selection and
  action panel are AppKit. AI actions and "Add to calendar" go through `/api/clicktodo/action`; the prompts are shared
  with Windows in `clickactions.py`.
- **Settings agent**: `app/settings_mac.py`. After Apply, Capy changes and reads back Dark Mode, volume, mute,
  built-in display brightness, Wi-Fi, Bluetooth and Do Not Disturb. Every other match opens its System Settings page
  (`x-apple.systempreferences:`). Do Not Disturb runs the user's "Capy Focus On" / "Capy Focus Off" shortcuts,
  because macOS has no public Focus switch, and confirms the change only with Full Disk Access.
- **Still Windows-only**: power plans, and clipboard
  file-list entries.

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
| Encryption at rest | `DataProtector.protect/unprotect(data, profile)` with `HISTORY` / `MEMORY_AND_SIM` | DPAPI, same flags and entropy (unchanged) | AES-256-GCM; one 256-bit key in the login Keychain (encrypted with your login password; trusted to the Python that created it, so other scripts using that same Python can read it), an HKDF subkey per profile, profile bound as associated data. Envelope: `CSK1` + 12-byte nonce + ciphertext and tag |
| Unlock | `Unlocker` (`check`, `verify`, `session_unlock/active/revoke/grant`) | hello.ps1 + hello_session broker (unchanged) | LocalAuthentication `DeviceOwnerAuthentication` (Touch ID, password fallback). The in-memory grant is bound to Capy and the macOS login and suspended off the unlocked desktop. |

macOS Python packages: `requirements-macos.txt`. Unit tests for the OS-independent parts: `tests/test_capyplatform.py`.
Done on macOS since: data paths (`osenv`), bundle-id exclusions, private-browsing detection, `screenctx.py`
(Accessibility API), the overlay, hotkeys and clipboard history (see the section above).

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
| "Do it for me" agent (`agent.py`) | UI Automation + SendInput | same | Accessibility API + CGEvent (`agent_mac.py`) | AT-SPI + xdotool/ydotool | AccessibilityService |
| System audio for meetings (`wasapi_loopback.py`) | WASAPI loopback | same | ScreenCaptureKit audio (`audio_mac.py`) | PipeWire monitor | not allowed for other apps |
| Wake word (`wakeword.ps1`) | Windows offline speech recognizer | same | on-device SFSpeechRecognizer (`wake_mac.py`) | openWakeWord | openWakeWord |
| Live captions, Click to Do (`livecaptions.py`, `clicktodo.py`) | Win32 overlays | same | captions: NSPanel in the menu-bar app (`captions_mac.py`); Click to Do: AppKit overlay + Vision (`ClickToDo.swift`) | layer-shell / X11 | overlay permission |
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
