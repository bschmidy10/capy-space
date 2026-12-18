#!/bin/bash
# Makes build/Capy Space.app self-contained for the disk image (Apple Silicon): everything install-mac.sh sets up
# except the models, which the app downloads on first launch (install-mac.sh --models-only, pinned SHA-256).
#   Contents/Resources/python   a relocatable CPython 3.13 (python-build-standalone, pinned) with requirements*.txt
#   Contents/Resources/capy     Capy Space's code (app/, the installer, requirements) and bin/: llama.cpp (Metal), the
#                               pinned build from install-mac.sh.
# The app runs all of it from here, inside the signed bundle (CAPY_BIN_DIR, MYRECALL_ROOT = the data folder), never
# from a copy in Application Support: the server holds the app's Screen Recording, Accessibility and microphone
# permissions, so nothing it runs may sit where other programs can change it.
# Run after ./build-app.sh. Needs network access (CI does this on macos-15).
set -euo pipefail
cd "$(dirname "$0")"
REPO="$(cd .. && pwd)"
APP="build/Capy Space.app"
RES="$APP/Contents/Resources"
[ -d "$APP" ] || { echo "Build the app first: ./build-app.sh"; exit 1; }
[ "$(uname -m)" = arm64 ] || { echo "The bundled runtime is built on Apple Silicon"; exit 1; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

verify() {  # file sha256
  local got; got="$(shasum -a 256 "$1" | awk '{print $1}')"
  [ "$got" = "$2" ] || { echo "SHA-256 mismatch for $1: got $got, expected $2"; exit 1; }
}

# --- Python: a pinned python-build-standalone CPython 3.13 for arm64 macOS, like llama.cpp in install-mac.sh, so the
# same commit always bundles the same Python. Refresh the pin with tools/mac-download-hashes.sh. With no pin (or
# PY_BUILD_LATEST=1) the newest build is used and CI prints the pin to commit.
PY_BUILD_TAG="20261201"
PY_BUILD_ASSET="cpython-3.13.18+20261201-aarch64-apple-darwin-install_only_stripped.tar.gz"
PY_BUILD_SHA="268742d897c489ab565f7d6d00079ddf27cf5960abae4901dfb9abe51a774474"
echo "Python…"
if [ -n "$PY_BUILD_TAG" ] && [ "${PY_BUILD_LATEST:-0}" != 1 ]; then
  url="https://github.com/astral-sh/python-build-standalone/releases/download/$PY_BUILD_TAG/${PY_BUILD_ASSET//+/%2B}"
  digest="$PY_BUILD_SHA"
else
  asset="$(gh api repos/astral-sh/python-build-standalone/releases/latest --jq '
    . as $r | [.assets[] | select(.name | test("^cpython-3\\.13\\.[0-9]+\\+[0-9]+-aarch64-apple-darwin-install_only_stripped\\.tar\\.gz$"))][0]
    | [.browser_download_url, (.digest // "" | sub("^sha256:"; "")), $r.tag_name, .name] | join("|")')"
  IFS="|" read -r url digest tag name <<< "$asset"
  [ -n "$url" ] || { echo "No python-build-standalone 3.13 arm64 build found"; exit 1; }
  if [ -z "$digest" ]; then  # older releases: the project's SHA256SUMS file
    sums="$(dirname "$url")/SHA256SUMS"
    digest="$(curl -L --fail -sS "$sums" | awk -v n="$name" '$2 == n {print $1}')"
    [ -n "$digest" ] || { echo "No checksum for $url"; exit 1; }
  fi
  echo "::warning title=Pin the bundled Python::PY_BUILD_TAG=$tag PY_BUILD_ASSET=$name PY_BUILD_SHA=$digest"
fi
echo "  $url"
curl -L --fail -sS -o "$work/python.tar.gz" "$url"
verify "$work/python.tar.gz" "$digest"
rm -rf "$RES/python"
tar -xzf "$work/python.tar.gz" -C "$work"
mv "$work/python" "$RES/python"
PY="$RES/python/bin/python3"
# The bundled CPython uses the verified macOS 3.13 SQLCipher wheel selected by pip.
cat > "$work/sqlcipher.txt" <<'EOF'
sqlcipher3==0.6.2 \
  --hash=sha256:8e1ff6079603dfd955d57c26dad5eab14f6baacdc643d8753dd651913ba789cf \
  --hash=sha256:8093773cd59b2a205d2cdb21383a93f7725126497032c269983ed89a89993631
EOF
"$PY" -m pip install -q --only-binary=:all: --no-deps --require-hashes -r "$work/sqlcipher.txt"
"$PY" -m pip install -q --no-cache-dir --disable-pip-version-check -r "$REPO/requirements.txt" -r "$REPO/requirements-macos.txt"

# --- Capy Space's code
echo "Capy Space code…"
rm -rf "$RES/capy"
mkdir -p "$RES/capy"
rsync -a --exclude '__pycache__' --exclude '*.pyc' "$REPO/app" "$RES/capy/"
cp "$REPO/requirements.txt" "$REPO/requirements-macos.txt" "$REPO/install-mac.sh" "$REPO/myrecall.sh" "$RES/capy/"
[ -f "$REPO/LICENSE" ] && cp "$REPO/LICENSE" "$RES/capy/"
git -C "$REPO" rev-parse --short HEAD > "$RES/capy/VERSION" 2>/dev/null || date +%Y%m%d > "$RES/capy/VERSION"

# --- llama.cpp: the build and hash pinned in install-mac.sh
echo "llama.cpp…"
eval "$(grep -E '^LLAMA_(TAG|URL|SHA)=' "$REPO/install-mac.sh")"
curl -L --fail -sS -o "$work/llama.tar.gz" "$LLAMA_URL"
verify "$work/llama.tar.gz" "$LLAMA_SHA"
mkdir -p "$work/llama"
tar -xzf "$work/llama.tar.gz" -C "$work/llama"
server="$(find "$work/llama" -type f -name llama-server | head -1)"
[ -n "$server" ] || { echo "the llama.cpp archive had no llama-server"; exit 1; }
mkdir -p "$RES/capy/bin"
cp -R "$(dirname "$server")"/. "$RES/capy/bin"/
echo "$LLAMA_TAG" > "$RES/capy/bin/LLAMA_VERSION"

# Keep diffusion in its own directory so its ggml runtime cannot collide with llama.cpp.
if [[ -n "${CAPY_IMAGE_ENGINE_CACHE:-}" ]]; then
  cache="$CAPY_IMAGE_ENGINE_CACHE"
  if [[ ! -x "$cache/sd-cli" ]] || ! (cd "$cache" && shasum -a 256 -c SHA256SUMS); then
    bash build-image-engine.sh "$cache"
    (cd "$cache" && shasum -a 256 sd-cli LICENSE REVISION > SHA256SUMS)
  fi
  mkdir -p "$RES/capy/bin/diffusion"
  cp "$cache/sd-cli" "$cache/LICENSE" "$cache/REVISION" "$RES/capy/bin/diffusion/"
else
  bash build-image-engine.sh "$RES/capy/bin/diffusion"
fi

# --- byte-compile Python's own files now; at run time the app sends new caches to the data folder
# (PYTHONPYCACHEPREFIX), so the signed bundle never changes
"$PY" -m compileall -q -j 0 "$RES/python/lib" >/dev/null || true

# --- sign: every Mach-O inside first, then the app itself as build-app.sh does. Development builds sign ad hoc
# without the hardened runtime. Releases (notarized) need the hardened runtime and a secure timestamp on every
# executable; the Python interpreter also gets the exceptions in Resources/CapyPython.entitlements, since the server
# uses ctypes/PyObjC callbacks, the microphone and Apple events in-process. Every library is signed with the same
# identity, so library validation stays on.
echo "Signing…"
timestamp=--timestamp=none
nested_options=(--timestamp=none)
if [[ "${CAPY_NOTARIZE:-0}" == "1" ]]; then
  timestamp=--timestamp
  nested_options=(--timestamp --options runtime)
fi
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q 'Mach-O'; then
    entitlements=()
    if [[ "${CAPY_NOTARIZE:-0}" == "1" && "$f" == "$RES/python/bin/"* ]] && file -b "$f" | grep -q 'executable'; then
      entitlements=(--entitlements Resources/CapyPython.entitlements)
    fi
    codesign --force --sign "${CODESIGN_IDENTITY:--}" "${nested_options[@]}" ${entitlements[@]+"${entitlements[@]}"} "$f"
  fi
done < <(find "$RES/python" "$RES/capy/bin" -type f -print0)
# build-app.sh's entitlements carry the widget's app group; the extension itself is already signed.
app_entitlements=build/CapySpace.entitlements
[[ -f "$app_entitlements" ]] || app_entitlements=Resources/CapySpace.entitlements
codesign --force "$timestamp" --options runtime --entitlements "$app_entitlements" \
  --sign "${CODESIGN_IDENTITY:--}" "$APP"
codesign --verify --deep --strict "$APP"
du -sh "$APP"
