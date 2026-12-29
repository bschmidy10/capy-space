# Capy Space for macOS (menu-bar app)

A small Swift app that does on the Mac what the WinForms overlay (`overlay/MyRecallOverlay`) and the tray
(`app/tray.py`) do on Windows: it keeps Capy Space's web UI (`app/web`, served by the local hub) loaded in a
`WKWebView` and shows it over the screen with a global shortcut.

## What it does

- **Menu bar hub**: Click the Capy Space icon for everything in one place (`StatusPopover.swift`). From the top: a
  banner only when something is wrong (the service is starting or down, Screen Recording access is missing, screen
  history is paused, the shortcut is taken) with the button that fixes it; **Reply ready** when an answer finished
  while Ask Capy was closed; one field, **Quick Ask or search clipboard…**, where typing filters your clipboard
  history right under it, ↓ chooses a clip, and **Return** hands the text to Quick Ask; a Control Center-style grid of
  every switched-on tool, each captioned with its one name (Click to Do, Snippets, Screenshot, Scrolling screenshot,
  Live captions, Meeting notes, Window layouts, Quick file fixes, Drop shelf, Keep awake; Screen
  history has its own switch, and rarely used tools such as Uninstall apps are in the menu's **Tools** only); the
  clipboard; screen history's switch; and **Open Capy Space**.
  The grid is read from Settings › Toolbox (`GET /api/toolbox`, ordered by `MenuBarHub` in CapyCore), so a tool added
  to `app/toolbox_tools` shows up by itself; **Customize…** opens Settings › Toolbox. The last list is cached, so the
  grid is there the moment the popover opens. Tiles act on the first click and tint while their tool is on (Keep
  awake, Live captions, meeting notes); click Keep awake to toggle it, right-click it for a time limit, and click
  Window layouts for saved layouts. ⌘, opens Settings. Right-click or Control-click the icon (or **⋯**) for the menu:
  the service's state, **Open Capy Space**, **Quick Ask…**, **Tools**, **Show Capy Space as** (Full-screen
  overlay, Window, Side panel), **Pause screen history**, **Settings…**, **Help** (version, **Check for updates…**,
  permissions, keyboard shortcuts, setup, Troubleshooting) and **Quit**.
- **Live icon**: the icon is a one-color template of Capy with one badge: red while meeting notes are recorded
  (from any source, and above every other badge), an accent dot for a waiting reply, an accent ring while one is
  written or Click to Do reads the screen, orange without Screen Recording access, grey while history is paused. It
  dims while the service starts or is down. The server pushes these changes over `data/overlay.sock`
  (`hubmac.watch_menubar`); regenerate the artwork with `tools/menubar_template.py`.
- **Clipboard in the menu bar**: **⌃⌥V** opens the popover on the clipboard alone (a click on the icon opens the full
  hub, with the same list) on a search field over your recent
  clips (text, files and copied images, pins first). Type to search, ↑↓ to choose, **Return** to copy, **⌥Return**
  to copy and paste into the app you were in (needs Accessibility), **⇧** for plain text, **⌘1–⌘9** to paste one of
  the first nine, **⌥P** to pin, **⌥S** to add a clip to the paste stack and **⌥⌫** (with the search empty) to
  delete the clip you arrowed to, with **Undo**. **⌥⇧letter** pastes a visible pin by its assigned letter (up to 26).
  Clipboard settings let you swap Return and Option-Return, hide hover previews, add excluded pasteboard types,
  and set the active polling interval from 100 to 2,000 ms. **⌃⌥⇧V** pastes the stack's clips one by one into the app in front. Right-click a clip for the same commands. It reads the same history as
  the Clipboard page, so locking Capy Space hides it and copied images and screenshots show as thumbnails, like Maccy ("Save copied images" is on by default for new installs; turn it on in Clipboard settings on an older one).
- **Runs the server**: starts `venv/bin/python app/myrecall.py` from the install folder, restarts it if it crashes,
  and stops it (SIGTERM, so meeting notes are saved) when you quit. The packaged app always uses its sealed runtime
  and requires its own authenticated child. macOS grants Screen Recording and Accessibility under "Capy Space".
- **Glass panel**: the panel is a live blur of the desktop (NSVisualEffectView) with the page tinted on top, like the
  Windows overlay's blurred screenshot but without needing a screenshot. Reduce Transparency makes it solid.
- **Compact side panel**: **Show Capy Space as › Side panel** in the menu, the side-panel button in the hub's header, or
  Tools › Compact side panel docks the hub as a narrow full-height column on the right of the display under the
  pointer, beside your apps (the counterpart of the Windows hub's compact mode). On macOS 26 it is one sheet of
  Liquid Glass (`NSGlassEffectView`); earlier versions and Reduce Transparency use the sidebar material. It floats
  over other apps and stays put when you click into them; drag its left edge to change the width (double-click for
  the default, 420 pt). While hidden it is ordered out and the page pauses every animation, and while another app is
  in front the older material goes flat instead of re-blurring what moves behind it. ⌥Space shows and hides it;
  toggle again to undock back to the overlay or window.
- **Desktop widget**: **Capy Space Today** (small, medium or large; right-click the desktop › Edit Widgets) shows
  the morning briefing, your next meetings from Calendar and recent moments from screen history. The widget is a
  sandboxed extension (`Sources/CapyWidget`) that never talks to the server: the app writes a small snapshot into
  the shared app group container every 10 minutes (`WidgetFeed.swift`), only while a Capy widget is on the desktop,
  and deletes it when the last one is removed. While Capy is locked the widget keeps only the greeting, date and
  weather. Calendar access is asked the first time a widget is added. Clicking opens Ask Capy, Meetings or Screen
  history (`capy://open/<view>`). A Developer ID build uses the team-prefixed app group, which macOS allows without asking; set `CAPY_APP_GROUP` to override.
- **Clipboard shortcut**: ⌃⌥V opens the clipboard view (`"mac_clipboard_hotkey"`, or `"off"`).
- **Live Captions**: a shortcut you set in Settings (`"mac_captions_hotkey"`, off by default), the menu's Tools, or the hub's Live captions tile shows a
  floating caption bar (`CaptionPanel.swift`). The server listens and translates (`app/captions_mac.py`); the bar
  polls `/api/captions/state` while open and stops captions when closed. It never takes focus and is kept out of
  screenshots.
- **Quick Ask** (the mini bar): **Quick Ask…** in the menu, the hub's field, or a shortcut you set in Settings › Shortcuts (`"mac_minibar_hotkey"`, off by default), opens a small ask box over
  any app (`MiniBarPanel.swift`, the counterpart of `app/minibar.py`). Answers stream from `/api/quick` and
  follow-ups keep the previous turn. **Ask about my screen** attaches a picture of the display you were on, taken
  as the bar opens and only when Capy already has Screen Recording. The app you were in stays active; Esc or a
  click elsewhere closes the bar, and **Open in Capy Space** continues in the hub. Locked answers offer Touch ID.
- **Active Overlay**: choose it in Settings › Window mode. A small Capy follows the pointer
  (`ActiveCompanion.swift`); ⌥Space or a click on the Capy opens a panel about the window under the pointer, and
  **Ask** answers from the control at that point (Accessibility) and a picture of that window (Screen Recording),
  read by the server (`app/activecontext_mac.py`) only when you ask. Either permission alone is enough for Ask.
  **Do it** proposes one operation on that control (press, select, expand, or fill a field), which runs only after
  you approve it in the panel; it needs Accessibility. When the task asks you something, type the answer in the
  panel. Capy checks the same window is still at that point before it sends a question, an approval or an answer.
  The wake word and `capy:` launches open the same panel. Design notes: [ACTIVE-OVERLAY.md](ACTIVE-OVERLAY.md).
  The app you point at stays active, and the Capy and panel are kept out of screenshots. On macOS 26 they are
  Liquid Glass (solid with Reduce Transparency) and follow Settings › Theme; long answers scroll in the panel. The
  Capy moves only when the pointer does, so it costs nothing while you aren't moving the mouse.
- **Server control**: the server shows and hides the panel through `data/overlay.sock` (owner-only; callers from
  other user accounts are refused), e.g. after "Open as a window" or the wake word.
- **Global shortcut:** ⌥Space by default. Change it with `"mac_hotkey": "cmd+shift+space"` in `config.json`
  (modifiers `cmd`, `shift`, `option`, `ctrl`; F-keys may be used alone). It uses Carbon `RegisterEventHotKey`, so it
  needs no Accessibility or Input Monitoring permission. If another app already owns the shortcut, the menu says so.
  It means "bring Capy to me": it hides Capy only when Capy is on screen and has the keyboard, and otherwise brings
  the overlay, window or side panel forward. A shortcut or tile for another page switches to that page. A new install
  has three global shortcuts on (⌥Space, ⌃⌥V clipboard, ⇧⌘S screenshot); Click to Do, Live Captions, Quick Ask and
  Scrolling screenshot are off until set in Settings, and an install upgraded from before keeps the ones it had.
  **Check Shortcuts…** also names clashes with macOS's own shortcuts (input sources, Spotlight) and with VoiceOver's ⌃⌥.
- **Keyboard focus**. The full overlay waits until Capy Space is the frontmost app, its panel is the key window
  and its web view has the keyboard. If the previous editor is still active, Capy asks macOS to bring the
  running app forward once. If another app takes focus or the handoff times out, the overlay stays
  closed. The docked panel can stay open while you work in a different app.
- **Double-tap Command** opens Ask Capy or closes the overlay. If a window or side panel is behind another app,
  the gesture brings it forward. Enable it in Keyboard shortcuts. It uses listen-only Input Monitoring and stays
  off on new installs until you turn it on. Upgrades keep your setting.
  To ask about a window, select **Add current window** in Ask Capy or use **Go to** (⇧⌘K). Review the window
  label, choose **Use window**, and send a question to capture it.
- **Hold Command to talk:** Hold one Command key on its own for a moment (0.4 s) and speak. The screen dims and
  blurs slightly while a glass card shows your words live; let go and Ask Capy opens with the question and answers or
  acts on it. Any other key, modifier or click cancels, so ⌘ shortcuts are unaffected. Speech is recognized by macOS's
  on-device recognizer only (Microphone and Speech Recognition permissions, asked on first use): Apple's
  SpeechAnalyzer on macOS 26 and later, once macOS has fetched its model for your language after the first hold, and
  SFSpeechRecognizer before that and on macOS 14-15. The microphone is on
  only while you hold. It shares the double-tap listener and, like it, is off until turned on in the menu
  (Help › Keyboard shortcuts).
- **Permissions checkup**: Help › **Permissions checkup…** (or Settings › Privacy & recording) lists
  Screen Recording, Accessibility, Input Monitoring, Microphone, Speech Recognition, Automation and Notifications,
  what each is for, whether it's allowed, and a button that asks macOS or opens the right System Settings pane
  (`PermissionsCheckup.swift`). It opens once by itself on first launch and rechecks every two seconds while open.
  Closing it that first time opens Ask Capy, restarting the service first if Screen Recording or Accessibility was
  just allowed. Until the chat model has downloaded, Ask Capy shows its progress (`/api/setup`) and offers questions
  that don't need it.
- **Privacy dashboard**: Settings › Privacy & recording › Privacy dashboard shows what Capy records right now, what it
  never records, disk use per part of the data folder, and every connection beyond the Mac that Capy Shield let
  through since the service started (host names only; `app/privacyreport.py`, `shieldpolicy.allowed_requests`).
- **Report a problem…** (Help › Troubleshooting, or Settings › Advanced) saves a zip on the Desktop with the last
  2 MB of each log and basic Mac details. Keys, tokens, passwords, sign-in codes, email addresses and the account name
  are removed first (`CapyCore/LogScrubber.swift`). Nothing is uploaded; the alert offers a prefilled GitHub issue.
- **Remove Capy Space from this Mac…** (Help) stops the service, turns off Open at Login, deletes the Keychain data
  key, the data folder, Capy's chat models in `~/.cache/geniex` and the app's caches and preferences, asks macOS to
  forget its permissions (`tccutil`), moves the app to the Trash and lists the privacy panes to check
  (`RemoveCapy.swift`, `CapyCore/RemovalPlan.swift`). It shows what goes and how much before anything is deleted.
- **Beta updates**: Help › **Get beta updates** switches Sparkle to a second feed,
  `beta-appcast.xml` on the `beta-channel` release, which lists the newest beta and the newest regular release
  (`UpdateFeed.swift`). Turning it off keeps the installed build until a newer regular release.
- **Full-screen panel** uses the safe area on the display with the pointer, leaving room for the camera housing,
  menu bar and Dock. It hides on Esc, the ✕ button, or a click into another app,
  and gives focus back to the app you were in. The page stays loaded between uses.
- **Ask Capy about this** in macOS Services opens a private draft from selected text or up to four local files.
  Unlock Capy first, then send a question when ready. In Capy's **Files** view, press Space on a focused result
  or choose **Quick Look** to preview a supported file.
- **Finder Quick Actions**: right-click a file › Quick Actions (or Services) › **Summarize with Capy**, **Ask Capy
  about this file** or **Find similar files with Capy**, the same three as the Windows Explorer menu. Summarize and
  Ask open the mini bar with the file attached; Find similar opens Capy on files like it from the file index.
- **Shortcuts actions** include **Ask Capy** (returns the answer, so other shortcuts can use it), **Search My
  History**, **Search My Files**, **Summarize Clipboard**, **Open Capy Space**, **Start Meeting Notes** and **Pause
  Screen History**. Siri knows phrases such as "Ask Capy Space" and "Summarize my clipboard with Capy Space", and
  macOS 26 and later can offer the actions in Spotlight. Build the app with full Xcode to include discovery metadata.
- **Toolbox actions** for Shortcuts and Spotlight: **Take Screenshot** (an area or window, the whole screen, or a
  scrolling area; hands the PNG to the next action), **Keep Mac Awake** (until turned off or for 30 minutes to 8
  hours) and **Turn Off Keep Awake**, **Shrink Files** (pictures, PDFs and videos at Light, Balanced or Smallest;
  hands on the smaller copies), and the paste stack's **Paste Next from Paste Stack**, **Add Last Copy to Paste
  Stack** and **Clear Paste Stack**. They run the same code as the menu bar and the hub, so Capy Shield and the lock
  apply the same way: with Shield on, a screenshot is saved but not passed on. Siri and Spotlight also know "Take a
  screenshot with Capy Space", "Keep my Mac awake with Capy Space" and "Paste next with Capy Space".
- **Click to Do › Add to calendar** reads the event, shows it, and asks: **Add to Calendar** saves it to your default
  calendar (it asks only for write access), **Open in Calendar…** opens it to review first.
- **Clipboard history** keeps copied files (their paths, never their contents) with Settings › **Save formatting and
  file lists**, as on Windows. Picking one copies the files again, ready to paste in Finder.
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
`config.json` for `web_port` (default 18200) and `mac_hotkey`. The app learns the native service token from its own
child process after a successful bind. The web view starts with a short-lived, single-use code. A development clone
can explicitly attach to an existing CLI service with `CAPY_ATTACH_EXTERNAL=1`.

Two ways to install:

- **The disk image** (GitHub release): Python, Capy's code and llama.cpp are inside the app and run from there
  (`ServiceSupervisor.swift`, `bundle-runtime.sh`). The data folder holds only settings, history and models. The app
  keeps the data key in the Keychain (`DataKey.swift`, item `data-key-v2`, readable without a prompt only by this app)
  and hands it to the server on stdin; it also cleans the server's environment (no `DYLD_*`, `PYTHON*`).
  If the chat model downloads and the vision projector is interrupted, **Download AI models…** resumes the
  missing projector for the installed model.
- **Media setup…** in the Capy Space menu installs the optional models: photo search, natural voice, smarter chat
  and deep think. It shows free disk space and resumes an interrupted download.
- **Smarter chat** (Apple silicon with 32 GB or more): **Media setup… › Download smarter chat** installs Gemma 4 26B
  A4B (about 15.6 GB), or Qwen4-35B-A3B (about 37 GB) on a Mac with 48 GB or more. Capy uses it once it's installed
  and removes the Gemma 4 12B an earlier version offered. Switch back under **Settings › Advanced › Local model
  tuning**. See [PORTING.md](../PORTING.md#smarter-chat-on-32-gb-and-48-gb-macs).
- Choose **Switch between overlay and window** from the Capy Space menu to open the resizable chat. The details
  panel docks when the window is wide enough.
- **A clone** in that folder: `install-mac.sh` puts `venv/` and `app/` there and builds this app, which then runs the
  clone's code.

## Clipboard images and pins

With image history enabled, opening the unlocked clipboard indexes eligible saved images locally. Search the
recognized words, expand **Text in image**, or choose **Copy Image Text** from the picker menu. The original
image stays available. Use Control-Space for a preview, or drag pinned items in Clipboard to reorder them.
**Manage pin** also offers movement buttons, symbol shortcuts and editing for plain-text pins.

## Screenshot editing

From the menu bar, open **Tools → Recent Screenshots** to reopen an editable capture, start a five-second
capture, or edit the clipboard image. Recent captures use the screenshot history setting and the Clipboard
unlock. Up to eight editable images (160 MB total) stay in memory for this session. Clear this list to
discard the editable copies. Saved PNGs and Clipboard history have their own deletion controls.

Press **V** for curved arrows or **L** for a 2× magnifier. Option-drag an annotation to move it. The Image
menu toggles snapping, rotates the canvas with its marks, adjusts overlay opacity and customizes the Save As
filename. With the color tool, click a color and Shift-click another to compare the contrast ratio.
Cropping, resizing, masking and combining images flatten previous marks. Undo can restore the previous canvas.

### Snippet groups

Under Snippets, open Group and expansion rules. Choose a name, then set a shared prefix, app list, punctuation or Space. Without a delimiter the shortcut expands immediately. App names match exactly ignoring case. You can also enter Mac bundle identifiers and Windows executable names. If the target cannot be identified, restricted groups stay inactive. Includes use the original trigger and respect the included group's app restrictions. Saving changes to a group's rules updates its members. Avoid shortcuts that begin with another complete shortcut. The Mac picker uses `;;` unless a shortcut starts that way.

### Forms and team libraries

Use `{multiline:Description}`, `{pickdate:Due}`, or `{optional:Signature}Best regards{end}` to request a longer answer, insert a local calendar date as YYYY-MM-DD, or include text when a checkbox is selected. Use `{optional:Signature=yes}` for a checked default. Forms allow 12 distinct prompts.

Use a separate shared folder and passphrase for each team. Readers receive copies, publishers send selected templates and contributors sync both ways. The folder provider enforces write access. Set readers to read-only there. Selecting a group also selects future members. Incoming templates and updates stay disabled for review. Removing a selection stops publishing it, leaving existing shared copies in place.

Local statistics count prepared expansions, including cancellations after preparation. Sharing totals is a separate manual action available to writers. Each snapshot replaces this device's entry in the encrypted Capy-Usage.capy file. It includes a random device ID and two lifetime counts for templates that still match the connected library. Remove your totals before disconnecting to clear that entry. Folder providers may retain previous file versions.

## Build

The app needs Xcode 15 or later or a compatible Command Line Tools installation to build. Running `swift test`
also requires XCTest from Xcode. The app runs on macOS 14 (Sonoma) or later.
Bundling the Metal image renderer also requires CMake. A source install can build it into its Capy `bin/diffusion`
directory with `bash macos/build-image-engine.sh bin/diffusion`, then run `bash install-mac.sh --light-image-models-only`
or `bash install-mac.sh --image-models-only`.

```bash
cd macos
swift test                # origin rules, config, capy: links, shortcut parsing
./build-app.sh            # build/Capy Space.app, universal, signed with your Developer ID if you have one
./build-app.sh --install  # also copy to ~/Applications and register capy: links
./build-app.sh --rollback # restore the previous verified build installed by this script
```

Local builds use the first valid **Developer ID Application** certificate in your keychain, so macOS keeps the
permissions you gave the release (Screen Recording, Accessibility and the rest). Without one they are signed ad hoc, and
macOS asks again after each build. Set `CODESIGN_IDENTITY` to pick a certificate, or to `-` for ad hoc. The first time,
macOS may ask whether codesign can use the key: choose **Always Allow**.

CI builds the app on every pull request and on `main` (`.github/workflows/macos.yml`) and uploads it as an artifact.
When GitHub has no Mac free, it cancels the job after about 15 minutes without starting it;
`.github/workflows/macos-retry.yml` then tries again, up to three times. It signs with the certificate in the
`macos-release` environment on builds triggered by a pushed `v*` tag. Development artifacts use ad hoc signing.
For distribution, limit the `macos-release` environment to protected version tags and apply a required reviewer where
available. Add `MACOS_SIGNING_P12` and `MACOS_SIGNING_P12_PASSWORD` for the Developer ID Application certificate. Set
`MACOS_NOTARY_P8` to the base64-encoded App Store Connect team key and configure its `MACOS_NOTARY_KEY_ID`
and `MACOS_NOTARY_ISSUER_ID`. Set `MACOS_TEAM_ID` in that environment to your Apple Developer team ID.
The release workflow signs every executable with the hardened runtime, notarizes and staples the app, puts it in
the disk image, then notarizes and staples the image too. It checks the image and the bundled app against that team
before publishing. Because the app carries its own ticket, the copy in Applications opens on first launch without
**Open Anyway**, even offline. The bundled Python gets the hardened-runtime exceptions in
`Resources/CapyPython.entitlements` (ctypes/PyObjC callbacks, microphone, Apple events), and the release smoke test
checks them. If Apple rejects a submission, `notarize.sh` prints Apple's log, which names each file that failed.
**Betas** follow the same path with a `vMAJOR.MINOR.PATCH-beta.N` tag: the build workflow signs and notarizes it,
and after testing the disk image run **Publish macOS beta** (`macos-publish-beta.yml`) with the tag, the build run and
the tested image's SHA-256. It publishes a pre-release (never "latest") and rebuilds the signed beta feed with
`merge-appcast.py` and `publish-beta-feed.sh`. Publishing a regular release refreshes the beta feed too, so people on
beta get it. A beta older than the newest regular release drops out of the feed.
To verify a downloaded disk image, run:

```bash
bash macos/verify-release.sh /path/to/Capy-Space-macOS.dmg YOUR_TEAM_ID
```

### What the Apple Developer account provides

All of these come from one paid Apple Developer Program membership (individual is fine). Put the secrets and
variables in the `macos-release` environment (Settings → Environments), not at repository level.

| Name | Kind | Where it comes from |
| --- | --- | --- |
| `MACOS_SIGNING_P12` | secret | A **Developer ID Application** certificate (Certificates, Identifiers & Profiles → Certificates → +). Export it with its private key from Keychain Access as a `.p12`, then `base64 -i cert.p12 \| pbcopy`. |
| `MACOS_SIGNING_P12_PASSWORD` | secret | The password you chose when exporting the `.p12`. |
| `MACOS_NOTARY_P8` | secret | App Store Connect → Users and Access → Integrations → **Team Keys** → +, with the Developer role. Download the `.p8` (only offered once), then `base64 -i AuthKey_XXXX.p8 \| pbcopy`. |
| `MACOS_NOTARY_KEY_ID` | secret | The Key ID shown beside that key. |
| `MACOS_NOTARY_ISSUER_ID` | secret | The Issuer ID shown above the team keys list. |
| `MACOS_TEAM_ID` | variable | The 10-character Team ID under Membership details. |
| `MACOS_SPARKLE_PUBLIC_KEY` / `MACOS_SPARKLE_PRIVATE_KEY` | variable / secret | Not from Apple: made once with Sparkle's `generate_keys`, below. |

After downloading the `.p12` and `.p8`, `bash tools/mac-release-setup.sh --p12 PATH --p8 PATH` checks both with
Apple, makes the Sparkle key below (kept in your login Keychain), limits `macos-release` to `v*` tags, and stores
every value above. It needs the GitHub CLI signed in as an admin of the repository.

Keep using the same Developer ID certificate (or a renewal from the same team) and the same bundle ID. macOS keys
Screen Recording, Accessibility, Microphone and the Keychain data key to the app's designated requirement (bundle
ID + team), so updates signed that way keep every permission. Moving from the earlier self-signed or ad hoc builds
to the first Developer ID build asks for those permissions once more. Those earlier builds don't include the
updater, so people install the first notarized release by hand; later releases arrive through **Help › Check for updates…**.

### Built-in app updates

Developer ID releases include Sparkle. The menu-bar menu (**Help**) and Settings show the installed version and
build beside **Check for updates…**. Capy checks the stable feed automatically and asks before installing.
The update feed and disk image both require signatures.

Set up a Capy Space update key with Sparkle 2.10.1's `bin/generate_keys --account io.github.bschmidy10.capyspace`.
Add the printed public key as the `MACOS_SPARKLE_PUBLIC_KEY` variable in `macos-release`. Export the same
key's private part with `bin/generate_keys --account io.github.bschmidy10.capyspace -x /path/to/private-key`.
Store it as `MACOS_SPARKLE_PRIVATE_KEY` in the protected release environment and keep a secure backup of the
key. Use the same key pair across releases. A mismatched key fails verification before publication.

1. Push a `vMAJOR.MINOR.PATCH` tag to build a signed candidate. The macOS workflow uploads the notarized
   disk image, signed feed, checksums, and provenance in `Capy-Space-macOS-verified-release`. A tag leaves
   the public release and stable update feed at their current version.
2. Download the candidate from the successful run. Run `shasum -a 256 -c SHA256SUMS` and
   `bash macos/verify-release.sh Capy-Space-macOS.dmg YOUR_TEAM_ID`. Test the signed installation over the
   current release. Check the displayed version and build, Screen History with the vault locked, and
   persistence of the recording and manual-pause settings across relaunches.
3. For a Sparkle rehearsal, configure `MACOS_QA_DOWNLOAD_PREFIX` in `macos-release` before building.
   Use a directory on a controlled HTTPS host, ending in `/`. Serve the candidate disk image and the
   generated `qa-appcast.xml` there. Test from an isolated previous-version QA install configured to
   read that feed, with the same signing identity, update key, and signature checks. Exercise an up-to-date
   check, an interrupted download and a successful retry.
4. After QA passes, run **Publish verified macOS release** from the default branch with the tag, successful
   build run ID and tested disk image SHA-256. It publishes that disk image and the stable appcast together.
   Keep the previous signed installer available for recovery.

## Measure overlay and idle performance

Open and dismiss a warm overlay several times. Capy's `data/overlay-mac.log` records elapsed milliseconds to
show the panel and to focus the Ask Capy composer after it paints. Run `qualification/mac_battery_sample.py`
with the charger disconnected and use matching display brightness and background workload. Compare a Capy-on
run with Capy quit. Use repeated `--pid` options for the native app and its service process, and pass
`--overlay-log` with the log path to include median and 95th-percentile timings from up to 60 recent opens.

## Not done yet

- Click to Do, the mini bar, the Active Overlay and call detection shipped in 0.1.8 but still need a hands-on pass on
  a real Mac.
- Power modes (Windows power plans) have no Mac equivalent yet.
- Local ad-hoc builds can lose macOS permission grants when rebuilt: remove and re-add Capy Space in System Settings
  after `./build-app.sh`. Signed release builds keep them.
