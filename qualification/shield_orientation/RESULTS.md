# Shield final-image qualification

The final reviewed PNG fully covered all 26 annotated private regions across ten fresh synthetic fixtures, including three inner-face regions. None of the 11 annotated public regions changed. The editor alone covered 18/26. Both counts include transformed versions of the same content. Coverage requires black pixels on every scored glyph or inner-face pixel. The comparison uses the PNG extracted from the actual custom-preview provider body.

## OCR and local model

- Three downsampled, low-contrast badges at +9°, −11° and +6° retained complete name, ID, email and inner-face coverage. Three screens at ±90° retained complete owner, ticket and secret coverage. The +6° badge and one sideways screen used separate held-out values.
- Windows OCR read the wrapped document as five rows. With an empty contextual match list, the production deterministic pass covered all four fragments of the multiline recipient and street address. The public stock description stayed visible.
- On the packing note, the editor left the unlabelled name visible. Real Gemma returned `["Nina Dalven"]`, the final PNG covered the name, and the second contextual call returned `[]`. The public packing instruction remained visible.
- On the material inventory, all four real Gemma calls across two policy states returned `[]`. All 265,200 RGB pixels survived unchanged. The two reviewed bodies were identical. Shield-on withheld the token. The disposable Shield-off preview issued one token, which the harness discarded. The separate clean-only repeat produced the same outcome.
- Nine fresh previews returned `checked`. A graphic containing only a colored shape returned `unverified` because its nonuniform raster had no recognized text. It remained reviewable, received no token with Shield off, and its confirmation attempt failed. All ten Shield-on previews withheld tokens.
- The recorded elapsed times across ten fixtures were 1.41–3.53 s, with a 2.12 s median. Timings include native editor OCR, preview preparation, final-pixel verification, measurement OCR and evidence writes. They exclude model startup and the extra policy-state check.

## Exact previous misses

The harness confirmed RGB equality with the previously frozen inputs. The tilted badge now fully covered its name, pass ID, email and inner face and received `checked`. The sideways screen now also receives `checked`. The final PNG covers all three private values and preserves the public version number. Shield distinguishes the aligned, separately spaced release-version field below an empty API-key label from a wrapped credential.

The installed request inspector passed seven local checks with Shield enabled. These covered the archived sideways screenshot plus clockwise and counterclockwise variants of an empty label, an opaque synthetic key, and a provider-format synthetic key. Both blank screenshots passed without a changed pixel. In every populated variant, every ink pixel of the key was black in the exact request image and every pixel of the version text was preserved. All seven previews withheld the send token. The native Windows OCR regression in `tests/test_shield_api_key_rows.py` also checks that the final verifier flags the same keys when they are still visible.

## Diagnosis and limits

The initial inventory failure was reproducible on the verified local engine. Gemma returned a JSON array of objects, which the strict literal-string validator rejected. A subsequent prompt produced valid strings but overredacted public materials. The final OCR prompt gives the expected string-array format, examples of public and private passages, and physical reading order. Invalid, unavailable or ungrounded model output still disables sending. Model sampling can vary between runs.

The final check decodes the encoded PNG after all resizing. A remaining detector match, incomplete contextual coverage, a failed scan, or unreadable nonuniform image keeps the exact local body available with no approval token. A positive read is a veto even if the reported box already covers black pixels. A completed scan can still miss private content. Mixed-orientation layouts, handwriting, other scripts, severe perspective and unseen faces were outside this sample. Only one generated portrait was used. Public-region counts exclude unannotated labels and background.

## Reproduction

Run `qualification/shield_orientation/qualify.py` with the installed project Python and `-B`. Use `--previous` for the original failed cases and `--clean-only` for the independent clean check. The harness uses synthetic source pixels, Windows OCR and FaceDetector, the installed CPU llama.cpp/Gemma engine on a private loopback port, and a temporary Shield policy store. It exercises the production editor and custom-preview dispatcher in process. It never confirms an authorized send. Stored evidence consists of synthetic PNGs, SHA-256 digests, per-region scores, contextual replies and approval states.
