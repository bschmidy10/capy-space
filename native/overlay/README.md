# Side-by-side Windows overlay

The Rust candidate hosts the existing hub in WebView2. It uses the exact window title `Capy Space`, class `CapySpace.RustOverlay.1`, instance mutex `Local\MyRecall.RustOverlay`, and profile `MyRecall/data/overlay-rust-webview2`. C# is the default. The optional Rust host also holds the C# lifetime mutex `Local\MyRecall.Overlay` so only one host opens in a logon session. Each private rehearsal uses its own mutex namespace. All cooperating launchers must inherit `CAPY_OVERLAY_HOST=rust` before startup for Rust operation. A process already running retains its original selection.

The first instance accepts `--url=<hub startup URL>` plus an optional command. It resolves LocalAppData through the Windows known-folder API and reads the port independently from `MyRecall/config.json`. The URL must be the root of that configured numeric loopback origin. The host enables navigation only after installing top-level, frame, external-scheme, popup and all-source request handlers. Proxy/resolver arguments restrict direct connections to the pinned hub. A permitted popup image from the hub root goes to its lightbox.

Subsequent invocations forward one recognized command to a uniquely identified candidate process with the same executable path. The receiver checks the `WM_COPYDATA` tag, sender parameter, byte count, UTF-16 terminator and command vocabulary before queueing it. The wire uses a zero sender HWND and carries no sender credential. Successful delivery acknowledges queueing. It does not acknowledge paint or authenticate the calling application.

`prep` calls `backdrop::grab` with the monitor rectangle under the cursor and retains the in-memory result for up to three seconds. `show [view]` posts a handoff to the verified root document and reveals the cloaked window on paint acknowledgement or after the 160 ms fallback. `hide` restores the previous foreground window when it still belongs to the recorded thread/process and remains visible. A new navigation invalidates page readiness and cached pixels. The host requires Windows display affinity `WDA_EXCLUDEFROMCAPTURE` before showing its window.

## Reproduce the release rehearsal

Run from the repository root on the Windows ARM64 build machine with the pinned dependencies cached.

```powershell
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
$env:CARGO_TARGET_AARCH64_PC_WINDOWS_GNULLVM_LINKER = 'rust-lld'
cargo test --manifest-path native/Cargo.toml --locked --offline -p capy-overlay
cargo build --manifest-path native/Cargo.toml --release --locked --offline -p capy-overlay
$candidate = & .\venv\Scripts\python.exe -I -B native\overlay\stage_candidate.py
.\venv\Scripts\python.exe -I -B native\overlay\tests\smoke.py --candidate $candidate
.\venv\Scripts\python.exe -I -B native\overlay\tests\origin_smoke.py --candidate $candidate
```

To stage the optional host, run the package-specific locked release build above followed by:

```powershell
.\venv\Scripts\python.exe -I -B native\overlay\stage_candidate.py --install
.\venv\Scripts\python.exe -I -B native\overlay\tests\test_selection.py
.\venv\Scripts\python.exe -I -B native\overlay\tests\launcher_smoke.py
```

The installer verifies SHA-256 for both files, publishes them together under `overlay/rust/<bundle>` and checks existing packages before reuse. Python verifies both pins again at launch. The ARM64 gnullvm package build disables the PE link timestamp. A blanket `--workspace` build unifies additional dependency features and produces different bytes. Use `-p capy-overlay` to reproduce the approved pair.

The packager places the executable and its matching ARM64 `WebView2Loader.dll` in a content-addressed directory under `native/target/overlay-candidate`. The Advapi32 file used by gnullvm during linking stays in the build directory.

The GUI tests create a fresh private desktop and disposable profile for each run. Fixture mode requires the expected private desktop identity, uses synthetic pixels and suppresses cursor and foreground operations. The UI rehearsal exercises the real hub HTML and scripts, a synthetic streamed answer, capture affinity, cloaking and second-instance commands. The origin rehearsal uses two loopback listeners without a page CSP. It checks a permitted request and a denied destination from the page and three worker types, same-origin and denied frames, redirects, popup handling, the local lightbox, timed reveal and invalidation after navigating away from the root. OS activation, a real external protocol handler and production desktop capture are outside these rehearsals.
