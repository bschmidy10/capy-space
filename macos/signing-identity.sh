# Sourced by build-app.sh and bundle-runtime.sh: decides which certificate signs the app.
#   CODESIGN_IDENTITY  what codesign gets. Kept when already set (a certificate name, its SHA-1, or "-" for ad hoc).
#                      Otherwise the first valid Developer ID Application certificate in the keychain, or "-".
#   CODESIGN_TEAM      that certificate's 10-character team ID, empty for ad hoc.
# macOS ties Screen Recording, Accessibility and the other permissions to the signature. An ad hoc build counts as a
# different app each time, so it asks again even though its switch in System Settings looks on.

# Lines of `security find-identity` look like:  1) <SHA-1> "Developer ID Application: Name (TEAMID1234)"
if [[ -z "${CODESIGN_IDENTITY:-}" ]]; then
  CODESIGN_IDENTITY="$(security find-identity -v -p codesigning 2>/dev/null \
    | awk '!found && /"Developer ID Application: / {print $2; found = 1}' || true)"
  CODESIGN_IDENTITY="${CODESIGN_IDENTITY:--}"
fi

CODESIGN_TEAM=""
if [[ "$CODESIGN_IDENTITY" != - ]]; then
  signing_name="$CODESIGN_IDENTITY"
  if [[ "$signing_name" =~ ^[0-9A-Fa-f]{40}$ ]]; then
    # Release builds name the certificate by SHA-1, so look its name up.
    signing_name="$(security find-identity -p codesigning 2>/dev/null \
      | awk -v id="$signing_name" -F'"' '!found && index(toupper($1), toupper(id)) {print $2; found = 1}' || true)"
  fi
  if [[ "$signing_name" =~ \(([A-Z0-9]{10})\)$ ]]; then CODESIGN_TEAM="${BASH_REMATCH[1]}"; fi
  echo "Signing with ${signing_name:-$CODESIGN_IDENTITY}"
else
  echo "Signing ad hoc: macOS will ask for Screen Recording and other permissions again after each build."
fi
