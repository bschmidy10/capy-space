# Capy Space

A private AI assistant for Windows and Mac that runs on your computer. Capy remembers what you've seen on screen, answers
questions about your files, meetings and clipboard, looks up live information when you ask for it, and can carry
out tasks in your apps one approved step at a time. The models run locally; your history, files and screen never
leave the machine.

> **Status: developer preview.** Built and tested on one Windows 11 laptop with a Snapdragon X Elite. For Intel and
> AMD PCs, x64 builds of every component are published and their tests pass under x64 emulation, but Capy Space has
> not run on real Intel or AMD hardware yet - reports welcome. Expect rough edges.

## What it does

- **Screen history** ("what was that article about…?"): searchable snapshots of what you've seen (images encrypted), with
  apps, websites and private windows you choose excluded, and secrets (passwords, card numbers) blanked out
- **Chat with Capy**: on the NPU (Snapdragon) or CPU, with web lookups only for live questions (scores, news,
  weather), sending just the question
- **Files**: find documents and photos by meaning ("the lease PDF", "beach sunset photo") and ask what's inside them
- **Meetings and captions**: local transcription and notes
- **"Do it for me"**: an agent that works your apps through Windows UI Automation and asks before every change
- **Power modes**: battery-aware CPU limits and a battery power budget
- **Capy Shield**: block general web requests and microphone or system-audio recording

## Requirements

- Windows 11 (ARM64 or x64), 16 GB RAM or more, about 8 GB of free disk space for the core models
- [Python 3.11](https://www.python.org/downloads/) for your PC's architecture
- [.NET 9 Desktop Runtime](https://dotnet.microsoft.com/download/dotnet/9.0) (for the full-screen overlay)
- [Git](https://git-scm.com/download/win)
- **Snapdragon X PCs**: [GenieX CLI](https://geniex.aihub.qualcomm.com) to run the chat model on the NPU
  (optional: without it, Capy uses llama.cpp on the CPU)
- Prebuilt native components for ARM64 and x64 come with each release (the installer downloads and verifies them).
  To build them yourself: the [Rust toolchain](https://rustup.rs); for an x64 build on an ARM64 PC also
  `rustup target add x86_64-pc-windows-gnullvm` and `rustup component add rust-mingw --target x86_64-pc-windows-gnullvm`,
  then `cargo build --release --target x86_64-pc-windows-gnullvm --workspace --exclude capy-overlay --exclude capy-hub`
  in `native/`

## Install

**Windows:** download `CapySpace-Setup.exe` from the [latest release](https://github.com/bschmidy10/capy-space/releases/latest)
and run it (release builds are code-signed once [signing is set up](installer/SIGNING.md)). It installs for your account only (no administrator rights), lists every download and the model terms
before fetching anything, and later updates itself from new releases. It needs Python 3.11 and the .NET 9 Desktop
Runtime (`winget install Python.Python.3.11 Microsoft.DotNet.DesktopRuntime.9`).

Or install from source, which updates from release tags with `update.ps1`:

```powershell
git clone https://github.com/bschmidy10/capy-space "$env:LOCALAPPDATA\MyRecall"
cd "$env:LOCALAPPDATA\MyRecall"
.\install.ps1 -Check   # shows what's installed and what's missing; changes nothing
.\install.ps1          # sets up Python packages, asks before each download, starts Capy
```

Capy installs into `%LOCALAPPDATA%\MyRecall` (its original working name). The installer asks before every download
and shows its source and size:

| Model | Used for | Size | License |
|---|---|---|---|
| [Gemma 4 E4B](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF) (Q4_0 + vision projector) | chat, reading screenshots | ~4.9 GB | Apache-2.0 |
| [EmbeddingGemma 300M](https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF) | search by meaning | 318 MB | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) |
| [EmbeddingGemma 2](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF) + projector (optional) | photo search by look | 825 MB | Apache-2.0 |
| [Gemma 4 12B](https://huggingface.co/unsloth/gemma-4-12b-it-GGUF) (Q4_0 + vision projector, optional, Macs with 32 GB or more) | smarter chat | ~6.9 GB | Apache-2.0 |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) server | runs the models | ~15-40 MB | MIT |

### macOS (developer preview)

On Apple Silicon with macOS 14 or later, install the DMG from [GitHub Releases](https://github.com/bschmidy10/capy-space/releases/latest).
Open Capy Space from Applications, then use the menu bar or **⌥Space** to open the overlay. The app offers to
download the local chat, vision and search models. Screen history, Touch ID unlock, text clipboard history,
voice and live captions are available on macOS. See [macos/README.md](macos/README.md) for setup and
[PORTING.md](PORTING.md) for the platform feature list.

A source installation is also available:

```bash
git clone https://github.com/bschmidy10/capy-space ~/Library/Application\ Support/MyRecall
cd ~/Library/Application\ Support/MyRecall
./install-mac.sh --check   # what's installed and what's missing; changes nothing
./install-mac.sh           # Python packages, llama.cpp (Metal) and the same models, asking before each download
./myrecall.sh open         # opens the web UI; ./myrecall.sh stop|start|status
```

Voice, image creation and editing, the larger "deep think" model and live captions use further optional models that
are not set up by the installer yet; see [THIRD-PARTY.md](THIRD-PARTY.md).

## Use

**Windows**

- Open Capy with the **Copilot key**, **Ctrl+Alt+A** for the mini bar, the Start menu entry, or `.\myrecall.ps1 open`
- `.\myrecall.ps1 start | stop | status`
- Private data (history, files, meetings) is locked behind **Windows Hello**

**Mac**

- **⌥Space** opens Capy over your screen (the mini bar can get its own shortcut in Settings), **⌃⌥Q** Click to Do, **⌃⌥V** the clipboard and
  **⌃⌥L** live captions; or use the menu-bar icon
- Updates arrive through **Check for Updates…** in the menu bar
- Private data (history, files, meetings) is locked behind **Touch ID** or your Mac password

## Privacy

Everything Capy records stays in `%LOCALAPPDATA%\MyRecall\data` on your PC (on a Mac,
`~/Library/Application Support/MyRecall/data`): snapshot images and notes are encrypted for your Windows account
(DPAPI; on a Mac, with a key in your login Keychain). On macOS, screen text, window titles, clipboard search and file
search indexes also use Keychain-backed encryption. Capy migrates existing indexes on first launch. Old backups and
filesystem snapshots can still contain copies made before migration. On Windows, the search indexes rely on account
file permissions and BitLocker when enabled. Capy requires the configured device unlock for protected searches.
Web lookups send only the question (or a city for weather) to the sources shown in the
answer. Nothing is uploaded anywhere else, and there is no telemetry.

**Capy Shield is on after a fresh install.** Shield blocks general web answers and microphone or system-audio recording.
Screen history and local features keep working. Sports-score questions can fetch a fresh ESPN scoreboard with Shield
on. ESPN receives league and date parameters, and Capy interprets your question locally. The optional Sports Scores
subscriptions also use fixed league and date requests for the scoreboard view.

## Development

- Python app: `app/`; web UI: `app/web/`; native components (Rust): `native/` (`native\build.ps1`, then
  `native\stage.ps1 -Component <name>`)
- Tests: `venv\Scripts\python.exe -m unittest discover -s tests` and `cargo test` in `native/`
- Porting notes for other platforms: [PORTING.md](PORTING.md)

## License

[Apache License 2.0](LICENSE). Models and third-party components keep their own licenses: see
[THIRD-PARTY.md](THIRD-PARTY.md).
