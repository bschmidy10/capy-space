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
rm -f "$OUT"
hdiutil create -volname "Capy Space" -srcfolder "$stage" -fs HFS+ -format UDZO -ov "$OUT" >/dev/null
hdiutil verify "$OUT" >/dev/null
shasum -a 256 "$OUT"
