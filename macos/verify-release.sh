#!/bin/bash
# Verify a distribution disk image against the Capy Space Developer ID team.
set -euo pipefail

if [[ $# != 2 || ! -f "$1" || ! "$2" =~ ^[A-Z0-9]{10}$ ]]; then
  echo "Usage: bash macos/verify-release.sh /path/to/Capy-Space-macOS.dmg DEVELOPER_TEAM_ID" >&2
  exit 2
fi

image="$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")"
team="$2"
developer_id="anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"$team\""
/usr/bin/codesign --verify --strict -R="$developer_id" "$image"
/usr/bin/xcrun stapler validate "$image"
/usr/bin/hdiutil verify "$image" >/dev/null

mount_path="$(mktemp -d "${TMPDIR:-/tmp}/capy-verified-dmg.XXXXXX")"
mounted=0
cleanup() {
  if [[ "$mounted" == 1 ]]; then /usr/bin/hdiutil detach "$mount_path" >/dev/null; fi
  rmdir "$mount_path"
}
trap cleanup EXIT
/usr/bin/hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$mount_path" "$image" >/dev/null
mounted=1

app="$mount_path/Capy Space.app"
app_id="io.github.bschmidy10.capyspace"
[[ "$(/usr/bin/plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist")" == "$app_id" ]]
/usr/bin/codesign --verify --deep --strict -R="$developer_id and identifier \"$app_id\"" "$app"
# The app carries its own ticket, so the copy in Applications opens offline without "Open Anyway".
/usr/bin/xcrun stapler validate "$app"
/usr/sbin/spctl --assess --type execute --verbose=2 "$app"
# Updates keep macOS permissions only while the designated requirement stays the same: bundle ID and team.
requirement="$(/usr/bin/codesign --display --requirements - "$app" 2>&1)"
grep -Eq "^designated => identifier \"$app_id\" " <<< "$requirement"
grep -Eq "^designated => .*certificate leaf\[subject\.OU\] = \"?$team\"?" <<< "$requirement"
echo "Verified Capy Space distribution disk image."
