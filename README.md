# Capy Space

A private AI assistant for Mac and Windows that runs on your computer. Capy remembers what you've seen on screen,
answers questions about your files, meetings and clipboard, looks up live information when you ask for it, and can
carry out tasks in your apps one approved step at a time. The models run locally; your history, files and screen
never leave the machine.

Capy Space is young software made by one developer. It is tested on an Apple Silicon Mac and on a Windows 11 laptop
with a Snapdragon X Elite. Reports from other machines are welcome.

## What it does

- **Screen history** ("what was that article about…?"): searchable snapshots of what you've seen (images encrypted), with
  apps, websites and private windows you choose excluded, and secrets (passwords, card numbers) blanked out
- **Chat with Capy**: a local model on the GPU (Metal on a Mac), the NPU (Snapdragon) or the CPU, with web lookups
  for live questions and explicit searches when you allow them
- **Files**: find documents and photos by meaning ("the lease PDF", "beach sunset photo") and ask what's inside them
- **Screenshots**: find a screenshot by the words in it ("the screenshot with the tracking number"). Capy reads new
  screenshots on the device and leaves recognized secrets out of what it stores. On by default on Windows; on a Mac,
  turn it on in Settings › Features & power (macOS asks once to let Capy read the Desktop)
- **Meetings and captions**: local transcription and notes, with a "Take meeting notes?" prompt when a call starts
- **Tell me when**: "tell me when this drops below $200", "let me know when the export finishes". Capy checks a public web
  page every 15 minutes for up to 30 days, or an open window every 30 seconds for up to a day, and notifies you once.
  Pages are opened without your sign-ins and pause while Capy Shield is on; window text stays on your computer. See and
  stop alerts on the Alerts page
- **"Do it for me"**: an agent that works your apps and asks before every change (details below)
- **Power-aware**: background work slows down on battery; on a Mac, Capy's low-power mode turns on by itself on low
  battery or with macOS Low Power Mode
- **Capy Shield**: keep private details out of web searches, block other web requests and microphone or system-audio
  recording, and swap personal details for labels before a question you approve goes to a cloud model or another AI app
- **Fix selected text** (⌃⌥F on a Mac): select text in any app, then fix, shorten, translate or answer it with the
  local model, and see the result before it replaces anything
- **Screenshots** (⇧⌘S on a Mac, Ctrl+Alt+S on Windows): capture an area or a window, mark it up (arrows, boxes,
  highlights, blur, text, numbered steps), measure pixels, pick colors, copy the text in a shot, pin a shot above every
  app, or capture a long page while it scrolls (Ctrl+Alt+R; on a Mac, set a shortcut in Settings). Each shot is copied, saved to Pictures › Capy
  Screenshots and listed in Clipboard history

### "Do it for me" on each platform

Capy plans each step, shows it to you, and only acts after you approve it. It never types passwords or other
secrets, and it won't type into password fields.

- **Mac**: Capy reads and works app windows through the macOS Accessibility API. It can list and bring windows to the
  front, press buttons and menu items, fill in fields, type, press key combinations (with ⌘ shortcuts) and open
  apps. It needs the **Accessibility** permission for Capy Space (System Settings › Privacy & Security ›
  Accessibility). From macOS 27.3 it is called **System & App Protection Override**, and you add Capy Space with **+**. Capy can also change Mac settings for you (Dark Mode, Do Not Disturb, volume, brightness, Wi-Fi and
  Bluetooth) and reads each one back to confirm it took.
- **Windows**: the same agent works through Windows UI Automation and keyboard input, and changes Windows settings
  the same way.

## Requirements

**Mac**

- A Mac with Apple Silicon (M1 or later) running macOS 14 Sonoma or later
- 16 GB of memory recommended. Macs with 8 GB get the smaller Gemma 4 E2B chat model; Macs with 32 GB or more
  can add a smarter chat model from **Media setup…** (Gemma 4 26B A4B, or Qwen4-35B-A3B with 48 GB or more), and Macs with 36 GB or more can add deep think (Inkling 2
  Mini, about 18.8 GB) for hard questions
- About 8 GB of free disk space for the app and the core models
- Nothing else for the disk image: Python, llama.cpp (with Metal) and Capy's code come inside the app. A source
  install needs Python 3.11 to 3.14 (`brew install python@3.13`) and Git.

**Windows**

- Windows 11 (ARM64 or x64), 16 GB RAM or more, about 8 GB of free disk space for the core models
- [Python 3.11](https://www.python.org/downloads/) for your PC's architecture
- [.NET 9 Desktop Runtime](https://dotnet.microsoft.com/download/dotnet/9.0) (for the full-screen overlay)
- [Git](https://git-scm.com/download/win) for a source install
- **Snapdragon X PCs**: [GenieX CLI](https://geniex.aihub.qualcomm.com) to run the chat model on the NPU
  (optional: without it, Capy uses llama.cpp on the CPU)
- Intel and AMD PCs: x64 builds of every component are published and their tests pass under x64 emulation, but
  Capy Space has not run on real Intel or AMD hardware yet
- Prebuilt native components for ARM64 and x64 come with each release (the installer downloads and verifies them).
  To build them yourself: the [Rust toolchain](https://rustup.rs); for an x64 build on an ARM64 PC also
  `rustup target add x86_64-pc-windows-gnullvm` and `rustup component add rust-mingw --target x86_64-pc-windows-gnullvm`,
  then `cargo build --release --target x86_64-pc-windows-gnullvm --workspace --exclude capy-overlay --exclude capy-hub`
  in `native/`

## Install

### Mac

Download `Capy-Space-macOS.dmg` from the [latest release](https://github.com/bschmidy10/capy-space/releases/latest),
open it and drag Capy Space to Applications. The app is signed and notarized by Apple, so it opens on first launch
without a warning. Open Capy Space from Applications, then use the menu-bar icon or **⌥Space** to open it. The app
lists the local chat, vision and search models with their sizes and offers to download them. Later updates arrive
through **Help › Check for updates…** in the menu-bar menu.

macOS asks for each permission the first time a feature needs it: **Screen Recording** for screen history and
meeting audio, **Accessibility** for "Do it for me" and reading window text, **Microphone** and **Speech
Recognition** for voice and captions. Voice, live captions and meeting notes use Apple's on-device speech
recognizer, so they need no extra download. **Media setup…** in the menu installs photo search, natural voice and the
larger chat models when you want them. See [macos/README.md](macos/README.md) for how the app works and
[PORTING.md](PORTING.md) for the platform feature list.

Or install from source, which runs the code in the clone:

```bash
git clone https://github.com/bschmidy10/capy-space ~/Library/Application\ Support/MyRecall
cd ~/Library/Application\ Support/MyRecall
./install-mac.sh --check   # what's installed and what's missing; changes nothing
./install-mac.sh           # Python packages, llama.cpp (Metal) and the models, asking before each download
./myrecall.sh open         # opens the web UI; ./myrecall.sh stop|start|status
```

### Windows

Download `CapySpace-Setup.exe` from the [latest release](https://github.com/bschmidy10/capy-space/releases/latest)
and run it (release builds are code-signed once [signing is set up](installer/SIGNING.md)). It installs for your
account only (no administrator rights), lists every download and the model terms
before fetching anything, and later updates itself from new releases. It needs Python 3.11 and the .NET 9 Desktop
Runtime (`winget install Python.Python.3.11 Microsoft.DotNet.DesktopRuntime.9`).

Or install from source, which updates from release tags with `update.ps1`:

```powershell
git clone https://github.com/bschmidy10/capy-space "$env:LOCALAPPDATA\MyRecall"
cd "$env:LOCALAPPDATA\MyRecall"
.\install.ps1 -Check   # shows what's installed and what's missing; changes nothing
.\install.ps1          # sets up Python packages, asks before each download, starts Capy
```

Some Windows extras (voice, the larger "deep think" model and live captions) use further
optional models; see [THIRD-PARTY.md](THIRD-PARTY.md).

### Models

Capy installs into `~/Library/Application Support/MyRecall` on a Mac and `%LOCALAPPDATA%\MyRecall` on Windows (its
original working name). It asks before every download and shows its source and size:

| Model | Used for | Size | License |
|---|---|---|---|
| [Gemma 4 E4B](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF) (Q4_0 + vision projector; on a Mac, [Google's QAT Q4_0](https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf)) | chat, reading screenshots | ~4.9 GB (Mac 5.7 GB, plus a 60 MB drafter that makes answers faster) | Apache-2.0 |
| [Gemma 4 E2B](https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf) (QAT Q4_0, on Macs with 8 GB of memory) | chat, reading screenshots | ~3.9 GB | Apache-2.0 |
| [EmbeddingGemma 300M](https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF) | search by meaning | 318 MB | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) |
| [EmbeddingGemma 2](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF) + projector (optional) | photo search by look | 825 MB | Apache-2.0 |
| [Gemma 4 26B A4B](https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf) (QAT Q4_0 + vision projector, optional, Macs with 32 GB or more) | smarter chat | ~15.6 GB | Apache-2.0 |
| [Qwen4-35B-A3B](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) (UD-Q4_K_XL + vision projector, optional, Macs with 48 GB or more, instead of the 26B) | smarter chat | ~37 GB | Apache-2.0 |
| [Kokoro-82M](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0) (ONNX + voice pack, optional) | natural voice for spoken replies | 354 MB | Apache-2.0 |
| [Inkling 2 Mini](https://huggingface.co/unsloth/Inkling-2-Mini-GGUF) (UD-Q4_K_XL + vision projector + DSpark drafter, optional, Macs with 36 GB or more) | deep think | ~18.8 GB | Apache-2.0 |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) server | runs the models | ~15-40 MB | MIT |

## Use

**Mac**

- **⌥Space** opens Capy over your screen (or brings it forward), **⌃⌥V** the clipboard and **⇧⌘S** a screenshot; or
  use the menu-bar icon. Click to Do, Live captions and Scrolling screenshot get shortcuts in Settings ›
  Appearance & shortcuts.
- **⌃⌥A** opens Quick Ask, one bar that finds apps, files, clips, snippets and the words in your screenshots. Start with
  `clip`, `snip`, `shot` or `file` to search only those
- Turn on **Double-tap ⌘** to open or close Capy Space, or **Hold ⌘ to talk**, in Help › Keyboard shortcuts.
  To choose a window, click **Add current window** in Ask Capy.
- **Show Capy Space as › Side panel** in the menu keeps Capy as a narrow column beside your apps
- **Ask Capy about this** in the Services menu sends selected text or files to Capy, and Finder's Quick Actions
  summarize a file, ask about it or find similar files
- Shortcuts and Siri can ask Capy, search your history or files, and summarize the clipboard
- Shortcuts and Spotlight can take a screenshot, keep the Mac awake, shrink files and paste from the paste stack
- Private data (history, files, meetings) is locked behind **Touch ID** or your Mac password

**Windows**

- Open Capy with the **Copilot key**, **Ctrl+Alt+A** for the mini bar, the Start menu entry, or `.\myrecall.ps1 open`
- `.\myrecall.ps1 start | stop | status`
- Private data (history, files, meetings) is locked behind **Windows Hello**

**Browser (Safari, Chrome, Edge)**

- The [browser extension](browser-extension/README.md) adds **Ask about this page** to the toolbar and the right-click
  menu. It sends the page's text and address (not a screenshot) to Capy on this computer, only when you ask

## Privacy

Everything Capy records stays on your computer, in `~/Library/Application Support/MyRecall/data` on a Mac and
`%LOCALAPPDATA%\MyRecall\data` on Windows. Snapshot images and notes are encrypted with a key in your login Keychain
on a Mac, and for your Windows account (DPAPI) on Windows. On macOS, screen text, window titles, clipboard search and file
search indexes also use Keychain-backed encryption. Capy migrates existing indexes on first launch. Old backups and
filesystem snapshots can still contain copies made before migration. On Windows, the search indexes rely on account
file permissions and BitLocker when enabled. Capy requires the configured device unlock for protected searches.
Web lookups send only the question (or your home city for the briefing's weather) to the sources shown in the
answer. Nothing is uploaded anywhere else, and there is no telemetry. **Settings › Privacy & recording › Privacy
dashboard** shows what's being recorded, what's excluded, how much disk each part uses, and every web request Capy
Shield allowed since Capy started.

**Capy Shield is on after a fresh install.** Web answers work the same with Shield on or off. Shield's job is to keep
private details out of what is sent. Use the globe immediately left of **Add current window** in Ask Capy, or
**Settings → Web answers → Go online for live questions**, to turn automatic searches off. You can still start a question
with “Search the web for”. Try “Is GitHub down?”, “What time is it in Tokyo?” or “What's the weather in Chicago?”.

With Shield on, before anything is sent:

- Email addresses, phone numbers, street addresses, card, account and other long numbers, IP addresses, private links and
  file paths, full names of people from your meetings and your **Always hide** list are removed from the question. Capy
  searches with the rest and tells you it left something out.
- A question with a password, key, card or ID number isn't sent at all. Neither is one that is only private details, or
  one about your own things (“my inbox”, “this window”).
- Capy doesn't send your conversation, saved city, window contents, attachments, cookies or Brave Search key. Temporary
  chat stays local.
- A name or detail Capy doesn't recognize can still be sent, so add words that must never leave to **Always hide**.

The question or lookup terms can go to Bing, DuckDuckGo, Wikipedia, Wikidata, Google News, Open-Meteo (time zones),
Apple Support, or GitHub and Cloudflare status pages. Weather and prices come from ordinary web results. For a general search Capy also opens up to
five of the top result pages (six for research) to read the answer. It does not follow links inside those pages.
**Do it for me** can search and read pages under the same rules. With Shield on, a source opens in your browser when you
click it if it came from a search since Capy started, or if its address carries no extra data.
Shield continues to block other outbound requests and microphone or system-audio recording.

### Let other AI apps search your memory

Claude Desktop and other apps that support MCP can search your screen history, files and meeting notes through Capy.
It's off until you turn it on in **Capy Shield › Let AI apps search your memory**: **Connect Claude Desktop** adds
Capy to Claude Desktop's settings (quit and reopen Claude Desktop afterwards), and **Set up another app** shows the
MCP settings to paste into Cursor, VS Code or any other MCP app.

- Every search waits for you. Capy Shield opens with the app's name, what it wants to search and the exact search
  text, and you press **Allow once** or **Deny**. No answer within 50 seconds counts as Deny.
- Capy has to be unlocked to allow a search, and the search stops if Capy locks.
- The tools only search and read: nothing can be changed, deleted, recorded or sent. File results carry the name and
  page, not the full path.
- While Shield is on, personal details in the results are swapped for labels such as `[NAME_1]`: people from your
  meetings (unless the search names them), contact details, addresses, card and account numbers, passwords, private
  links and your **Always hide** list. Names Capy doesn't know can still show. With Shield off, only card numbers,
  IBANs, ID numbers, keys, passwords and your list are hidden.
- Every request is logged with the app, what it searched, the search text and your answer. Capy Shield shows the full
  list. The privacy dashboard shows it without the search text.
- **Turn off** stops every app at once and removes Capy from Claude Desktop's settings.

The MCP server is `app/capymcp.py` (standard library only). It runs when the other app starts it and only talks to
Capy on 127.0.0.1 with a key that works for nothing else.

## Development

- Python app: `app/`; web UI: `app/web/`; Windows native components (Rust): `native/` (`native\build.ps1`, then
  `native\stage.ps1 -Component <name>`)
- Mac app (Swift): `macos/` (`swift test`, then `./build-app.sh`; see [macos/README.md](macos/README.md))
- Python tests: `venv/bin/python -m unittest discover -s tests` on a Mac,
  `venv\Scripts\python.exe -m unittest discover -s tests` on Windows. CI runs the whole suite on both. Tests that
  need the other platform skip themselves.
- Native component tests: `cargo test` in `native/`
- Porting notes for other platforms: [PORTING.md](PORTING.md)
- UI text and translations: [TRANSLATING.md](TRANSLATING.md)
- The project website: `site/` (see [site/README.md](site/README.md))

## License

[Apache License 2.0](LICENSE). Models and third-party components keep their own licenses: see
[THIRD-PARTY.md](THIRD-PARTY.md).
