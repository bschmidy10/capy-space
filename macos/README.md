# Capy Space for macOS (menu-bar app)

A small Swift app that does on the Mac what the WinForms overlay (`overlay/MyRecallOverlay`) and the tray
(`app/tray.py`) do on Windows: it keeps Capy Space's web UI (`app/web`, served by the local hub) loaded in a
`WKWebView` and shows it over the screen with a global shortcut.

## What it does

- **Menu-bar item** (no Dock icon): Open Capy Space, Clipboard, Meeting notes, Pause/Resume recording,
  Preferences & privacy, Quit.
- **Global shortcut:** ⌥Space by default. Change it with `"mac_hotkey": "cmd+shift+space"` in `config.json`
  (modifiers `cmd`, `shift`, `option`, `ctrl`; F-keys may be used alone). It uses Carbon `RegisterEventHotKey`, so it
  needs no Accessibility or Input Monitoring permission. If another app already owns the shortcut, the menu says so.
- **Full-screen panel** on the screen with the pointer. It hides on Esc, the ✕ button, or a click into another app,
  and gives focus back to the app you were in. Between uses the page stays loaded, so it appears instantly.
- **`capy:` links** (and the older `myrecall:`): `open "capy:what%20did%20I%20work%20on%20today"` sends the question to
  Capy, then opens it, exactly like `app/launch.py` on Windows. A bare `capy:` just opens Capy Space. The schemes are
  declared in `Resources/Info.plist`, so macOS registers them when the app is first opened.
- **The web UI is unchanged.** It talks to its host through WebView2's `window.chrome.webview`; the app injects an
  object with the same shape (`WebBridge.swift`), so `ui.js` runs its overlay mode as it does on Windows.

## Same safety rules as the Windows host

`CapyCore/HubOrigin.swift` is a port of `HubOrigin.cs`:

- The page can only be `http://127.0.0.1:<web_port>/`; every other navigation is cancelled and every other load is
  blocked by a WebKit content rule list (only the hub, its own blobs and inline images get through). If those rules
  can't be compiled, nothing loads.
- Only the hub's home page in the main frame can send `hide` / `ready` to the app.
- Capy's own images open in the page's lightbox; no other pop-up windows open.
- The panel has `sharingType = .none`, the Mac equivalent of `WDA_EXCLUDEFROMCAPTURE`, so it stays out of
  screenshots and screen sharing. (ScreenCaptureKit on recent macOS versions may still capture such windows; Capy's own
  Mac screen capture should skip its window explicitly when it's built.)

## Where it looks for Capy

`~/Library/Application Support/MyRecall` (the Mac counterpart of `%LOCALAPPDATA%\MyRecall`), or `$CAPY_ROOT`:
`config.json` for `web_port` (default 18200) and `mac_hotkey`, and `data/token.txt` for the launcher token. Until the
hub answers there, the menu shows "Waiting for the Capy Space service…" and the app retries in the background.

The app doesn't start the Python service itself yet: the server still has Windows-only pieces (see
[PORTING.md](../PORTING.md)). Start the hub yourself while those are ported.

## Build

Needs Xcode 15 or later (or the Command Line Tools) on macOS 13 or later.

```bash
cd macos
swift test                # origin rules, config, capy: links, shortcut parsing
./build-app.sh            # build/Capy Space.app, universal, ad-hoc signed
./build-app.sh --install  # also copy to ~/Applications and register capy: links
```

Set `CODESIGN_IDENTITY` to a Developer ID to sign for distribution. CI builds the app on every change under `macos/`
(`.github/workflows/macos.yml`) and uploads it as an artifact.

## Not done yet

- A blurred-screen backdrop like Windows (needs Screen Recording permission; the page uses its own background).
- Starting and supervising the hub service, Click to Do, live captions and the other tray items that depend on
  Windows-only helpers.
- Launch at login (`SMAppService`) and a notarized release build.
