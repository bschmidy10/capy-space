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

# SwiftPM links the intents but does not add the discovery metadata to an app bundle.
if intent_processor="$(xcrun --find appintentsmetadataprocessor 2>/dev/null)"; then
  (
    intent_build="$(mktemp -d)"
    trap 'rm -rf "$intent_build"' EXIT
    sdk="$(xcrun --sdk macosx --show-sdk-path)"
    target="arm64-apple-macosx14.0"
    printf '%s\n' '["AppIntent","AppEnum"]' > "$intent_build/protocols.json"
    printf '%s\n' "$PWD"/Sources/CapySpace/*.swift > "$intent_build/sources.txt"
    printf '%s\n' "$intent_build/CapySpace.swiftconstvalues" > "$intent_build/constants.txt"
    swiftc -emit-module -parse-as-library -target "$target" -sdk "$sdk" -module-name CapyCore \
      -emit-module-path "$intent_build/CapyCore.swiftmodule" Sources/CapyCore/*.swift
    swiftc -emit-module -whole-module-optimization -parse-as-library -target "$target" -sdk "$sdk" \
      -module-name CapySpace -I "$intent_build" -emit-module-path "$intent_build/CapySpace.swiftmodule" \
      -emit-const-values-path "$intent_build/CapySpace.swiftconstvalues" \
      -Xfrontend -const-gather-protocols-file -Xfrontend "$intent_build/protocols.json" Sources/CapySpace/*.swift
    "$intent_processor" --toolchain-dir "${intent_processor%/usr/bin/appintentsmetadataprocessor}" \
      --module-name CapySpace --sdk-root "$sdk" --platform-family macOS --deployment-target 14.0 \
      --xcode-version "$(xcodebuild -version | awk '/Build version/ {print $3}')" \
      --bundle-identifier io.github.bschmidy10.capyspace --output "$APP/Contents/Resources" \
      --target-triple "$target" --target-triple x86_64-apple-macosx14.0 --binary-file "$APP/Contents/MacOS/CapySpace" \
      --source-file-list "$intent_build/sources.txt" --swift-const-vals-list "$intent_build/constants.txt" \
      --compile-time-extraction --no-app-shortcuts-localization
    test -n "$(find "$APP/Contents/Resources/Metadata.appintents" -type f -print -quit)"
  )
elif [[ "${CAPY_NOTARIZE:-0}" == "1" ]]; then
  echo "Building a release with Spotlight and Shortcuts actions requires full Xcode." >&2
  exit 1
else
  echo "Built-in Spotlight and Shortcuts discovery requires a build made with full Xcode." >&2
fi

if [[ "${CAPY_NOTARIZE:-0}" == "1" ]]; then
  : "${CODESIGN_IDENTITY:?Release signing identity required}"
  : "${CAPY_SPARKLE_PUBLIC_KEY:?Sparkle public key required}"
  : "${CAPY_RELEASE_REPOSITORY:?Release repository required}"
  : "${CAPY_RELEASE_VERSION:?Release version required}"
  : "${CAPY_RELEASE_BUILD:?Release build number required}"
  [[ "$CAPY_RELEASE_REPOSITORY" =~ ^[[:alnum:]_.-]+/[[:alnum:]_.-]+$ ]]
  [[ "$CAPY_RELEASE_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
  [[ "$CAPY_RELEASE_BUILD" =~ ^[1-9][0-9]*$ ]]
  [[ "$CAPY_SPARKLE_PUBLIC_KEY" =~ ^[A-Za-z0-9+/]{43}=$ ]]
  plist="$APP/Contents/Info.plist"
  plutil -replace CFBundleVersion -string "$CAPY_RELEASE_BUILD" "$plist"
  plutil -replace CFBundleShortVersionString -string "$CAPY_RELEASE_VERSION" "$plist"
  plutil -insert SUFeedURL -string "https://github.com/$CAPY_RELEASE_REPOSITORY/releases/latest/download/appcast.xml" "$plist"
  # Get Beta Updates (Advanced › Setup) switches to this feed: the newest beta and the newest regular release.
  plutil -insert CapyBetaFeedURL -string "https://github.com/$CAPY_RELEASE_REPOSITORY/releases/download/beta-channel/beta-appcast.xml" "$plist"
  plutil -insert SUPublicEDKey -string "$CAPY_SPARKLE_PUBLIC_KEY" "$plist"
  plutil -insert SURequireSignedFeed -bool YES "$plist"
  plutil -insert SUVerifyUpdateBeforeExtraction -bool YES "$plist"
  plutil -insert SUEnableAutomaticChecks -bool YES "$plist"
  plutil -insert SUAllowsAutomaticUpdates -bool NO "$plist"

  sparkle="$(find .build/artifacts -type d -path '*/macos-*/Sparkle.framework' -print)"
  [[ -d "$sparkle" ]] || { echo "Expected one resolved Sparkle.framework" >&2; exit 1; }
  mkdir -p "$APP/Contents/Frameworks"
  framework="$APP/Contents/Frameworks/Sparkle.framework"
  ditto "$sparkle" "$framework"
  lipo "$framework/Sparkle" -verify_arch arm64 x86_64
  versioned="$framework/Versions/$(readlink "$framework/Versions/Current")"
  for code in "$versioned/Autoupdate" "$versioned/Updater.app" "$versioned"/XPCServices/*.xpc "$versioned"; do
    codesign --force --timestamp --options runtime --preserve-metadata=identifier,entitlements \
      --sign "$CODESIGN_IDENTITY" "$code"
  done
fi

# Menu-bar icon: a one-color template of Capy (tools/menubar_template.py), at 1x and 2x.
for name in menubar-template menubar-template@2x; do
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
entitlements="$(mktemp -d)"
cp Resources/CapySpace.entitlements "$entitlements/app.entitlements"

# Desktop widget: the CapyWidget extension, sharing one app group container with the app (WidgetFeed.swift).
# A Developer ID build uses the team-prefixed group macOS grants without a prompt; set CAPY_APP_GROUP to override.
team="$(sed -nE 's/.*\(([A-Z0-9]{10})\)$/\1/p' <<<"${CODESIGN_IDENTITY:-}")"
app_group="${CAPY_APP_GROUP:-${team:+$team.}io.github.bschmidy10.capyspace}"
[[ -n "$team" || -n "${CAPY_APP_GROUP:-}" ]] || app_group="group.io.github.bschmidy10.capyspace"
WIDGET="$APP/Contents/PlugIns/CapyWidget.appex"
mkdir -p "$WIDGET/Contents/MacOS"
cp "$(dirname "$BIN")/CapyWidget" "$WIDGET/Contents/MacOS/CapyWidget"
cp Resources/CapyWidget-Info.plist "$WIDGET/Contents/Info.plist"
for key in CFBundleShortVersionString CFBundleVersion; do
  plutil -replace "$key" -string "$(plutil -extract "$key" raw "$APP/Contents/Info.plist")" "$WIDGET/Contents/Info.plist"
done
cp Resources/CapyWidget.entitlements "$entitlements/widget.entitlements"
for plist in "$APP/Contents/Info.plist" "$WIDGET/Contents/Info.plist"; do
  plutil -replace CapyAppGroup -string "$app_group" "$plist"
done
for file in "$entitlements/app.entitlements" "$entitlements/widget.entitlements"; do
  plutil -replace 'com\.apple\.security\.application-groups' -json "[\"$app_group\"]" "$file"
done
codesign --force --options runtime "$timestamp" --entitlements "$entitlements/widget.entitlements" \
  --sign "${CODESIGN_IDENTITY:--}" "$WIDGET"

# bundle-runtime.sh signs the app again after adding the runtime: it reuses these entitlements (with the group).
cp "$entitlements/app.entitlements" build/CapySpace.entitlements
codesign --force --options runtime "$timestamp" --entitlements build/CapySpace.entitlements \
  --sign "${CODESIGN_IDENTITY:--}" "$APP"
rm -rf "$entitlements"
codesign --verify --strict "$APP"
echo "Built $APP"

if [[ "${1:-}" == "--install" ]]; then
  install_verified "$APP"
fi
