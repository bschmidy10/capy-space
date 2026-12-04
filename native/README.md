# Capy Space native runtime

Capy's Windows ARM64 installation uses the same web UI, settings and encrypted databases during the Rust migration. The normal launcher starts the installed service. The standalone Rust hub and WebView2 host can also run together on a disposable Windows desktop for qualification.

## Build and stage

Run `.\native\build.ps1` from the repository root. The script tests the workspace and builds release artifacts with the lockfile and the local Cargo cache. The development machine uses Rust 1.100.1 for `aarch64-pc-windows-gnullvm` and the toolchain's `rust-lld`. Windows supplies WinRT, DPAPI, CNG and SQLite. The overlay also uses the installed Edge WebView2 runtime.

`native/stage.ps1` copies named components to the installation's `bin` directory after checking file hashes. Pass `-ExpectedSha256` with the component IDs and hashes from qualification to reject a concurrent rebuild. A second run with identical bytes is a no-op. Stop the app after active jobs have finished before replacing a loaded DLL. If a replacement fails, the script rolls back the changes it made during that invocation. Keep a previously qualified release when performing an upgrade. Restart using `myrecall.ps1 start`. The authenticated service reports its startup hashes in `/api/status` under `native_files_at_startup`. These are the files present at launch. Individual features load their libraries on demand.

## Feature coverage

- **Image review and screen text.** `pixels` labels diagram components. `vision` calls the local Windows OCR engine with the existing profile languages and returns word boxes in the source raster. Shield's face worker accepts the existing Gray8 byte protocol. Image normalization, rotated review passes and the user's approval remain in the installed app.
- **Local models.** `runtime` verifies the process at the other end of the local model connection. `model` supports bounded text and multimodal requests. The installed host owns the engine and checks the current grant. See [model source](model/src/private.rs).
- **Encrypted storage.** `storage` reads and writes the existing DPAPI profiles and streams version 1 backup archives through Windows CNG. The installed host controls backup selection, staged restore and publication. See [storage implementation](storage/src/backup.rs).
- **Files, Clipboard and Send.** `db` uses the system SQLite engine. The file-index, clipboard and transfer crates have synthetic compatibility fixtures and distinct staging boundaries. See [Find](find/README.md), [Clipboard](clipboard/README.md) and [Send](send/README.md).
- **Shield.** The native library constructs the fixed plugin request body that is previewed before approval. Custom text and image review, settings and outbound transport still go through the installed app's privacy controls.
- **Windows Hello.** The shipped session broker implements the existing per-installation, per-Windows-logon grant. A real verification on a disposable installation survived a Rust hub restart and was revoked by locking the test profile. Ordinary status checks do not prompt for biometrics.
- **History and Clipboard.** The installed service uses the ARM64 History read library and Clipboard writer. The standalone host can serve a timeline, frame pixels, rewind, keyword search, clipboard listings and images. Clipboard manager pin, delete and clear requests check the original grant again before committing. Tests exercise legacy IDs, encrypted payloads, WAL readers and revoked responses.
- **Saved memory.** The native Settings API reads the existing encrypted notes, adds explicit notes and clears memory after the UI confirmation. A generated file from Python and a file written by Rust both passed the opposite runtime's reader. The native explicit-add path uses text deduplication. The installed app can also use its embedder and now falls back to word matching when an old vector has a different width.
- **Protected dictation.** The installed Rust worker uses the Windows desktop speech engine. In five generated-audio comparisons, the Rust and compatibility workers produced identical transcripts.
- **Desktop shell.** `platform` controls the existing overlay. The Rust `overlay` uses an isolated WebView2 profile. The standalone `hub` serves the embedded UI and reports unsupported routes. On Windows, a binary installed as `bin/capy-hub.exe --installed` resolves its own profile, exclusively binds the configured loopback port and checks the original Windows Hello grant for private data. Its default stdin-token mode serves a disposable UI without opening an installation. The full service is still the default launcher target. See [host qualification](overlay/README.md) and [platform dependencies](platform/PORTS.md).
- **Features still using the existing runtime.** These include the tray and supervisor, agent orchestration, SIM, web research, microphone and meeting workflows, media generation and editing. The full installation still requires its Python environment and native inference runtimes.

## Local acceptance checks

Run `.\native\build.ps1 -VerifyBridges` to check the release against the installed application’s data formats and HTTP contracts. The checks create their own test profiles. Run the following in the project root on Windows after building the release. The Python interpreter in these commands is the test driver. Both application processes in the last test are native release executables.

```powershell
.\venv\Scripts\python.exe -B qualification\native_vision\compare.py
.\venv\Scripts\python.exe -B native\overlay\tests\native_pair.py
.\venv\Scripts\python.exe -B native\hub\tests\memory_interop.py native\target\release\capy-hub.exe
```

The vision check compares complete OCR line/word geometry across five generated rasters, then checks the inbox face detector against the project's synthetic portrait. The two-process test creates a private desktop and disposable browser profile, opens the authenticated local home page, checks capture exclusion, hides and reopens the overlay, and closes both processes. It never reads the interactive desktop. For a real biometric check, `native/session/tests/manual_hello.py` takes the hub and broker executable paths and opens a disposable profile. Click its Unlock button to test verification, restart and revocation. Physical hotkeys and cross-device transfers also have separate acceptance checks.
