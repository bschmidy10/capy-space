#!/bin/bash
# Packages build/Capy Space.app (from ./build-app.sh) into build/Capy-Space-macOS.dmg: the app, a link to
# Applications, and a read-me, since the app runs the Capy Space service that install-mac.sh sets up.
set -euo pipefail
cd "$(dirname "$0")"
APP="build/Capy Space.app"
OUT="build/Capy-Space-macOS.dmg"
[ -d "$APP" ] || { echo "Build the app first: ./build-app.sh"; exit 1; }
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
cp -R "$APP" "$stage/"
ln -s /Applications "$stage/Applications"
if [ -d "$APP/Contents/Resources/python" ]; then
build="$(cat "$APP/Contents/Resources/capy/VERSION" 2>/dev/null || echo unknown)"
cat > "$stage/Read Me First.txt" <<'TXT'
Capy Space for Mac (developer preview: Apple silicon, macOS 14 Sonoma or later)

1. Drag Capy Space into Applications, then open it from there.
2. This build isn't notarized yet. If macOS says it can't check it for malware: open System Settings ›
   Privacy & Security, scroll down, and click "Open Anyway" next to Capy Space.
3. Capy Space asks to download its AI models (about 5.5 GB, or 3.7 GB on 8 GB Macs). Each file is checked
   against a pinned SHA-256, and a download that stops resumes where it left off. Click the menu-bar paw to see
   the progress; it's ready when the menu says "Ready".
4. Allow Screen Recording when asked (and Accessibility, Microphone and Speech Recognition when you use
   those features). Press Option+Space to open Capy Space. Everything runs on your Mac.

Everything the installer sets up is inside the app and runs from there: Python, Capy Space's code and
llama.cpp (Metal). Your settings, history and models live in ~/Library/Application Support/MyRecall.
TXT
echo "Build: $build" >> "$stage/Read Me First.txt"
else
cat > "$stage/Read Me First.txt" <<'TXT'
Capy Space for Mac (developer preview)

1. Drag Capy Space into Applications.
2. Capy Space runs a local service that the installer sets up (Python packages, llama.cpp, the models).
   In Terminal:
     git clone https://github.com/bschmidy10/capy-space.git "$HOME/Library/Application Support/MyRecall"
     cd "$HOME/Library/Application Support/MyRecall" && ./install-mac.sh
3. Open Capy Space. This build isn't notarized yet: the first time, right-click the app, choose Open, then Open.
4. Allow Screen Recording (and Accessibility, Microphone, Speech Recognition when asked).
   Press Option+Space to open Capy Space. Everything runs on your Mac.
TXT
fi
rm -f "$OUT"
hdiutil create -volname "Capy Space" -srcfolder "$stage" -fs HFS+ -format UDZO -ov "$OUT" >/dev/null
hdiutil verify "$OUT" >/dev/null
shasum -a 256 "$OUT"
