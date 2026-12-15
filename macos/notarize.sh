#!/bin/bash
# Notarizes and staples a signed "Capy Space.app" or disk image with an App Store Connect API key.
#   NOTARY_KEY (base64 of the .p8), NOTARY_KEY_ID and NOTARY_ISSUER come from the environment.
#   bash macos/notarize.sh "build/Capy Space.app"
#   bash macos/notarize.sh build/Capy-Space-macOS.dmg
# The app is stapled before it goes into the disk image, so a copy dragged to Applications opens without a network
# check and without "Open Anyway". On a rejection, Apple's log names each file that failed and why.
set -euo pipefail

target="${1:?Usage: bash macos/notarize.sh PATH}"
: "${NOTARY_KEY:?NOTARY_KEY is required}"
: "${NOTARY_KEY_ID:?NOTARY_KEY_ID is required}"
: "${NOTARY_ISSUER:?NOTARY_ISSUER is required}"
[[ -e "$target" ]] || { echo "No such file: $target" >&2; exit 2; }

umask 077
work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/capy-notary.XXXXXX")"
trap 'rm -rf "$work"' EXIT
printf '%s' "$NOTARY_KEY" | base64 --decode > "$work/key.p8"
auth=(--key "$work/key.p8" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER")

upload="$target"
if [[ -d "$target" ]]; then
  upload="$work/$(basename "$target" .app).zip"
  /usr/bin/ditto -c -k --sequesterRsrc --keepParent "$target" "$upload"
fi

/usr/bin/xcrun notarytool submit "$upload" "${auth[@]}" --wait --timeout 30m --output-format json \
  > "$work/result.json" || true
status="$(/usr/bin/plutil -extract status raw -o - "$work/result.json" 2>/dev/null || echo unknown)"
id="$(/usr/bin/plutil -extract id raw -o - "$work/result.json" 2>/dev/null || true)"
echo "Notarization of $(basename "$target"): $status${id:+ (submission $id)}"
if [[ "$status" != Accepted ]]; then
  cat "$work/result.json" >&2 || true
  if [[ -n "$id" ]]; then
    /usr/bin/xcrun notarytool log "$id" "${auth[@]}" >&2 || true
  fi
  echo "::error::Apple did not accept $(basename "$target") for notarization."
  exit 1
fi

/usr/bin/xcrun stapler staple "$target"
/usr/bin/xcrun stapler validate "$target"
