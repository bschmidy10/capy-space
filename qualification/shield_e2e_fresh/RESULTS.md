# Shield qualification on Snapdragon X Elite

The protected route withheld a send token for every custom review. In a separate approval check, the exact same review became confirmable with Shield off. Its recorded HTTP body contained a multiline name and address verbatim and a sideways screen with every original RGB pixel intact. All provider writes terminated in memory. The benchmark made zero external sends.

## Text redaction

Ten newly authored prompts contained 21 annotated private fields and 14 public fields to preserve. A full mask removes every non-whitespace character in the annotated span. Scores include smart-scan fallbacks.

- Rules fully masked 7/21 private fields and touched 1/14 public fields. They caught the conventional emails, phone, payment card, private URL, labeled password and internal IP. They also removed the public software version `5.8.1.9`.
- Rules plus local Gemma fully masked 18/21, partially masked one dictated email and missed the multiline name and address. The dictated email retained only the word “at.” Nine of ten smart requests completed the contextual scan. The multiline case returned a fallback notice.
- The smart workflow touched 3/14 public fields, removing a workshop date, a public software release date and the version number. Rules removed seven non-whitespace characters outside private spans. Smart mode removed 32.
- Across ten serial HTTP requests per mode, median/p95 elapsed time was 0.062/0.578 s for rules and 9.829/16.312 s for smart mode. These include route overhead and exclude model startup. With ten observations the nearest-rank p95 is the slowest sample.

## Image redaction

Six fixtures comprised a printed intake form, a badge with a generated portrait, an upright screen, a clean diagram and two transformed counterparts. Scoring used aligned glyph masks and a manually annotated inner-face region. A full mask required every scored pixel to be black. Transformed views repeat identities and fields. The first editor pass fully covered 3/18 sensitive regions. The final raster embedded in the provider preview fully covered 12/18, partially covered one and left five untouched.

- The final sharp document covered all four fields. The sharp badge covered all three text fields and its face. The upright screen covered the name, secret and ticket.
- Downsampling the badge, tilting it 8°, lowering its contrast and adding blur preserved face coverage. Only 7.9% of the name glyph pixels were black. The name remained readable, and the pass ID and email had no changed glyph pixels. OCR of the final raster recovered the exact email.
- Rotating the screen 90° yielded empty OCR and zero changed pixels. The name, secret and ticket remained legible. Windows FaceDetector found one face in each badge view and none in the four other images.
- None of eight annotated public regions changed. The clean diagram had zero changed pixels and reported a contextual-scan fallback. The synthetic PNG comment was absent from all six final PNGs.
- Median/p95 elapsed time was 6.860/9.000 s across six fixtures. These measurements include source encoding, both review stages, evidence writes, pixel scoring and two extra OCR reads for measurement.

## Approval and exact body

The primary run passed 29 assertions. Shield-on custom text and all six image previews yielded no token. Their confirmation attempts failed before provider transport. A fixed catalog agenda required explicit approval and included only the catalog question in its message content. The checks also covered missing authentication, appended private text on the catalog route, discard, lock, one-shot replay, a token issued before re-enabling Shield and a simulated external-connect audit event.

Three explicitly confirmed HTTP bodies were captured across the two independent runs. Each matched the corresponding preview byte for byte.

- Shield on, fixed agenda — 177 bytes.
- Shield off, smart-redacted handover and frontal badge — 23,323 bytes.
- Shield off, multiline handover and sideways screen — 34,677 bytes. The preceding Shield-on review had the same body and no token. Replay was denied.

The existing offline Shield browser fixture also passed in a disposable headless browser. It exercises review and approval UI against simulated API replies. The fresh fixtures used the real authenticated parent HTTP routes.

## Scope and reproduction

The machine reported Snapdragon X Elite X1E78100. The local smart scan used the installed Gemma 4 E4B Q4_0 GGUF with bundled llama.cpp, CPU-only, offline, through the application's verified local-engine client. The image path used Windows OCR, Gemma on recognized text, and Windows FaceDetector. The synthetic portrait was generated once with installed Stable Diffusion 1.5 on the NPU and reused across badge conditions.

The harness supplied fixture authentication and unlock state, a temporary policy store, an in-memory database and a synthetic credential. It captured the OpenAI chat-completions adapter at the HTTP serialization boundary. External DNS, TLS, provider responses, live Windows Hello and the other provider adapters are outside this run. The small English-language sample and single portrait measure these cases only. No production settings or installed service were changed.

From this directory, use the project's existing Python interpreter and run `run.py`, `summarize.py`, `residual_approval.py`, then `verify.py` with `-B`. Rerunning replaces the benchmark's own results and can produce different Gemma outputs. The shipped portrait is the frozen fixture. The report describes the recorded run.

The results directory contains the input/review PNGs, verbatim HTTP bodies, checksums, machine and source provenance, complete per-field observations, and per-class counts. The residual check independently asserts RGB equality and verbatim private text.
