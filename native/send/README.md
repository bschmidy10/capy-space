# Capy Send validation

`capy-send` is a Rust library and a versioned C ABI. It never opens network sockets.

## Integrated checks

`app/capysend.py` calls `app/nativesend.py` for private numeric IPv4 and port validation, duplicate filename keys, comparison of TLS peer identities, and incremental receive length and SHA-256 verification. The filename first passes the host’s existing filename policy. The key uses the installed Python Unicode 14 NFC and case-fold semantics. A host with a different Unicode database keeps its own filename key implementation.

The bridge loads the absolute application-local `bin/capy_send.dll` with application-local and System32 dependency search. An absent DLL selects Python. An incompatible staged DLL or an unknown ABI response stops the operation. Each receive owns and releases its own verifier. The TLS handler supplies both fingerprints from negotiated client certificates and source addresses from the connected sockets. Session and file tokens still pass the Python authorization checks before the body is read.

Python now checks the monotonic deadline while holding the receive lock at upload authorization, block acceptance, and publication. An expired upload cannot keep itself alive before the expiry watcher runs.

## Rust host API

- `offer::parse_offer` takes a bounded UTF-8 JSON body. It rejects duplicate keys, repeated canonical filenames, bad digests and invalid sizes. Pass the host’s extra filename exclusions as its predicate. Existing HTTP framing, shielding, unlock checks, and certificate inspection belong to the host.
- Build `session::Peer` from the connected peer address and the leaf DER or its transport-observed SHA-256 fingerprint. The parser ignores the fingerprint field in offered JSON.
- Create `session::Session` with validated files, a host-generated unpredictable session ID, a private existing inbox, and the monotonic clock. Only explicit local consent should call `accept`. Supply independent CSPRNG tokens and a fresh `offer::InboxUsage` snapshot under the receive lock. Approval checks the 90-second window, count, byte budget, free-space reserve, and on-disk name conflicts.
- `begin` binds a file token to the accepted session and peer. `chunk` and `finish` check the 120-second receive deadline. The host must continue to check current unlock/Shield consent under its receive lock. A failed upload should be dropped. Its temporary file is removed and its lease released, allowing a retry. Distinct files can have simultaneous leases.
- `finish` verifies exact byte count and the optional SHA-256 before non-replacing publication. Windows uses same-directory `MoveFileW`. Other platforms use a same-directory hard link. The inbox and its parent must be trusted by the host. Closing the session revokes existing leases. Drop the upload objects to release their staged files promptly.

The full Rust session API is available for a future transport migration. The current Python handler still owns HTTP/TLS, transfer scheduling, quotas, consent UI, and final filesystem publication. Full parser parity for unusual encodings and JSON nesting beyond the Rust parser limit has not been qualified.

## Verification

Run from the project root:

```powershell
cargo test --manifest-path native/Cargo.toml --locked --offline -p capy-send
cargo build --manifest-path native/Cargo.toml --locked --offline -p capy-send
.\venv\Scripts\python.exe -I -B native/send/tests/bridge.py native/target/debug/capy_send.dll
```

The Python harness loads the build artifact directly. TLS fixtures use ephemeral identities, disposable inboxes, and 127.0.0.1. The harness checks that the native peer comparison actually sees both matching and changed leaves.

`tools/generate_unicode.py` regenerates the bundled normalization, case-fold and category data from the installed Python 3.11 Unicode 14 database using the standard library.
