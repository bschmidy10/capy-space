# Capy Find metadata scanner

`capy-find` scans one explicit local Windows directory. It reads filenames and filesystem metadata. The command reads one UTF-8 JSON object from stdin, writes one completed batch to stdout, and exits. An error produces a nonzero exit and a generic error on stderr. Treat truncated stdout as a failed scan.

## Request

~~~json
{
  "version": 1,
  "root": "C:\\Fixture\\Library",
  "data_dir": "C:\\Fixture\\CapyData",
  "excluded_paths": ["C:\\Fixture\\Library\\Private"],
  "excluded_dir_names": ["Confidential"]
}
~~~

The caller supplies the actual application data directory and its current additional exclusions as long local paths or exact directory names. Empty exclusion arrays are explicit. Ancestors of the chosen root also undergo the built-in directory policy. The scanner rejects UNC, mapped network, device, traversal and alternate-stream paths, hidden/system/offline/cloud-only items, reparse points and excluded directories. Each directory is opened without following its final reparse point and checked against its normalized long path. The scan holds its ancestor handles against write/delete sharing while enumerating. Descendant files contribute directory-entry metadata only.

This version requires the canonical component spelling of existing roots and traversed directories. The library's `scan(&manifest, check)` accepts a cancellation/grant callback. The standalone CLI has no settings, session or implicit default roots.

## Capy Find integration

Apply and Refresh load the optional `bin/capy_find.dll` from the installation. Build it as `native/target/release/capy_find.dll`. The `capy-find.exe` build artifact is the standalone manifest tool. Only the DLL is needed by the dispatcher. A trusted service context may set `find_scan_backend` to `python` or `native` for qualification. The default is `auto`. Incremental watch notifications use Python.

On a new root, the default dispatcher samples up to 64 authorized rows using its existing walker. It continues that walk for small samples or samples with fewer than 48 files. For a known single root with 256 or more indexed entries it goes straight to the DLL. Absent DLLs retain the Python implementation. The native path requires the original live session grant and the supported fileindex exclusion mask and expression.

The synchronous C entry point `capy_find_batches_v1` accepts two length-delimited UTF-8 paths, the attribute mask and three callbacks for authorization, permitted directories and row batches. Rust holds directory handles and checks the actual attributes before and after opening a directory. Python applies its name and application-data exclusions to directories before descent, checks ambiguous leaf names before staging them, and generates Unicode search keys. Each callback borrows its buffer only until it returns. Row batches hold up to 512 entries and flush at 256 KiB of relative names. Cancellation is polled between filesystem operations and on each batch.

The worker stages metadata in a connection-local memory table under a per-root savepoint. An incomplete native walk rolls back its rows before a complete Python retry under the same grant. One transaction publishes all affected roots, FTS rows and index status. Immediately before commit the worker re-pins native roots, compares their filesystem identities and checks the original grant and exclusion policy. The existing connection owns commit and rollback.

## Full and incremental publication

The response has `version`, `root`, `replace`, `entries`, `skipped` and `inaccessible`. Each key of `entries` is an absolute path. Its value has `kind` (`file` or `folder`), `size` (bytes or null for a folder), `mtime` (Unix seconds) and `filetime` (integer Windows last-write ticks). The host converts the integer ticks to the exact Python timestamp used by attachment verification. A full batch replaces the selected root. Adding `"changed":["old.txt","moved/new.txt"]` limits the standalone scan to those relative names and refreshes their immediate parents' metadata. For a rename, supply both names. Overlapping scopes are collapsed. A deleted item has a replacement scope and no row.

Publish in one transaction. Remove missing entries in each replacement scope, including its descendants, and upsert returned rows by path, preserving surviving IDs. Keep parent rows as upserts only. The qualification uses Capy's actual entries/FTS schema and Python case folding for name, path and extension keys. A changed grant, root or policy requires a new full scan. A missing/inaccessible ancestor of a change also requires a full scan. Discard batches that fail validation, policy checks or limits.

Input is capped at 1 MiB, 256 changed paths, 256 extra paths and 256 extra directory names. A scan caps output at 500,000 rows and 64 MiB of path data. It bounds traversal depth and work and fails the batch at a limit. The host still owns SQLite, watch/overflow handling, semantic search and signing IDs.

## Reproduce on Windows

Run these PowerShell commands from the repository root with the installed toolchain:

~~~powershell
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
$env:CARGO_TARGET_AARCH64_PC_WINDOWS_GNULLVM_LINKER = 'rust-lld'
cargo test --manifest-path native/Cargo.toml --locked --offline -p capy-find
cargo build --manifest-path native/Cargo.toml --locked --offline --release -p capy-find
venv\Scripts\python.exe -B qualification/rust_find_compare.py --binary native/target/release/capy-find.exe --fixture-parent "$env:SystemRoot\Temp" --files 10240 --runs 5
~~~

The comparison creates a disposable tree and times the regular Apply and Refresh workers through SQLite commit in rotating Python, forced-native and automatic order. It also times the standalone walkers. Add `--unicode-names` for Unicode-heavy paths or `--per-directory 1` for a directory-heavy tree. Checks cover exact stored fields, stable IDs, rename/delete, Unicode search and attachment signing, junction and application-data exclusions, superseding Apply, incomplete scans, root replacement, and revocation after staging or immediately before commit. Timings use a synthetic grant.
