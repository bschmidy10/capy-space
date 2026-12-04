#!/bin/bash
# Builds "Capy Space.app" (universal: Apple Silicon + Intel) into macos/build/.
#   ./build-app.sh            release build, ad-hoc signed
#   ./build-app.sh --install  also copies it to ~/Applications and registers the capy: links
#   ./build-app.sh --rollback restores the previously installed local build
# Signing: set CODESIGN_IDENTITY="Developer ID Application: ..." to sign for distribution instead of ad-hoc.
set -euo pipefail
cd "$(dirname "$0")"

APP="build/Capy Space.app"
ASSETS="../app/assets"
destination="$HOME/Applications/Capy Space.app"
previous="$HOME/Applications/.capy-space-previous"

install_verified() (
  mkdir -p "$HOME/Applications"
  stage="$(mktemp -d "$HOME/Applications/.capy-install.XXXXXX")"
  failed() {
    if [[ -d "$stage/old.app" && ! -e "$destination" ]]; then
      mv "$stage/old.app" "$destination"
    fi
    echo "Capy Space installation needs attention. Recovery files: $stage" >&2
    exit 1
  }
  trap failed ERR
  ditto "$1" "$stage/new.app"
  codesign --verify --deep --strict "$stage/new.app"
  bundle_id="$(plutil -extract CFBundleIdentifier raw "$stage/new.app/Contents/Info.plist")"
  [[ "$bundle_id" == "io.github.bschmidy10.capyspace" ]] || failed
  if [[ -e "$destination" ]]; then
    mv "$destination" "$stage/old.app"
  fi
  mv "$stage/new.app" "$destination"
  if ! /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
      -f "$destination"; then
    mv "$destination" "$stage/new.app"
    failed
  fi
  if [[ -d "$stage/old.app" ]]; then
    if [[ -e "$previous" ]]; then mv "$previous" "$stage/older.app"; fi
    mv "$stage/old.app" "$previous"
  fi
  rm -rf "$stage"
  echo "Installed the verified bundle to ~/Applications."
)

if [[ "${1:-}" == "--rollback" ]]; then
  [[ -d "$previous" ]] || { echo "No previous local Capy Space build is available." >&2; exit 1; }
  install_verified "$previous"
  exit 0
fi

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

timestamp=--timestamp=none
if [[ "${CAPY_NOTARIZE:-0}" == "1" ]]; then timestamp=--timestamp; fi
codesign --force --options runtime "$timestamp" --entitlements Resources/CapySpace.entitlements \
  --sign "${CODESIGN_IDENTITY:--}" "$APP"
codesign --verify --strict "$APP"
echo "Built $APP"

if [[ "${1:-}" == "--install" ]]; then
  install_verified "$APP"
fi
