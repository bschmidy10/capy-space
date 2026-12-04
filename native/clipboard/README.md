# capy-clipboard

The Windows capture handler calls `clipstore.record`, which loads `bin/capy_clipboard.dll` through `app/nativeclipboard.py`. The DLL prepares the stored label and original content digest and drives deduplication, metadata refresh, protected-payload insertion and rolling retention inside the caller’s write transaction. Clip expiry, delete by canonical or legacy ID, and both clear modes use the same fixed SQL definitions. A missing DLL selects the Python implementation at process start. An incompatible DLL or failed mutation propagates an error.

- `formats::Sinks::delivery` resolves the watcher’s legacy and independent image opt-ins and companion-text route. Re-evaluate the selected routes before each delivery.
- `formats::preferred` applies effective text, media, and image consent, source history/exclusion markers, Explorer file-list priority, and the Python image preference order. The host supplies metadata for one publication.
- `formats::capture` reads Unicode text and ANSI/wide DROPFILES through a size-limited callback. Bind `current` to the actual foreground, owner, clipboard sequence and current consent. Bind `permitted` to the production sensitive-content screen for the entire string. Deny on screening failure. The function checks companion text before reading file data and checks access again before returning. Non-ASCII ANSI decoding uses the Windows active code page. Outside Windows this case returns an error.
- `Clip::storage_text` yields basenames for files. Encrypt the separate `payload()` before storing it. `storage_digest` uses the existing Python framing and streams the exact original unencrypted payload. For an existing record, hash its original bytes before any JSON reserialization.
- `Clip::from_entry` revalidates the result of Python `clipstore.entry` for supported kinds. `Clip::restore` prepares four privacy DWORDs followed by Windows format blocks. The Win32 publisher must recheck the current grant after acquiring the clipboard, publish the markers first, and roll back partial writes.
- `storage::prepare` constructs the bounded database record from vetted capture output. It omits titles on all media, strips file paths from indexed text, and preserves the input payload bytes for encryption and deduplication. Rich and image inputs must have passed their existing codec first.
- `retention::{row_cost,prune,expire}` take a consistent metadata snapshot. Pass the stored lookup string and the protected payload length. For Python interop, read the rows and apply deletions inside the same `BEGIN IMMEDIATE` transaction under `clipprivacy.writer`. Call its yielded checkpoint hook when any rows were deleted so the existing FTS and deferred WAL cleanup run. Age expiry counts unpinned legacy rows. Rolling limits exclude legacy and pinned rows.

Rich HTML sanitization, image decode/re-encoding, clipboard observation, sink dispatch, Unicode search folding, SQLite/FTS secure deletion, WAL checkpoints, and encryption remain host responsibilities. `Error::NeedsCodec` means delegate the same publication to the existing protected decoder. Do not reinterpret it as plain text. UNC server and share names with invalid path characters are rejected conservatively. Finite timestamps are required for retention.

## Transaction and privacy boundaries

Python’s sqlite3 connection and Windows system SQLite can be different engine versions. The DLL calls a synchronous executor on the connection holding `BEGIN IMMEDIATE`. It cannot open a second writer or commit past the caller. `writer::record_in_transaction` and `remove_in_transaction` provide the same operations on a Rust-owned `capy-db` transaction. They require secure deletion and return the cleanup decision to the owner. `clipprivacy.writer` owns FTS compaction, restoring secure-delete mode, commit or rollback, and deferred WAL truncation in the installed Python path.

Stored media uses the original payload bytes and the existing history DPAPI profile. Recopying an identical image keeps its ID and ciphertext. File display text contains only basenames; raw file-list JSON remains part of the digest and protected payload. Existing text embeddings, aliases, pin keys, legacy exemptions, and SQLite FTS triggers continue to apply.

## Writer qualification

Run `venv/Scripts/python.exe -I -B native/clipboard/tests/bridge.py candidate` after a release build. Use `staged` to exercise the installed selection. Both exercise the capture handler, including real history-profile DPAPI on synthetic inputs, concurrent deduplication, aliases, rollback, authenticated manager routes with a fake OS clipboard writer, and physical marker erasure in a disposable WAL database.

Run `venv/Scripts/python.exe -I -B native/clipboard/tests/benchmark.py` to compare the release artifact to the stage in place. The [ARM64 measurements](tests/writer-benchmark-arm64.json) include hashes, operation counts, medians, and p95 values. Each profile uses six disposable databases seeded with 256 records. Under-budget writes avoid the window sort. A write over budget pays for the aggregate check followed by the full window query. The staged profile used Python at the time of this measurement.

## Native manager writes

The installed hub accepts three explicit, authenticated POSTs. Pin and unpin take `{"pinned":true}` or `{"pinned":false}`. Delete takes an empty JSON object. Clear requires the exact string `"DELETE"` in `confirm`; `keep_pinned:true` retains pinned rows, and omission clears the entire clipboard history. Query parameters, duplicate or extra fields, and non-boolean pin options are rejected. These commands require the hub mutation header and the installation’s original grant.

Rust locks the database for writing before resolving a canonical or migrated ID. Pin keys and order survive repeat requests, and unpin applies the existing rolling limits. The manager checks the installed cleanup triggers in the same transaction, enables secure deletion, and compacts FTS delete keys without changing its compatibility mode. It obtains the current grant again immediately before COMMIT. A changed grant rolls back the clip, alias, payload and FTS changes. A single manager writer is admitted at a time.

After a committed command the native writer attempts an immediate WAL truncation. An active SQLite reader may hold its previous snapshot; the response then includes `X-Capy-Clipboard-Cleanup: deferred`. The next successful explicit manager command retries, including a repeated pin. The Python manager routes share the pin/delete/clear storage helpers and recheck their original grant after compaction and before committing.

Run `venv/Scripts/python.exe -I -B native/clipboard/tests/installed_clips_writes.py` against a release build. The test copies the executable into disposable profiles, including a database migrated from the original schema. Copy, transformed-result publication, skip-next and AI actions still belong to the application's clipboard publisher, watcher and inference handlers.

## Native hub reads

The Windows hub registers authenticated GETs for `/api/clips/manager`, `/api/clips/<id>/image`, and `/api/clips`. The reader opens the fixed installation database read-only through `capy-db`. It pins the database and existing SQLite sidecars, rejects reparse points and multiply linked files, and holds one read snapshot. All bytes come from that database. Image decryption uses the existing history DPAPI entropy.

Manager responses contain `items` and `more`. They preserve the stored IDs, pin keys, alias resolution, Python Unicode 14 NFKC/casefold, literal wildcard handling, and the pinned/exact/fuzzy order. Limits are 200 items and offset 10,000. Each list bounds the total selected text to 16 MiB. The application capture watcher owns live listener status; this native reader omits that optional field. The legacy text list returns up to 60 recent records or 30 FTS keyword matches. Vector-assisted ranking remains in the Python legacy search endpoint.

The hub admits four clipboard reads, including at most one image. A protected envelope is limited to 32 MiB plus 64 KiB overhead. A decrypted PNG must have an IHDR with the existing clipboard dimension and pixel limits and be at most 32 MiB. The original encoded bytes are returned. The grant is validated before reading, before and after decryption, before publication, and at every 64 KiB body chunk. A stream interrupted after headers returns a truncated body with the original content length.

Run `venv/Scripts/python.exe -I -B native/clipboard/tests/installed_clips_http.py` after building `capy-hub` and `capy-clipboard` in release mode. It copies the executable into each disposable profile, seeds encrypted synthetic records, starts the executable with `--installed` and a system-only PATH, and uses numeric loopback. Fixtures verify exact manager and PNG responses, old IDs, malformed/oversized requests, lock denial, hard-link denial, single-image admission and grant closure during a database wait and during streaming. On a device where Windows reports that Hello is unavailable, the protected-profile test reports a skip.

## Offline fixtures

Run `cargo test --manifest-path native/Cargo.toml --locked --offline -p capy-clipboard` from the project root. After a package build, run `python -B native/clipboard/tests/differential.py native/target/debug/capy-clipboard.exe` to compare with production Python on synthetic values and an in-memory database.

The CLI reads fixture data from stdin. `digest KIND` takes a 4-byte big-endian UTF-8 text length, the stored text bytes and the remaining raw payload. It prints the lowercase SHA-256 digest. `prune COUNT BYTES` and `expire CUTOFF` take tab-separated rows with ID, timestamp, pinned (0/1), legacy (0/1), row cost and protected payload length. They print the IDs to delete, one per line.
