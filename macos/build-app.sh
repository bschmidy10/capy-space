#!/bin/bash
# Builds "Capy Space.app" (universal: Apple Silicon + Intel) into macos/build/.
#   ./build-app.sh            release build, ad-hoc signed
#   ./build-app.sh --install  also copies it to ~/Applications and registers the capy: links
# Signing: set CODESIGN_IDENTITY="Developer ID Application: ..." to sign for distribution instead of ad-hoc.
set -euo pipefail
cd "$(dirname "$0")"

APP="build/Capy Space.app"
ASSETS="../app/assets"

swift build -c release --arch arm64 --arch x86_64
BIN="$(swift build -c release --arch arm64 --arch x86_64 --show-bin-path)/CapySpace"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/CapySpace"
cp Resources/Info.plist "$APP/Contents/Info.plist"

# Menu-bar icons: the same artwork as the Windows tray.
for name in tray-normal tray-starting; do
  cp "$ASSETS/$name.png" "$APP/Contents/Resources/$name.png"
done

# App icon from app/assets/icon-512.png.
ICONSET="$(mktemp -d)/CapySpace.iconset"
mkdir -p "$ICONSET"
for size in 16 32 128 256; do
  sips -z $size $size "$ASSETS/icon-512.png" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) "$ASSETS/icon-512.png" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done
cp "$ASSETS/icon-512.png" "$ICONSET/icon_512x512.png"
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/CapySpace.icns"
rm -rf "$(dirname "$ICONSET")"

codesign --force --options runtime --timestamp=none --entitlements Resources/CapySpace.entitlements \
  --sign "${CODESIGN_IDENTITY:--}" "$APP"
codesign --verify --strict "$APP"
echo "Built $APP"

if [[ "${1:-}" == "--install" ]]; then
  mkdir -p "$HOME/Applications"
  rm -rf "$HOME/Applications/Capy Space.app"
  cp -R "$APP" "$HOME/Applications/"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
    -f "$HOME/Applications/Capy Space.app"
  echo "Installed to ~/Applications. Try: open 'capy:what did I work on today'"
fi
