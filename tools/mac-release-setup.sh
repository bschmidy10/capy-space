#!/bin/bash
# One-time setup for notarized Capy Space releases with built-in updates. Run it on your Mac, from the clone:
#
#   bash tools/mac-release-setup.sh --p12 ~/Downloads/DeveloperID.p12 --p8 ~/Downloads/AuthKey_ABCDE12345.p8
#
# Before running it, download two files from your Apple Developer account (see macos/README.md):
#   --p12  your "Developer ID Application" certificate with its private key, exported from Keychain Access
#   --p8   an App Store Connect API team key (Developer role)
#
# It asks for the .p12 export password and the API key's Issuer ID. Then it checks both files with Apple
# (a no-op notarytool query), makes the Sparkle update key (kept in your login Keychain as the backup), and stores
# everything in the repository's protected "macos-release" environment, which only v* tags can use. No secret is
# printed or left on disk. Running it again is safe: it reuses the same update key and overwrites the other values.
set -euo pipefail

app_id="io.github.bschmidy10.capyspace"
sparkle_version="2.10.1"
env_name="macos-release"
p12="" p8="" issuer="${MACOS_NOTARY_ISSUER_ID:-}"

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --p12) p12="${2:-}"; shift 2 ;;
    --p8) p8="${2:-}"; shift 2 ;;
    --issuer) issuer="${2:-}"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done
fail() { echo "✗ $*" >&2; exit 1; }
step() { echo; echo "▸ $*"; }

[[ "$(uname -s)" == Darwin ]] || fail "Run this on your Mac."
[[ -f "$p12" ]] || fail "Pass the exported certificate: --p12 /path/to/DeveloperID.p12"
[[ -f "$p8" ]] || fail "Pass the App Store Connect key: --p8 /path/to/AuthKey_XXXXXXXXXX.p8"
command -v gh >/dev/null || fail "Install the GitHub CLI first: brew install gh, then gh auth login"
gh auth status >/dev/null 2>&1 || fail "Sign in to GitHub first: gh auth login"
xcrun --find notarytool >/dev/null 2>&1 || fail "Install Xcode or the Command Line Tools first: xcode-select --install"
cd "$(dirname "$0")/.."
repo="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
umask 077

step "Checking the Developer ID certificate"
read -r -s -p "  Password you set when exporting the .p12: " p12_password; echo
SSL=/usr/bin/openssl
"$SSL" pkcs12 -in "$p12" -passin "pass:$p12_password" -nokeys -clcerts -out "$work/cert.pem" 2>/dev/null ||
  "$SSL" pkcs12 -legacy -in "$p12" -passin "pass:$p12_password" -nokeys -clcerts -out "$work/cert.pem" 2>/dev/null ||
  fail "That password doesn't open $p12."
subject="$("$SSL" x509 -in "$work/cert.pem" -noout -subject)"
[[ "$subject" == *"Developer ID Application"* ]] ||
  fail "This certificate isn't a Developer ID Application certificate: $subject"
team_id="$(sed -nE 's/.*OU ?= ?([A-Z0-9]{10}).*/\1/p' <<< "$subject")"
[[ "$team_id" =~ ^[A-Z0-9]{10}$ ]] || fail "Couldn't read the Team ID from: $subject"
"$SSL" x509 -in "$work/cert.pem" -noout -checkend 2592000 >/dev/null ||
  echo "  ! This certificate expires within 30 days."
echo "  ✓ $(sed -E 's/.*CN ?= ?([^,/]*).*/\1/' <<< "$subject") (team $team_id)"

step "Checking the App Store Connect API key with Apple"
key_id="$(basename "$p8" | sed -nE 's/^AuthKey_([A-Z0-9]{10})\.p8$/\1/p')"
if [[ -z "$key_id" ]]; then
  read -r -p "  Key ID (10 characters, shown beside the key): " key_id
fi
[[ "$key_id" =~ ^[A-Z0-9]{10}$ ]] || fail "The Key ID should be 10 letters and digits."
if [[ -z "$issuer" ]]; then
  read -r -p "  Issuer ID (shown above the keys list): " issuer
fi
issuer="$(tr 'A-F' 'a-f' <<< "$issuer")"
[[ "$issuer" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
  fail "The Issuer ID looks like 69a6de70-0000-47e3-e053-5b8c7c11a4d1."
xcrun notarytool history --key "$p8" --key-id "$key_id" --issuer "$issuer" >/dev/null 2>"$work/notary.err" ||
  { cat "$work/notary.err" >&2; fail "Apple didn't accept this API key, Key ID and Issuer ID together."; }
echo "  ✓ Apple accepted the notary key $key_id"

step "Making the Sparkle update key"
package="Sparkle-$sparkle_version.tar.xz"
digest="$(gh api "repos/sparkle-project/Sparkle/releases/tags/$sparkle_version" \
  --jq ".assets[] | select(.name == \"$package\") | .digest")"
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "Couldn't read the published checksum for $package."
curl --fail --silent --show-error --location --proto '=https' \
  "https://github.com/sparkle-project/Sparkle/releases/download/$sparkle_version/$package" -o "$work/$package"
printf '%s  %s\n' "${digest#sha256:}" "$work/$package" | shasum -a 256 -c >/dev/null || fail "Sparkle download didn't match."
mkdir "$work/sparkle"
tar -xf "$work/$package" -C "$work/sparkle"
generate_keys="$work/sparkle/bin/generate_keys"
# Creates the key in the login Keychain the first time; afterwards it just prints the same public key.
"$generate_keys" --account "$app_id" >/dev/null
public_key="$("$generate_keys" --account "$app_id" -p)"
[[ "$public_key" =~ ^[A-Za-z0-9+/]{43}=$ ]] || fail "Sparkle didn't return a public key."
"$generate_keys" --account "$app_id" -x "$work/sparkle-private" >/dev/null
echo "  ✓ Public key $public_key (private key kept in your login Keychain, account $app_id)"

step "Protecting the $env_name environment (only v* tags may use it)"
gh api -X PUT "repos/$repo/environments/$env_name" --input - >/dev/null <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
if ! gh api "repos/$repo/environments/$env_name/deployment-branch-policies" \
     --jq '.branch_policies[] | select(.type == "tag" and .name == "v*") | .id' | grep -q .; then
  gh api -X POST "repos/$repo/environments/$env_name/deployment-branch-policies" \
    -f name='v*' -f type=tag >/dev/null
fi
echo "  ✓ $env_name accepts deployments from v* tags only"

step "Saving secrets and variables to $env_name"
secret() { gh secret set "$1" --repo "$repo" --env "$env_name" >/dev/null; echo "  ✓ secret   $1"; }
variable() { gh variable set "$1" --repo "$repo" --env "$env_name" --body "$2" >/dev/null; echo "  ✓ variable $1"; }
base64 < "$p12" | tr -d '\n' | secret MACOS_SIGNING_P12
printf '%s' "$p12_password" | secret MACOS_SIGNING_P12_PASSWORD
base64 < "$p8" | tr -d '\n' | secret MACOS_NOTARY_P8
printf '%s' "$key_id" | secret MACOS_NOTARY_KEY_ID
printf '%s' "$issuer" | secret MACOS_NOTARY_ISSUER_ID
secret MACOS_SPARKLE_PRIVATE_KEY < "$work/sparkle-private"
variable MACOS_TEAM_ID "$team_id"
variable MACOS_SPARKLE_PUBLIC_KEY "$public_key"
unset p12_password

echo
echo "Done. Push a vMAJOR.MINOR.PATCH tag to build a notarized release candidate."
echo "You can now delete $(basename "$p12") and $(basename "$p8") from Downloads; Apple won't offer the .p8 again,"
echo "so keep a copy in your password manager if you want one."
