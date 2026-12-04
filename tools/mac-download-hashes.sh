#!/bin/bash
# What install-mac.sh pins (macos/downloads.json): the newest llama.cpp macOS arm64 builds with their SHA-256, and the
# SHA-256 Hugging Face publishes for each model (X-Linked-Etag, the LFS object id). Run this when updating the pins;
# CI runs it too and prints the result in the "Download pins" step.
set -uo pipefail
echo "== llama.cpp releases (macOS arm64)"
curl -sL -A capy-pins ${GH_TOKEN:+-H "Authorization: Bearer $GH_TOKEN"} \
  "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=6" | python3 -c '
import json, sys
for r in json.load(sys.stdin):
    for a in r.get("assets", []):
        if "bin-macos-arm64" in a["name"]:
            print(r["tag_name"], r["published_at"], a["name"], a.get("digest"), a["browser_download_url"])'
newest="$(curl -sL -A capy-pins ${GH_TOKEN:+-H "Authorization: Bearer $GH_TOKEN"} \
  "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=1" | python3 -c '
import json, sys
for r in json.load(sys.stdin):
    for a in r.get("assets", []):
        if "bin-macos-arm64" in a["name"]:
            print(a["browser_download_url"])')"
if [ -n "$newest" ]; then
  tmp="$(mktemp)"; curl -sL -o "$tmp" "$newest" && echo "downloaded sha256: $(shasum -a 256 "$tmp" | cut -d" " -f1)  $newest"; rm -f "$tmp"
fi
echo "== python-build-standalone CPython 3.13 (arm64 macOS): the pin in macos/bundle-runtime.sh"
curl -sL -A capy-pins ${GH_TOKEN:+-H "Authorization: Bearer $GH_TOKEN"} \
  "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest" | python3 -c '
import json, re, sys
r = json.load(sys.stdin)
for a in r.get("assets", []):
    if re.fullmatch(r"cpython-3\.13\.\d+\+\d+-aarch64-apple-darwin-install_only_stripped\.tar\.gz", a["name"]):
        digest = (a.get("digest") or "").replace("sha256:", "")
        print("PY_BUILD_TAG=\"%s\"\nPY_BUILD_ASSET=\"%s\"\nPY_BUILD_SHA=\"%s\"" % (r["tag_name"], a["name"], digest))'
echo "== models (sha256 from Hugging Face)"
while read -r url; do
  [ -z "$url" ] && continue
  etag="$(curl -sI "$url" | awk 'tolower($1)=="x-linked-etag:"{gsub(/[\r"]/,"",$2); print $2}')"
  size="$(curl -sI "$url" | awk 'tolower($1)=="x-linked-size:"{gsub(/\r/,"",$2); print $2}')"
  echo "${etag:-MISSING} ${size:-?} $url"
done <<'URLS'
https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF/resolve/main/embeddinggemma-300M-Q8_0.gguf
https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_0.gguf
https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF/resolve/main/mmproj-gemma-4-E4B-it-Q8_0.gguf
https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF/resolve/main/gemma-4-E2B-it-Q4_0.gguf
https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF/resolve/main/mmproj-gemma-4-E2B-it-Q8_0.gguf
https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/main/embeddinggemma-2-Q8_0.gguf
https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/main/mmproj-embeddinggemma-2-Q8_0.gguf
URLS
