#!/bin/bash
# One-time setup: makes the self-signed code-signing certificate that CI signs "Capy Space.app" with, and stores it in
# this repository's Actions secrets (MACOS_SIGNING_P12, MACOS_SIGNING_P12_PASSWORD). Run it on your Mac, from the clone.
#
# Why: an ad-hoc signed app gets a new identity with every build, so after each update macOS asks again for Screen
# Recording, Accessibility, Microphone and the Keychain. Signed with one certificate, every build keeps the same
# identity and those permissions stay. (A paid Developer ID certificate also gets notarization; this is the free step.)
#
# The private key exists only in this script's temporary folder and in the GitHub secret. Keep it secret: anyone with it
# could sign a program that macOS treats as Capy Space. Running this again makes a new certificate (one more round of
# permission prompts after the next update).
set -euo pipefail
command -v gh >/dev/null || { echo "Install the GitHub CLI first: brew install gh, then gh auth login"; exit 1; }
cd "$(dirname "$0")/.."
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cat > "$work/cert.cnf" <<'CNF'
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = Capy Space Code Signing (self-signed)
[ext]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
subjectKeyIdentifier = hash
CNF
SSL=/usr/bin/openssl   # macOS's LibreSSL: its .p12 files import with `security import`
[ -x "$SSL" ] || SSL=openssl
"$SSL" req -x509 -newkey rsa:3072 -nodes -days 3650 -config "$work/cert.cnf" \
  -keyout "$work/key.pem" -out "$work/cert.pem" 2>/dev/null
password="$("$SSL" rand -hex 24)"
"$SSL" pkcs12 -export -inkey "$work/key.pem" -in "$work/cert.pem" -name "Capy Space Code Signing" \
  -passout "pass:$password" -out "$work/signing.p12"
base64 < "$work/signing.p12" | tr -d '\n' | gh secret set MACOS_SIGNING_P12
printf '%s' "$password" | gh secret set MACOS_SIGNING_P12_PASSWORD
echo "Saved. The next CI build signs Capy Space.app with this certificate:"
"$SSL" x509 -in "$work/cert.pem" -noout -subject -fingerprint -sha256
