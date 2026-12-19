#!/bin/bash
# Install, repair or check Capy Space on a Mac (Apple Silicon). The macOS counterpart of install.ps1.
#
# What runs on macOS: the Python server and web UI, chat (llama.cpp on the GPU through Metal), search by meaning,
# Capy's memory, web answers, briefings, file search, screen history (ScreenCaptureKit + Vision), clipboard history,
# Touch ID unlock, and the menu-bar app (macos/) with the ⌥Space overlay, which starts the server for you.
# Also meeting notes, voice, "Hey Capy", live captions and "Do it for me". Not yet on macOS: see PORTING.md.
#
# The easiest install is the disk image on the GitHub release: the app carries Python, Capy's code and llama.cpp, and
# downloads the models itself (it runs this script with --models-only). From a clone instead:
# clone the repository to ~/Library/Application Support/MyRecall, then run:   ./install-mac.sh
#   --check        only report what's installed and what's missing; change nothing
#   --clean        rebuild the Python environment from scratch
#   --yes          answer yes to the download questions
#   --models-only  only download the models (the app does this; the folder comes from MYRECALL_ROOT)
#   --image-models-only  download optional Z-Image weights for the bundled Metal renderer
#   --light-image-models-only  download the smaller Z-Image variant
#   --photo-models-only  download the optional photo search models
#   --edit-models-only  download background removal and Fast upscaling
#   --smart-model-only  download the optional smarter chat model (Apple silicon): Gemma 4 26B A4B with 32 GB or more,
#                       Qwen4-35B-A3B with 48 GB or more
#   --voice-only   download the optional natural voice for spoken replies, Kokoro-82M
#   --deep-model-only  download the optional deep think model, Inkling 2 Mini (Apple silicon with 36 GB or more)
# Nothing is downloaded without asking first, and your data and settings are never touched.
set -euo pipefail

ROOT="${MYRECALL_ROOT:-$HOME/Library/Application Support/MyRecall}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="$ROOT/venv"
PY="$VENV/bin/python"
# --- pinned downloads: every file is checked against its SHA-256 and refused on a mismatch ---------------------------
# Refresh with tools/mac-download-hashes.sh (CI prints it in the "Download pins" step). llama.cpp b10734 or newer is
# needed for M5 Macs.
LLAMA_TAG="b12966"
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-macos-arm64.tar.gz"
LLAMA_SHA="0824b467b62c9b65924624924fbd3b18cab04d6dadba7fc862314c5fba8507a2"
HF="https://huggingface.co/ggml-org"
EMBED_URL="$HF/embeddinggemma-300M-GGUF/resolve/main/embeddinggemma-300M-Q8_0.gguf"
EMBED_SHA="b5ce9d77a3fc4b3b39ccb5643c36777911cc4eb46a66962eadfa3f5f60490d63"
# The chat weights are Google's own quantization-aware-trained (QAT) Q4_0 builds, pinned to one revision; the vision
# projectors stay ggml-org's Q8_0 (the same vision tower; checked with the QAT weights on an M3 Pro). Installs from
# before the switch keep their post-training Q4_0 weights (the *_PTQ_SHA pins), which still match those projectors.
E4B_URL="https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/resolve/4b4a2c1d584be7264f87aac328a1bc739ce81b6c/gemma-4-E4B_q4_0-it.gguf"
E4B_SHA="676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee"
E4B_PTQ_SHA="a555b900214b477d8880e7832e0b8925e139b0159640036b09fe472b6f2097f2"
E4B_PROJ_URL="$HF/gemma-4-E4B-it-GGUF/resolve/main/mmproj-gemma-4-E4B-it-Q8_0.gguf"
E4B_PROJ_SHA="9257f21a0f5358204b4a612cff83fad2e56412f4f607f0049331ce60c0cf9d34"
E2B_URL="https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/resolve/675cff42a74c774d6cb76f76d8eacb49b48c9b93/gemma-4-E2B_q4_0-it.gguf"
E2B_SHA="fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634"
E2B_PTQ_SHA="8e30dff3ac4c8434c49a7036fa15564bdbb6044e42bf04550bf1a096ad7e6a52"
E2B_PROJ_URL="$HF/gemma-4-E2B-it-GGUF/resolve/main/mmproj-gemma-4-E2B-it-Q8_0.gguf"
E2B_PROJ_SHA="042cc2561806cd3b5cb5efb25cab76911e3100c43cc09d854904f921924b1429"
# The smarter chat model (tiers in app/llmbackend.py SMART_TIERS). 32 GB or more: Gemma 4 26B A4B, Google's own QAT
# Q4_0 build and its vision projector. 48 GB or more: Qwen4-35B-A3B as Unsloth's UD-Q4_K_XL in two parts (the second
# is an n-gram embedding table llama.cpp reads from disk on demand) with its F16 vision projector. Both pinned.
SMART26_REV="d1c082be9cf3c8a514acf63b8761f4b41935842e"
SMART26_HF="https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf/resolve/$SMART26_REV"
SMART26_URL="$SMART26_HF/gemma-4-26B_q4_0-it.gguf"
SMART26_SHA="3eca3b8f6d7baf218a7dd6bba5fb59a56ee25fe2d567b6f5f589b4f697eca51d"
SMART26_PROJ_URL="$SMART26_HF/gemma-4-26B-it-mmproj.gguf"
SMART26_PROJ_SHA="a359953a076b877db30c31dbbb4c6d93b4a6e017ee5db5784247e4d4c0dd4f3b"
SMART35_REV="3260a77d6f04ad2a5b227b1915b6a1d148140fad"
SMART35_HF="https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/$SMART35_REV"
SMART35_URL="$SMART35_HF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
SMART35_SHA="df7f699db92f4950ec820c89925eb40d912ea6a4c3f0388610b37ffe8a9421e6"
SMART35_PART2_URL="$SMART35_HF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf"
SMART35_PART2_SHA="419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"
SMART35_PROJ_URL="$SMART35_HF/mmproj-F16.gguf"
SMART35_PROJ_SHA="3805de49141d2695d7d399ec67766b9f9d9b5f7b00050c1f3e78b3793be77ac6"
PHOTO_URL="$HF/embeddinggemma-2-GGUF/resolve/main/embeddinggemma-2-Q8_0.gguf"
PHOTO_SHA="2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135"
PHOTO_PROJ_URL="$HF/embeddinggemma-2-GGUF/resolve/main/mmproj-embeddinggemma-2-Q8_0.gguf"
PHOTO_PROJ_SHA="0531309472a6bc6f4b146c3736eee7795ec9db1903c25490d3c937490cef6dd8"
ZIMAGE_URL="https://huggingface.co/leejet/Z-Image-Turbo-GGUF/resolve/43551c7530658ace2def1eb8c15765eab41a60dd/z_image_turbo-Q4_0.gguf"
ZIMAGE_SHA="2bc57986874c84f7ec6d02d9d7070a53b0029954a0e38a6e1342eb91095572f5"
ZIMAGE_ENCODER_URL="https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/892322e1c0d25bf63f43c26df479b666d74e7a1b/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
ZIMAGE_ENCODER_SHA="3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"
ZIMAGE_VAE_URL="https://huggingface.co/Comfy-Org/Z-Image-Turbo/resolve/93fae7d/split_files/vae/ae.safetensors"
ZIMAGE_VAE_SHA="afc8e28272cd15db3919bacdb6918ce9c1ed22e96cb12c4d5ed0fba823529e38"
ZIMAGE_LIGHT_URL="https://huggingface.co/leejet/Z-Image-Turbo-GGUF/resolve/c330b76a0dac018fe13e2800855ad66de432c03c/z_image_turbo-Q2_K.gguf"
ZIMAGE_LIGHT_SHA="a9cf1b0368e24c2f9d542d2951c01f6f7fc85ed8c9ed39b5b37b15375508d58a"
ZIMAGE_LIGHT_ENCODER_URL="https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/6ea010e28d9e9465c833c628ea6980ab173a1f12/Qwen3-4B-Instruct-2507-Q2_K.gguf"
ZIMAGE_LIGHT_ENCODER_SHA="f7ed2f57713ad29e1a4ec093be0cdf3d7fd31e137e8fd4fc3edcfd04a5267862"
# Kokoro-82M (Apache-2.0), the natural voice for spoken replies: the ONNX export and voice pack that kokoro-onnx
# publishes as GitHub release assets.
KOKORO_REL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_URL="$KOKORO_REL/kokoro-v1.0.onnx"
KOKORO_SHA="7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"
KOKORO_VOICES_URL="$KOKORO_REL/voices-v1.0.bin"
KOKORO_VOICES_SHA="bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"
# Deep think: Inkling 2 Mini (Thinking Machines) as Unsloth's dynamic 4-bit GGUF, its vision projector and its DSpark
# draft model, pinned to one revision. To try another model, change these lines and DEEP_* in app/llmbackend.py.
DEEP_REV="8078d149286eec7193795413b9e0643da6d11fa1"
DEEP_HF="https://huggingface.co/unsloth/Inkling-2-Mini-GGUF/resolve/$DEEP_REV"
DEEP_URL="$DEEP_HF/Inkling-2-Mini-UD-Q4_K_XL.gguf"
DEEP_SHA="e64276656f072e9b2197a61723667cbdb71da66a716ffd966e572c21088f3cd3"
DEEP_PROJ_URL="$DEEP_HF/mmproj-F16.gguf"
DEEP_PROJ_SHA="3bff75ffeb2d6e0371ba7bd42e30d26a7d98aea681fa44b03b5a20891cfa2c5f"
DEEP_DRAFT_URL="$DEEP_HF/dspark-Inkling-2-Mini-Q8_0.gguf"
DEEP_DRAFT_SHA="3da00cf7c31bbe5662b3c0d373ecf782d74d32ef43990acc158ce60c2add72e0"
DEEP_MIN_GB=36
QUALCOMM_MODELS="https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models"
QUALCOMM_VERSION="v0.68.0"
U2NET_SHA="79cce1339502482f172e061e47e483552cb29a445151a6f1711bc6c76bcff4a0"
REALESRGAN_FAST_SHA="f7d27addf8c41bf511cf89c4fcbc898becdb22c7cf945a02a01db729fe4251f8"

BIN="$ROOT/bin"
MODELS="$ROOT/models"
CHAT_DIR="$HOME/.cache/geniex/models/local/capy-chat-vl"   # same layout as Windows: llmbackend finds it there
CHECK=0; CLEAN=0; YES=0; MODELS_ONLY=0; IMAGE_MODELS_ONLY=0; LIGHT=0; PHOTO_ONLY=0; EDIT_ONLY=0; SMALL_ONLY=0; SMART_ONLY=0; VOICE_ONLY=0; DEEP_ONLY=0
for a in "$@"; do
  case "$a" in
    --check) CHECK=1 ;; --clean) CLEAN=1 ;; --yes|-y) YES=1 ;; --models-only) MODELS_ONLY=1 ;;
    --image-models-only) IMAGE_MODELS_ONLY=1 ;;
    --light-image-models-only) IMAGE_MODELS_ONLY=1; LIGHT=1 ;;
    --photo-models-only) PHOTO_ONLY=1 ;;
    --edit-models-only) EDIT_ONLY=1 ;;
    --low-power-model) SMALL_ONLY=1 ;;
    --smart-model-only) SMART_ONLY=1 ;;
    --voice-only) VOICE_ONLY=1 ;;
    --deep-model-only) DEEP_ONLY=1 ;;
    *) echo "unknown option: $a"; exit 2 ;;
  esac
done

if [ "$(uname -s)" != "Darwin" ]; then echo "This installer is for macOS. On Windows use install.ps1."; exit 1; fi
if [ "$MODELS_ONLY" = 0 ] && [ "$IMAGE_MODELS_ONLY" = 0 ] && [ "$PHOTO_ONLY" = 0 ] && [ "$EDIT_ONLY" = 0 ] && [ "$SMALL_ONLY" = 0 ] && [ "$SMART_ONLY" = 0 ] && [ "$VOICE_ONLY" = 0 ] && [ "$DEEP_ONLY" = 0 ] && [ "$HERE" != "$ROOT" ]; then
  echo "Capy Space lives in: $ROOT"
  echo "This copy is in:     $HERE"
  echo "Clone (or move) the repository there first:  git clone <repo> \"$ROOT\""
  exit 1
fi
# Voice labels in meeting notes: CAM++ speaker embeddings (3D-Speaker, Apache-2.0), ONNX export by sherpa-onnx.
VOICE_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
VOICE_SHA="98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5"
ARCH="$(uname -m)"
[ "$ARCH" = "arm64" ] || echo "Note: this is an Intel Mac. Capy runs, but llama.cpp uses the CPU (no Metal offload)."

ask() { [ "$YES" = 1 ] && return 0; read -r -p "$1 [y/N] " r; [[ "$r" =~ ^([yY]|[yY][eE][sS])$ ]]; }
size_bytes() { curl -sIL --connect-timeout 8 --max-time 20 "$1" | awk 'tolower($1)=="content-length:"{n=$2+0} END{printf "%.0f", n}' || true; }
file_sha() { shasum -a 256 "$1" | awk '{print $1}'; }
# Downloads resume where they stopped (curl -C -) and retry on network errors. curl runs in the background so a
# TERM (the app's Quit or Cancel) stops it too, instead of leaving it writing the .part file.
CURL_PID=""
trap '[ -n "$CURL_PID" ] && kill "$CURL_PID" 2>/dev/null; exit 143' TERM INT HUP
PROGRESS=""   # --models-only: "label<TAB>bytes<TAB>file.part" for the menu-bar app's progress
get_file() {  # url dest label sha256
  local bytes got partial=0 free remaining rc=0; bytes="$(size_bytes "$1")"; bytes="${bytes:-0}"
  [ ! -f "$2.part" ] || partial="$(stat -f %z "$2.part")"
  remaining=$(( bytes > partial ? bytes - partial : 0 ))
  free="$(df -Pk "$(dirname "$2")" | awk 'NR==2 {printf "%.0f", $4 * 1024}')"
  if [ "$remaining" -gt "${free:-0}" ]; then echo "Not enough disk space for $3."; return 1; fi
  if ! ask "Download $3 ($(( remaining / 1048576 )) MB remaining, $(( ${free:-0} / 1048576 )) MB free) from $1 ?"; then echo "  skipped $3"; return 1; fi
  [ -n "$PROGRESS" ] && printf '%s\t%s\t%s\n' "$3" "$bytes" "$2.part" > "$PROGRESS"
  [ -f "$2.part" ] && echo "  resuming $3"
  curl -L --fail -sS --connect-timeout 15 --speed-limit 1024 --speed-time 90 -A capy-installer -C - --retry 5 --retry-delay 5 --retry-all-errors -o "$2.part" "$1" &
  CURL_PID=$!
  wait "$CURL_PID" || rc=$?
  CURL_PID=""
  [ -n "$PROGRESS" ] && rm -f "$PROGRESS"
  got=""; [ -f "$2.part" ] && got="$(file_sha "$2.part")"
  if [ "$got" = "$4" ]; then mv "$2.part" "$2"; return 0; fi
  if [ "$rc" != 0 ] && [ "$rc" != 33 ] && [ "$rc" != 36 ]; then  # 33/36: the server can't resume that file
    echo "  download stopped: $3 (curl error $rc). It picks up where it left off next time."
    return 1
  fi
  rm -f "$2.part"
  echo "  REFUSED $3: its SHA-256 is ${got:-missing}, expected $4. Nothing was installed."
  return 1
}
RAM_GB=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 ))
status() { printf "%-26s %s\n" "$1" "$2"; }

install_onnx() {
  local label="$1" stem="$2" folder="$3" digest="$4" extract_bytes="$5"
  local pack="${stem}-onnx-w8a8" filename="${stem}_onnx/$stem"
  local target="$folder/$pack" archive="$MODELS/.downloads/$pack.zip"
  if [ -s "$target/$filename.onnx" ] && [ -s "$target/$filename.data" ]; then
    status "$label" installed
    return 0
  fi
  if [ "$CHECK" = 1 ]; then status "$label" missing; return 0; fi
  if [ -e "$target" ]; then
    echo "An incomplete model folder already exists at $target. Move it before retrying."
    return 1
  fi
  mkdir -p "$folder" "$ROOT/data" "$(dirname "$archive")"
  PROGRESS="$ROOT/data/setup-progress.tsv"
  if [ -f "$archive" ] && [ "$(file_sha "$archive")" != "$digest" ]; then
    echo "REFUSED $label: the local archive does not match its pinned checksum."
    return 1
  fi
  [ -f "$archive" ] || get_file "$QUALCOMM_MODELS/$stem/releases/$QUALCOMM_VERSION/$pack.zip" "$archive" "$label" "$digest"
  local free stage
  free="$(df -Pk "$folder" | awk 'NR==2 {printf "%.0f", $4 * 1024}')"
  if [ "$extract_bytes" -gt "${free:-0}" ]; then echo "Not enough disk space to unpack $label."; return 1; fi
  stage="$(mktemp -d "$folder/.unpack.XXXXXX")"
  if ! unzip -q "$archive" "$pack/$filename.onnx" "$pack/$filename.data" -d "$stage" ||
     ! mv -n "$stage/$pack" "$folder/"; then
    rm -rf "$stage"
    return 1
  fi
  rm -rf "$stage"
  if [ ! -s "$target/$filename.onnx" ] || [ ! -s "$target/$filename.data" ]; then return 1; fi
  rm -f "$archive"
  status "$label" installed
}

if [ "$EDIT_ONLY" = 1 ]; then
  install_onnx "Background removal" u2net_segmentation "$MODELS/edit/U2Net-Segmentation" "$U2NET_SHA" 177000000
  install_onnx "Fast upscaling" real_esrgan_general_x4v3 "$MODELS/real_esrgan_general_x4v3" "$REALESRGAN_FAST_SHA" 5000000
  exit 0
fi

if [ "$IMAGE_MODELS_ONLY" = 1 ]; then
  [ "$ARCH" = arm64 ] || { echo "This image renderer requires Apple silicon."; exit 1; }
  model_dir="$MODELS/z-image"
  weight=z_image_turbo-Q4_0.gguf; encoder=Qwen3-4B-Instruct-2507-Q4_K_M.gguf
  weight_url="$ZIMAGE_URL"; weight_sha="$ZIMAGE_SHA"; encoder_url="$ZIMAGE_ENCODER_URL"; encoder_sha="$ZIMAGE_ENCODER_SHA"
  if [ "$LIGHT" = 1 ]; then
    weight=z_image_turbo-Q2_K.gguf; encoder=Qwen3-4B-Instruct-2507-Q2_K.gguf
    weight_url="$ZIMAGE_LIGHT_URL"; weight_sha="$ZIMAGE_LIGHT_SHA"
    encoder_url="$ZIMAGE_LIGHT_ENCODER_URL"; encoder_sha="$ZIMAGE_LIGHT_ENCODER_SHA"
  fi
  if [ "$CHECK" = 1 ]; then
    for name in "$weight" "$encoder" ae.safetensors; do
      status "$name" "$([ -s "$model_dir/$name" ] && echo installed || echo missing)"
    done
    exit 0
  fi
  mkdir -p "$model_dir" "$ROOT/data"
  PROGRESS="$ROOT/data/setup-progress.tsv"
  [ -s "$model_dir/$weight" ] || get_file "$weight_url" "$model_dir/$weight" "Z-Image Turbo weights" "$weight_sha"
  [ -s "$model_dir/$encoder" ] || get_file "$encoder_url" "$model_dir/$encoder" "Z-Image text encoder" "$encoder_sha"
  [ -s "$model_dir/ae.safetensors" ] || get_file "$ZIMAGE_VAE_URL" "$model_dir/ae.safetensors" "Z-Image decoder" "$ZIMAGE_VAE_SHA"
  echo "Image models ready."
  exit 0
fi

if [ "$SMALL_ONLY" = 1 ]; then
  # The smaller chat model (Gemma 4 E2B, about 3.9 GB) that low-power mode answers with. Its own folder, so the
  # main model's folder keeps one projector.
  small_dir="$HOME/.cache/geniex/models/local/capy-chat-small"
  small="$small_dir/capy-chat-small-Q4_0.gguf"; small_proj="$small_dir/capy-chat-small-mmproj-Q8_0.gguf"
  if [ "$CHECK" = 1 ]; then
    status "low-power model" "$([ -s "$small" ] && [ -s "$small_proj" ] && echo installed || echo missing)"
    exit 0
  fi
  mkdir -p "$ROOT/data" "$small_dir"
  PROGRESS="$ROOT/data/setup-progress.tsv"
  [ -s "$small" ] || get_file "$E2B_URL" "$small" "low-power chat model Gemma 4 E2B (Apache-2.0)" "$E2B_SHA" || exit 1
  [ -s "$small_proj" ] || get_file "$E2B_PROJ_URL" "$small_proj" "Gemma 4 E2B vision projector" "$E2B_PROJ_SHA" || exit 1
  echo "Low-power model ready."
  exit 0
fi

if [ "$PHOTO_ONLY" = 1 ]; then
  photo="$MODELS/embeddinggemma-2-Q8_0.gguf"
  projector="$MODELS/mmproj-embeddinggemma-2-Q8_0.gguf"
  if [ "$CHECK" = 1 ]; then
    status "photo search" "$([ -s "$photo" ] && [ -s "$projector" ] && echo installed || echo missing)"
    exit 0
  fi
  mkdir -p "$ROOT/data" "$MODELS"
  PROGRESS="$ROOT/data/setup-progress.tsv"
  [ -s "$photo" ] || get_file "$PHOTO_URL" "$photo" "photo search model" "$PHOTO_SHA"
  [ -s "$projector" ] || get_file "$PHOTO_PROJ_URL" "$projector" "photo search projector" "$PHOTO_PROJ_SHA"
  exit 0
fi

if [ "$SMART_ONLY" = 1 ]; then
  if [ "$RAM_GB" -ge 48 ]; then
    smart_dir="$MODELS/chat-35b"; smart_label="Qwen4-35B-A3B"
    smart="$smart_dir/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
    smart_part2="$smart_dir/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf"
    smart_proj="$smart_dir/mmproj-Qwen4-35B-A3B-F16.gguf"
  else
    smart_dir="$MODELS/chat-26b"; smart_label="Gemma 4 26B A4B"
    smart="$smart_dir/gemma-4-26B-A4B-it-qat-Q4_0.gguf"; smart_part2=""
    smart_proj="$smart_dir/mmproj-gemma-4-26B-A4B-it.gguf"
  fi
  if [ "$CHECK" = 1 ]; then
    status "smarter chat model" "$([ -s "$smart" ] && [ -s "$smart_proj" ] && { [ -z "$smart_part2" ] || [ -s "$smart_part2" ]; } && [ ! -e "$smart_dir/downloading" ] && echo "installed ($smart_label)" || echo "missing ($smart_label)")"
    exit 0
  fi
  [ "$ARCH" = arm64 ] || { echo "The smarter chat model requires Apple silicon."; exit 1; }
  [ "$RAM_GB" -ge 32 ] || { echo "The smarter chat model needs 32 GB of memory; this Mac has $RAM_GB GB."; exit 1; }
  mkdir -p "$ROOT/data" "$smart_dir"
  # Up front, for all the files together, with 5 GB to spare: a disk filled by the model is worse than no model.
  need_gb=$([ "$RAM_GB" -ge 48 ] && echo 37 || echo 16)
  free_gb=$(df -Pk "$smart_dir" | awk 'NR==2 {printf "%d", $4 / 1048576}')
  have_gb=$(du -sk "$smart_dir" 2>/dev/null | awk '{printf "%d", $1 / 1048576}')
  if [ $(( need_gb - have_gb + 5 )) -gt "${free_gb:-0}" ]; then
    echo "Not enough disk space for $smart_label: it needs about $(( need_gb - have_gb )) GB more plus 5 GB to spare, and $free_gb GB is free."
    exit 1
  fi
  PROGRESS="$ROOT/data/setup-progress.tsv"
  # The app switches to the new model only once every file is verified and "downloading" is gone.
  touch "$smart_dir/downloading"
  if [ "$RAM_GB" -ge 48 ]; then
    [ -s "$smart_proj" ] || get_file "$SMART35_PROJ_URL" "$smart_proj" "Qwen4-35B-A3B vision projector" "$SMART35_PROJ_SHA" || exit 1
    [ -s "$smart_part2" ] || get_file "$SMART35_PART2_URL" "$smart_part2" "Qwen4-35B-A3B (part 2 of 2)" "$SMART35_PART2_SHA" || exit 1
    [ -s "$smart" ] || get_file "$SMART35_URL" "$smart" "smarter chat model Qwen4-35B-A3B (Apache-2.0)" "$SMART35_SHA" || exit 1
  else
    [ -s "$smart_proj" ] || get_file "$SMART26_PROJ_URL" "$smart_proj" "Gemma 4 26B A4B vision projector" "$SMART26_PROJ_SHA" || exit 1
    [ -s "$smart" ] || get_file "$SMART26_URL" "$smart" "smarter chat model Gemma 4 26B A4B (Apache-2.0)" "$SMART26_SHA" || exit 1
  fi
  rm -f "$smart_dir/downloading"
  # Gemma 4 12B, which this replaces, is no longer used once a newer model is ready: give its 6.9 GB back.
  rm -rf "$MODELS/chat-12b"
  echo "Smarter chat model ready ($smart_label)."
  exit 0
fi

VOICE_DIR="$MODELS/kokoro"
VOICE="$VOICE_DIR/kokoro-v1.0.onnx"; VOICE_PACK="$VOICE_DIR/voices-v1.0.bin"
voice_models() {
  mkdir -p "$VOICE_DIR"
  [ -s "$VOICE_PACK" ] || get_file "$KOKORO_VOICES_URL" "$VOICE_PACK" "Kokoro voice pack" "$KOKORO_VOICES_SHA" || return 1
  [ -s "$VOICE" ] || get_file "$KOKORO_URL" "$VOICE" "natural voice Kokoro-82M (Apache-2.0)" "$KOKORO_SHA" || return 1
}

if [ "$VOICE_ONLY" = 1 ]; then
  if [ "$CHECK" = 1 ]; then
    status "natural voice" "$([ -s "$VOICE" ] && [ -s "$VOICE_PACK" ] && echo installed || echo missing)"
    exit 0
  fi
  mkdir -p "$ROOT/data"
  PROGRESS="$ROOT/data/setup-progress.tsv"
  voice_models || exit 1
  echo "Natural voice ready."
  exit 0
fi

if [ "$DEEP_ONLY" = 1 ]; then
  deep_dir="$MODELS/inkling2-mini"
  deep="$deep_dir/Inkling-2-Mini-UD-Q4_K_XL.gguf"
  deep_proj="$deep_dir/mmproj-F16.gguf"; deep_draft="$deep_dir/dspark-Inkling-2-Mini-Q8_0.gguf"
  if [ "$CHECK" = 1 ]; then
    status "deep think model" "$([ -s "$deep" ] && [ -s "$deep_proj" ] && [ -s "$deep_draft" ] && echo installed || echo missing)"
    exit 0
  fi
  [ "$ARCH" = arm64 ] || { echo "Deep think requires Apple silicon."; exit 1; }
  [ "$RAM_GB" -ge "$DEEP_MIN_GB" ] || { echo "Deep think needs $DEEP_MIN_GB GB of memory; this Mac has $RAM_GB GB."; exit 1; }
  mkdir -p "$ROOT/data" "$deep_dir"
  PROGRESS="$ROOT/data/setup-progress.tsv"
  # The app treats deep think as installed only once the weights are complete and "downloading" is gone, so the
  # smaller files come first and the marker stays until the last file is verified.
  touch "$deep_dir/downloading"
  [ -s "$deep_proj" ] || get_file "$DEEP_PROJ_URL" "$deep_proj" "Inkling 2 Mini vision projector" "$DEEP_PROJ_SHA" || exit 1
  [ -s "$deep_draft" ] || get_file "$DEEP_DRAFT_URL" "$deep_draft" "Inkling 2 Mini draft model" "$DEEP_DRAFT_SHA" || exit 1
  [ -s "$deep" ] || get_file "$DEEP_URL" "$deep" "deep think model Inkling 2 Mini (Apache-2.0)" "$DEEP_SHA" || exit 1
  rm -f "$deep_dir/downloading"
  echo "Deep think ready."
  exit 0
fi

# 3.11 to 3.14: the Foundry Local SDK in requirements.txt has no build for 3.15 yet.
SYS_PY=""; PY_OK=0
for cand in python3.13 python3.12 python3.14 python3.11 python3; do
  c="$(command -v "$cand" || true)"
  if [ -n "$c" ] && "$c" -c 'import sys; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 14)))' 2>/dev/null; then SYS_PY="$c"; PY_OK=1; break; fi
done
EMBED="$MODELS/embeddinggemma-300M-Q8_0.gguf"
VOICE="$MODELS/speaker-campplus/campplus_sv_en_voxceleb_16k.onnx"
CHAT="$CHAT_DIR/capy-chat-Q4_0.gguf"
CHAT_PROJ="$CHAT_DIR/capy-chat-mmproj-Q8_0.gguf"
PHOTO="$MODELS/embeddinggemma-2-Q8_0.gguf"; PHOTO_PROJ="$MODELS/mmproj-embeddinggemma-2-Q8_0.gguf"

chat_models() {
  local model_sha model_url proj_url proj_sha label have_chat=0
  if [ -f "$CHAT" ]; then
    [ ! -f "$CHAT_PROJ" ] || return 0
    # Recovery only: the file name is shared by E2B and E4B. Match the already installed weights,
    # even if they were moved from a Mac with a different amount of memory.
    have_chat=1
    model_sha="$(file_sha "$CHAT")" || return 1
  elif [ "$RAM_GB" -gt 0 ] && [ "$RAM_GB" -le 8 ]; then
    model_sha="$E2B_SHA"
  else
    model_sha="$E4B_SHA"
  fi

  case "$model_sha" in
    "$E2B_SHA"|"$E2B_PTQ_SHA") model_url="$E2B_URL"; proj_url="$E2B_PROJ_URL"; proj_sha="$E2B_PROJ_SHA"; label="Gemma 4 E2B" ;;
    "$E4B_SHA"|"$E4B_PTQ_SHA") model_url="$E4B_URL"; proj_url="$E4B_PROJ_URL"; proj_sha="$E4B_PROJ_SHA"; label="Gemma 4 E4B" ;;
    *) echo "The installed chat model is custom. Use the vision projector that matches its weights."; return 1 ;;
  esac

  if [ "$have_chat" = 0 ] && [ -f "$CHAT_PROJ" ] && [ "$(file_sha "$CHAT_PROJ")" != "$proj_sha" ]; then
    # Replace an incompatible projector before installing the matching chat weights.
    get_file "$proj_url" "$CHAT_PROJ" "$label vision projector" "$proj_sha" || return 1
  fi
  if [ "$have_chat" = 0 ]; then
    get_file "$model_url" "$CHAT" "chat model $label (Apache-2.0)" "$model_sha" || return 1
  fi
  if [ ! -f "$CHAT_PROJ" ]; then
    get_file "$proj_url" "$CHAT_PROJ" "$label vision projector" "$proj_sha" || return 1
  fi
}

models_section() {
  # --- models (same sources as install.ps1) --------------------------------------------------------------------------
  mkdir -p "$MODELS" "$CHAT_DIR"
  if [ ! -f "$EMBED" ]; then
    echo "The search model EmbeddingGemma 300M is provided under Google's Gemma Terms of Use: https://ai.google.dev/gemma/terms"
    if ask "Do you accept the Gemma Terms of Use for this model?"; then
      get_file "$EMBED_URL" "$EMBED" "search model EmbeddingGemma 300M" "$EMBED_SHA" || true
    else
      echo "  skipped: search by meaning stays off until the model is installed"
    fi
  fi
  chat_models || true
  if [ ! -f "$VOICE" ]; then
    mkdir -p "$(dirname "$VOICE")"
    get_file "$VOICE_URL" "$VOICE" "meeting voice labels CAM++ (Apache-2.0, 28 MB)" "$VOICE_SHA" || true
  fi
  if [ "$MODELS_ONLY" = 0 ]; then  # optional: not in the app's first run
    [ -f "$PHOTO" ] || get_file "$PHOTO_URL" "$PHOTO" "optional photo search model EmbeddingGemma 2 (Apache-2.0)" "$PHOTO_SHA" || true
    if [ -f "$PHOTO" ] && [ ! -f "$PHOTO_PROJ" ]; then
      get_file "$PHOTO_PROJ_URL" "$PHOTO_PROJ" "EmbeddingGemma 2 image projector" "$PHOTO_PROJ_SHA" || true
    fi
    voice_models || true
  fi
}

if [ "$MODELS_ONLY" = 1 ]; then
  echo "Capy Space model download · $(date)"
  mkdir -p "$ROOT/data"; PROGRESS="$ROOT/data/setup-progress.tsv"
  models_section
  if [ -f "$EMBED" ] && [ -f "$CHAT" ] && [ -f "$CHAT_PROJ" ]; then echo "Models ready."; exit 0; fi
  echo "Some models are still missing."; exit 1
fi

echo "Capy Space installer · macOS $(sw_vers -productVersion) · $ARCH"
status python "$([ $PY_OK = 1 ] && echo "$("$SYS_PY" -V) ($SYS_PY)" || echo 'missing: brew install python@3.13 (3.11 to 3.14)')"
status environment "$([ -x "$PY" ] && echo "ok ($VENV)" || echo 'missing (created by the installer)')"
status "llama.cpp (Metal)" "$([ -x "$BIN/llama-server" ] && echo ok || echo missing)"
status "search model" "$([ -f "$EMBED" ] && echo ok || echo missing)"
status "chat model" "$([ -f "$CHAT" ] && echo "ok ($(basename "$CHAT"))" || { [ "$RAM_GB" -gt 0 ] && [ "$RAM_GB" -le 8 ] && echo 'missing (Gemma 4 E2B, about 3.9 GB with its vision part)' || echo 'missing (Gemma 4 E4B, about 5.7 GB with its vision part)'; })"
status "chat vision projector" "$([ -f "$CHAT_PROJ" ] && echo ok || echo missing)"
status "meeting voice labels" "$([ -f "$VOICE" ] && echo ok || echo 'missing (28 MB)')"
status "photo search (optional)" "$([ -f "$PHOTO" ] && [ -f "$PHOTO_PROJ" ] && echo ok || echo 'not installed (825 MB, optional)')"
status "natural voice (optional)" "$([ -s "$VOICE" ] && [ -s "$VOICE_PACK" ] && echo ok || echo 'not installed (354 MB, optional)')"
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
  if [ "$ARCH" != arm64 ]; then
    echo "  Intel Mac: install llama.cpp by hand (brew install llama.cpp, then link llama-server into $BIN)"
  else
    tmp="$(mktemp -d)"; arc="$tmp/$(basename "$LLAMA_URL")"
    if get_file "$LLAMA_URL" "$arc" "llama.cpp $LLAMA_TAG (Metal)" "$LLAMA_SHA"; then
      mkdir -p "$tmp/x" "$BIN"
      tar -xzf "$arc" -C "$tmp/x"
      server="$(find "$tmp/x" -type f -name llama-server | head -1)"
      if [ -n "$server" ]; then
        cp -R "$(dirname "$server")"/. "$BIN"/   # the server and the dylibs next to it
        xattr -dr com.apple.quarantine "$BIN" 2>/dev/null || true
        echo "  llama.cpp $LLAMA_TAG installed in $BIN"
      else
        echo "  the llama.cpp archive had no llama-server"
      fi
    fi
    rm -rf "$tmp"
  fi
fi

models_section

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
