# Capy Space browser extension (Safari and Chrome)

Ask Capy about the page you're reading. The extension sends the page's **text and address**, not a screenshot, to
Capy Space on this computer, and only when you ask:

- the toolbar button (**Ask about this page**, with an optional question),
- the right-click menu (**Ask Capy about this page**, or **Ask Capy about "…"** on a selection),
- or <kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>C</kbd>.

Capy opens with the page attached and answers from it with the local model. The page waits in memory for 10 minutes,
bound to the current unlock, and is never written to disk. Locking Capy drops it. The extension doesn't run in private
windows, reads a page only after you press one of the controls above (`activeTab`), and talks only to `127.0.0.1`.

## Connect it to Capy

1. In Capy, open **Settings › Answers & memory › Browser extension** and press **Connect a browser**.
2. Copy the key, open the extension's popup and paste it. Use the same key in both browsers while it's on screen:
   Capy keeps only its digest, so it shows once. **Make a new key** replaces it, and **Disconnect** turns it off.
3. If you changed Capy's `web_port`, set the same port in the extension's settings.

## Install in Chrome (and Edge, Brave, Arc)

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Press **Load unpacked** and choose this `browser-extension` folder.

## Install in Safari (macOS 13.3 or later, Safari 16.4 or later)

Safari runs web extensions from inside a Mac app, so wrap this folder once with Xcode's converter:

```sh
xcrun safari-web-extension-converter browser-extension --app-name "Capy Space Extension" \
  --bundle-identifier space.capy.extension --swift --macos-only --no-open --project-location /tmp/capy-safari
open "/tmp/capy-safari/Capy Space Extension/Capy Space Extension.xcodeproj"
```

Build and run the app in Xcode, then in Safari turn on **Settings › Advanced › Show features for web developers**,
**Develop › Allow Unsigned Extensions**, and enable **Capy Space** in **Settings › Extensions**. Allow it on
`127.0.0.1` when Safari asks.

## How it talks to Capy

`POST http://127.0.0.1:<port>/browser/v1/page` with `Authorization: Bearer capy-browser-…` and
`{"url", "title", "text", "selection"?, "question"?}`. `GET /browser/v1/status` checks the key. Capy refuses requests
that carry a web page's `Origin` or a cookie, so a site can't send pages in your name. See `app/browserpages.py`.
