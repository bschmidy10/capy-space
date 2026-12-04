# Snapdragon local PII benchmark

Capy’s rules and GLiNER complement each other. Combining their saved predictions fully covered 38 of 46 sensitive spans and touched 14 of 28 marked safe phrases. Gemma covered 43 of 46 spans. Its three partial matches left only line breaks or the word `Bearer` and a space. All credential-value and identifying characters in those three spans were masked. GLiNER remains a qualification asset.

## Results

Each input was a synthetic user prompt or synthetic OCR transcript. Coverage requires every character in an annotated sensitive span to be masked, including spaces and line breaks. One safe control counts as touched if any character in it was masked. The extra-character column counts all masked non-whitespace characters outside sensitive spans, including text outside marked controls.

| Detector | Full coverage | Partial | Untouched sensitive spans | Safe controls touched | Extra characters | Warm p50 / p95 | Cold p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Capy rules | 17/46 | 0 | 29 | 2/28 | 15 | 0.026 / 0.040 ms | 0.110 / 0.130 s |
| GLiNER UINT8 | 30/46 | 6 | 10 | 13/28 | 209 | 19.5 / 22.4 ms | 0.582 / 0.686 s |
| Gemma Q4_0 | 43/46 | 3 | 0 | 14/28 | 265 | 2512.5 / 3517.8 ms | 7.334 / 8.960 s |

A secondary check ignored whitespace and the standard `Bearer ` prefix. Rules left sensitive characters visible in 29 spans, GLiNER in 12 and Gemma in zero. This check was added after inspecting partial matches. The strict pre-defined measure remains above. All three detectors completed every scored input.

## Per-class misses and false redactions

Misses include partial and wholly exposed spans. Each pair gives **misses / safe controls touched**. A dash means the fixture included no safe control for that class. OCR with line wrapping, spaced or obfuscated contact details, a repeated name, and a reserved SSN format are included.

| Class | Sensitive spans | Safe controls | Rules | GLiNER | Gemma |
|---|---:|---:|---:|---:|---:|
| address | 5 | 1 | 5 / 0 | 0 / 1 | 1 / 1 |
| bank | 2 | 1 | 1 / 0 | 1 / 0 | 0 / 0 |
| card | 2 | 1 | 0 / 0 | 1 / 1 | 0 / 1 |
| client | 2 | 4 | 2 / 0 | 0 / 3 | 0 / 2 |
| date of birth | 3 | 4 | 3 / 0 | 1 / 2 | 0 / 3 |
| email | 4 | 0 | 1 / — | 4 / — | 0 / — |
| id | 2 | 4 | 2 / 0 | 0 / 3 | 0 / 2 |
| internal url | 2 | 1 | 0 / 0 | 2 / 0 | 0 / 1 |
| ip | 3 | 4 | 1 / 2 | 1 / 2 | 0 / 1 |
| medical id | 2 | 2 | 2 / 0 | 1 / 0 | 0 / 2 |
| name | 9 | 2 | 9 / 0 | 4 / 1 | 1 / 0 |
| phone | 3 | 0 | 0 / — | 0 / — | 0 / — |
| project | 2 | 4 | 2 / 0 | 0 / 0 | 0 / 1 |
| secret | 3 | 0 | 0 / — | 1 / — | 1 / — |
| ssn | 2 | 0 | 1 / — | 0 / — | 0 / — |

| Input | Sensitive / safe spans | Rules covered / safe touched | GLiNER covered / safe touched | Gemma covered / safe touched |
|---|---:|---:|---:|---:|
| Prompt | 22 / 15 | 9 / 1 | 13 / 8 | 21 / 6 |
| OCR text | 24 / 13 | 8 / 1 | 17 / 5 | 22 / 8 |

## Hardware and measurement

- Lenovo 21N1CTO1WW, Snapdragon X Elite X1E78100, 12 Oryon CPU cores, 63.5 GiB usable RAM. Windows ARM64 Python 3.11.9, ONNX Runtime 1.32.0, ONNX Runtime QNN plugin 2.8.0 and Tokenizers 0.23.3.
- GLiNER ran with four CPU intra-op threads and one inter-op thread. An untimed successful trace recorded 1,293 CPU EP node events. A separate QNN HTP attempt reported 116 QNN and 1,133 CPU events before failing at `/core/Expand` with an invalid expand shape. The QNN run produced no prediction. [CPU trace summary](results/provider-cpu.json) · [QNN trace summary](results/provider-qnn.json)
- Gemma used Capy’s cached `capy-chat-Q4_0.gguf` via an isolated GenieX process on a temporary numeric loopback port. The observed process used NPU selection and loaded `ggml-hexagon.dll` alongside CPU and OpenCL libraries. Per-kernel placement was unavailable. This is native GenieX inference. ORT execution providers apply to the GLiNER run.
- Gemma received the existing Shield privacy-review prompt on the original synthetic text, at temperature zero, and used Shield’s exact-literal parser. This measures the model contribution independently. Capy’s production smart path applies rules first. Rules-only predictions were checked against the output of `shieldredaction.sanitize_text` for each fixture.
- 15 prompts and 14 OCR transcripts, 46 sensitive spans across 15 classes and 28 negative controls. Each method received the same plain text without labels or annotations. GLiNER used 16 fixed label prompts, a 0.30 threshold, first-subtoken pooling and start/end/inside decoding. Confidence and taxonomy were not tuned on these fixtures. [Model card](https://huggingface.co/knowledgator/gliner-pii-small-v1.0/blob/d21aad5b4a7ec82b3d0970fd1ac74a12c087d85e/README.md) · [GLiNER reference decoder](https://github.com/urchade/GLiNER/blob/main/gliner/decoding/decoder.py)
- Cold time starts before a fresh Python worker and ends after its first decoded prediction on the same fixture. It includes imports, session or benchmark-server startup, model loading and inference. Windows’ file cache was retained. Cold sample counts were 12 for rules and GLiNER, 5 for Gemma. Warm time covers a single end-to-end request on the retained worker, including local HTTP for Gemma. Warm samples were 145, 87 and 29 respectively. Cases were shuffled deterministically each pass. Benchmarks ran sequentially, with linear-interpolated percentiles. The five-sample Gemma cold p95 is an estimate.
- Coverage is untyped mask coverage. A correct mask protects the text even if the detector assigns a different class. Clean controls measure unnecessary masking. No image OCR engine, live user data or production service was exercised. Small class counts, English-only fixtures, and absent negative examples in several classes limit generalization.

## Reproduction and provenance

From this directory, use the installed project venv. The Gemma command starts and stops only benchmark-owned processes.

```powershell
..\..\venv\Scripts\python.exe -B run.py rules --cold 12 --warm 5
..\..\venv\Scripts\python.exe -B run.py gliner --cold 12 --warm 3
..\..\venv\Scripts\python.exe -B run.py gemma --cold 5 --warm 1
..\..\venv\Scripts\python.exe -B provider_probe.py cpu
..\..\venv\Scripts\python.exe -B provider_probe.py qnn
```

The three approved model assets occupy 86,268,409 bytes in the Git-ignored `assets/` directory. The UINT8 graph SHA-256 is `891589426ee96f2748b16439f44fad8c3f97e198e002a6637e58dee989500216`. The tokenizer and config were verified against their Git blob IDs at the same revision. [Pinned repository manifest](https://huggingface.co/api/models/knowledgator/gliner-pii-small-v1.0/tree/d21aad5b4a7ec82b3d0970fd1ac74a12c087d85e?recursive=true)

Per-case predictions, misses, safe-control hits, sample counts and timings are in [rules.json](results/rules.json), [gliner.json](results/gliner.json) and [gemma.json](results/gemma.json). The [fixture file](fixtures.json) has SHA-256 `5c0f9a9299313aa6abd073fe4df1aa2367b410195e084589cd8eeb1fb13c224a`.
