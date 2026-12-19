# Third-party components

Capy Space's own code is licensed under Apache-2.0 (see [LICENSE](LICENSE)). It does not bundle model weights or
third-party binaries in this repository: the installer downloads them from their publishers, and each keeps its own
license. Check each license before redistributing.

## Models the installer can download

| Component | Source | License |
|---|---|---|
| Gemma 4 E4B (GGUF, Q4_0) and vision projector | https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF | Apache-2.0 |
| EmbeddingGemma 300M (GGUF, Q8_0) | https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF | Gemma Terms of Use (https://ai.google.dev/gemma/terms) |
| EmbeddingGemma 2 (GGUF, Q8_0) and projector | https://huggingface.co/ggml-org/embeddinggemma-2-GGUF | Apache-2.0 |
| CAM++ speaker embeddings (3D-Speaker, VoxCeleb, ONNX export by sherpa-onnx) for meeting voice labels | https://www.modelscope.cn/models/iic/speech_campplus_sv_en_voxceleb_16k | Apache-2.0 |

## Runtimes

| Component | Source | License |
|---|---|---|
| llama.cpp (llama-server) | https://github.com/ggml-org/llama.cpp | MIT |
| GenieX CLI (optional, Snapdragon NPU) | https://geniex.aihub.qualcomm.com | Qualcomm's terms; installed separately by the user |
| Python packages | `requirements.txt` | each package's license |
| Rust crates (native components) | `native/Cargo.lock` | each crate's license |

## Optional models (set up manually for now)

Voice output (Kokoro), live-caption speech recognition (Foundry Local), image creation and editing, upscaling and the
larger reasoning model are optional features. They are not downloaded by the installer yet; their licenses differ
(for example Stable Diffusion 1.5 uses CreativeML OpenRAIL-M) and must be checked before use.
