#!/bin/bash
# Install, repair or check Capy Space on a Mac (Apple Silicon). The macOS counterpart of install.ps1.
#
# What runs on macOS: the Python server and web UI, chat (llama.cpp on the GPU through Metal), search by meaning,
# Capy's memory, web answers, briefings, file search, screen history (ScreenCaptureKit + Vision), clipboard history,
# Touch ID unlock, and the menu-bar app (macos/) with the ⌥Space overlay, which starts the server for you.
# Not yet on macOS: "Do it for me", meeting audio capture, wake word, live captions (see PORTING.md).
#
# Clone the repository to ~/Library/Application Support/MyRecall, then run:   ./install-mac.sh
#   --check   only report what's installed and what's missing; change nothing
#   --clean   rebuild the Python environment from scratch
#   --yes     answer yes to the download questions
# Nothing is downloaded without asking first, and your data and settings are never touched.
set -euo pipefail

ROOT="$HOME/Library/Application Support/MyRecall"
HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="$ROOT/venv"
PY="$VENV/bin/python"
BIN="$ROOT/bin"
MODELS="$ROOT/models"
CHAT_DIR="$HOME/.cache/geniex/models/local/capy-chat-vl"   # same layout as Windows: llmbackend finds it there
CHECK=0; CLEAN=0; YES=0
for a in "$@"; do
  case "$a" in
    --check) CHECK=1 ;; --clean) CLEAN=1 ;; --yes|-y) YES=1 ;;
    *) echo "unknown option: $a"; exit 2 ;;
  esac
done

if [ "$(uname -s)" != "Darwin" ]; then echo "This installer is for macOS. On Windows use install.ps1."; exit 1; fi
if [ "$HERE" != "$ROOT" ]; then
  echo "Capy Space lives in: $ROOT"
  echo "This copy is in:     $HERE"
  echo "Clone (or move) the repository there first:  git clone <repo> \"$ROOT\""
  exit 1
fi
ARCH="$(uname -m)"
[ "$ARCH" = "arm64" ] || echo "Note: this is an Intel Mac. Capy runs, but llama.cpp uses the CPU (no Metal offload)."

ask() { [ "$YES" = 1 ] && return 0; read -r -p "$1 [y/N] " r; [[ "$r" =~ ^([yY]|[yY][eE][sS])$ ]]; }
size_mb() { curl -sIL "$1" | awk 'tolower($1)=="content-length:"{n=$2} END{printf "%d", n/1048576}' | tr -d '\r'; }
get_file() {  # url dest label
  local mb; mb="$(size_mb "$1")"
  if ! ask "Download $3 (${mb:-?} MB) from $1 ?"; then echo "  skipped $3"; return 1; fi
  curl -L --fail -sS -A capy-installer -o "$2.part" "$1" && mv "$2.part" "$2"
}
status() { printf "%-26s %s\n" "$1" "$2"; }

# 3.11 to 3.14: the Foundry Local SDK in requirements.txt has no build for 3.15 yet.
SYS_PY=""; PY_OK=0
for cand in python3.13 python3.12 python3.14 python3.11 python3; do
  c="$(command -v "$cand" || true)"
  if [ -n "$c" ] && "$c" -c 'import sys; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 14)))' 2>/dev/null; then SYS_PY="$c"; PY_OK=1; break; fi
done
EMBED="$MODELS/embeddinggemma-300M-Q8_0.gguf"
CHAT="$CHAT_DIR/capy-chat-Q4_0.gguf"
PHOTO="$MODELS/embeddinggemma-2-Q8_0.gguf"; PHOTO_PROJ="$MODELS/mmproj-embeddinggemma-2-Q8_0.gguf"

echo "Capy Space installer · macOS $(sw_vers -productVersion) · $ARCH"
status python "$([ $PY_OK = 1 ] && echo "$("$SYS_PY" -V) ($SYS_PY)" || echo 'missing: brew install python@3.13 (3.11 to 3.14)')"
status environment "$([ -x "$PY" ] && echo "ok ($VENV)" || echo 'missing (created by the installer)')"
status "llama.cpp (Metal)" "$([ -x "$BIN/llama-server" ] && echo ok || echo missing)"
status "search model" "$([ -f "$EMBED" ] && echo ok || echo missing)"
status "chat model" "$([ -f "$CHAT" ] && echo "ok ($(basename "$CHAT"))" || echo 'missing (Gemma 4 E4B, ~4.9 GB)')"
status "photo search (optional)" "$([ -f "$PHOTO" ] && [ -f "$PHOTO_PROJ" ] && echo ok || echo 'not installed (825 MB, optional)')"
[ "$CHECK" = 1 ] && exit 0

[ $PY_OK = 1 ] || { echo "Python 3.11 to 3.14 is required: brew install python@3.13"; exit 1; }
"$ROOT/myrecall.sh" stop >/dev/null 2>&1 || true
if [ "$CLEAN" = 1 ] && [ -d "$VENV" ]; then echo "Removing old environment…"; rm -rf "$VENV"; fi
[ -x "$PY" ] || { echo "Creating environment…"; "$SYS_PY" -m venv "$VENV"; }
echo "Installing packages (this can take a few minutes)…"
"$PY" -m pip install -q --upgrade pip
"$PY" -m pip install -q -r "$ROOT/requirements.txt"   # Windows-only packages are skipped by their markers
"$PY" -m pip install -q -r "$ROOT/requirements-macos.txt"   # PyObjC: ScreenCaptureKit, Vision, Keychain, Touch ID

# --- llama.cpp: the macOS arm64 release build has Metal built in --------------------------------------------------
if [ ! -x "$BIN/llama-server" ]; then
  want="bin-macos-$([ "$ARCH" = arm64 ] && echo arm64 || echo x64)"
  url="$(curl -sL -A capy-installer 'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15' |
         "$SYS_PY" -c "import json,sys
for r in json.load(sys.stdin):
    for a in r.get('assets', []):
        if '$want' in a['name'] and a['name'].endswith(('.zip', '.tar.gz')):
            print(a['browser_download_url']); sys.exit()")"
  if [ -z "$url" ]; then
    echo "  couldn't find a llama.cpp macOS build ($want); install it by hand into $BIN"
  else
    tmp="$(mktemp -d)"; arc="$tmp/$(basename "$url")"
    if get_file "$url" "$arc" "llama.cpp ($want, Metal)"; then
      mkdir -p "$tmp/x" "$BIN"
      case "$arc" in *.zip) unzip -q "$arc" -d "$tmp/x" ;; *) tar -xzf "$arc" -C "$tmp/x" ;; esac
      server="$(find "$tmp/x" -type f -name llama-server | head -1)"
      if [ -n "$server" ]; then
        cp -R "$(dirname "$server")"/. "$BIN"/   # the server and the dylibs next to it
        xattr -dr com.apple.quarantine "$BIN" 2>/dev/null || true
        echo "  llama.cpp installed in $BIN"
      else
        echo "  the llama.cpp archive had no llama-server"
      fi
    fi
    rm -rf "$tmp"
  fi
fi

# --- models (same sources as install.ps1) --------------------------------------------------------------------------
mkdir -p "$MODELS" "$CHAT_DIR"
if [ ! -f "$EMBED" ]; then
  echo "The search model EmbeddingGemma 300M is provided under Google's Gemma Terms of Use: https://ai.google.dev/gemma/terms"
  if ask "Do you accept the Gemma Terms of Use for this model?"; then
    get_file "https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF/resolve/main/embeddinggemma-300M-Q8_0.gguf" "$EMBED" "search model EmbeddingGemma 300M" || true
  else
    echo "  skipped: search by meaning stays off until the model is installed"
  fi
fi
if [ ! -f "$CHAT" ]; then
  hf="https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF/resolve/main"
  if get_file "$hf/gemma-4-E4B-it-Q4_0.gguf" "$CHAT" "chat model Gemma 4 E4B (Apache-2.0)"; then
    get_file "$hf/mmproj-gemma-4-E4B-it-Q8_0.gguf" "$CHAT_DIR/capy-chat-mmproj-Q8_0.gguf" "Gemma 4 E4B vision projector" || true
  fi
fi
if [ ! -f "$PHOTO" ] || [ ! -f "$PHOTO_PROJ" ]; then
  hf="https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/main"
  if get_file "$hf/embeddinggemma-2-Q8_0.gguf" "$PHOTO" "optional photo search model EmbeddingGemma 2 (Apache-2.0)"; then
    get_file "$hf/mmproj-embeddinggemma-2-Q8_0.gguf" "$PHOTO_PROJ" "EmbeddingGemma 2 image projector" || true
  fi
fi

echo "Checking the app compiles…"
"$PY" -m py_compile "$ROOT"/app/*.py

# --- the menu-bar app: needs Swift (Xcode or the Command Line Tools: xcode-select --install) -----------------------
if command -v swift >/dev/null 2>&1; then
  echo "Building the Capy Space menu-bar app…"
  if (cd "$ROOT/macos" && ./build-app.sh --install >/dev/null); then
    echo "  installed ~/Applications/Capy Space.app"
    open -a "$HOME/Applications/Capy Space.app"   # it starts the server; the first time macOS asks for permissions
    echo "Done. Capy Space is in your menu bar: press ⌥Space to open it."
    exit 0
  fi
  echo "  the app didn't build; starting the server on its own instead"
else
  echo "Swift isn't installed, so the menu-bar app was skipped (xcode-select --install, then run this again)."
fi
"$ROOT/myrecall.sh" start
echo "Done. Open Capy Space with:  ./myrecall.sh open"
