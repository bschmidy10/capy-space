#!/bin/bash
# Build the local image renderer with the same minimum macOS as Capy Space.
set -euo pipefail
[[ $# == 1 && "$(uname -m)" == arm64 ]] || { echo "Usage on Apple silicon: bash build-image-engine.sh OUTPUT_DIR" >&2; exit 2; }
revision=f036d778c08c8dc7173adda072848cd89f22e47f
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git init -q "$work/src"
git -C "$work/src" fetch --depth 1 https://github.com/leejet/stable-diffusion.cpp.git "$revision"
git -C "$work/src" checkout --detach "$revision"
git -C "$work/src" submodule update --init --depth 1 ggml
cmake -S "$work/src" -B "$work/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_DEPLOYMENT_TARGET=14.0 \
  -DCMAKE_OSX_ARCHITECTURES=arm64 -DSD_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON -DGGML_NATIVE=OFF \
  -DBUILD_SHARED_LIBS=OFF -DSD_OPENSSL=OFF -DSD_WEBP=OFF -DSD_WEBM=OFF
cmake --build "$work/build" --target sd-cli --parallel 3
renderer="$work/build/bin/sd-cli"
"$renderer" --help > "$work/cli-help.txt" 2>&1
grep -q -- '--diffusion-model' "$work/cli-help.txt"
mkdir -p "$1"
install -m 755 "$renderer" "$1/sd-cli"
install -m 644 "$work/src/LICENSE" "$1/LICENSE"
echo "$revision" > "$1/REVISION"
