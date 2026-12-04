#![cfg(windows)]

use capy_storage::{backup::{self, Record}, dpapi::{self, Profile}};
use std::ffi::OsString;
use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

const SAMPLE: &[u8] = b"Capy DPAPI fixture\0\xff";
const PHRASE: &str = "synthetic café key 🔑";

// No real backup paths or passphrases are accepted by this helper.
fn fixture(mode: &str, input: &[u8]) -> Vec<u8> {
    let crate_root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let installed = crate_root.join("../../venv/Scripts/python.exe");
    let python = std::env::var_os("CAPY_FIXTURE_PYTHON").unwrap_or_else(|| {
        if installed.is_file() { installed.into_os_string() } else { OsString::from("python.exe") }
    });
    let mut child = Command::new(python)
        .args(["-I", "-B"])
        .arg(crate_root.join("tests/fixture.py"))
        .arg(mode)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn().expect("start fixture Python");
    child.stdin.take().unwrap().write_all(input).unwrap();
    let result = child.wait_with_output().unwrap();
    assert!(result.status.success(), "fixture {mode}: {}", String::from_utf8_lossy(&result.stderr));
    result.stdout
}

#[test]
fn dpapi_bidirectional_python_interop_and_entropy_isolation() {
    for (profile, name, other) in [
        (Profile::History, "history", Profile::MemoryAndSim),
        (Profile::MemoryAndSim, "memory", Profile::History),
    ] {
        let python_blob = fixture(&format!("protect-{name}"), &[]);
        assert_eq!(profile.unprotect(&python_blob).unwrap(), SAMPLE);
        assert!(other.unprotect(&python_blob).is_err());
        let rust_blob = profile.protect(SAMPLE).unwrap();
        assert_eq!(fixture(&format!("unprotect-{name}"), &rust_blob), b"ok");
    }
    let empty = dpapi::protect(b"").unwrap();
    assert_eq!(dpapi::unprotect(&empty).unwrap(), b"");
    assert!(dpapi::unprotect(&empty[..empty.len() / 2]).is_err());
}

#[test]
fn python_writer_round_trips_every_supported_payload() {
    let archive = fixture("archive", &[]);
    let result = backup::read_backup(&archive[..], PHRASE).unwrap();
    assert_eq!((result.counts.snapshots, result.counts.meetings), (1, 1));
    assert_eq!(result.counts, backup::validate_backup(&archive[..], PHRASE).unwrap());
    assert_eq!(result.records.len(), 3);
    let Record::Config(settings) = &result.records[0] else { panic!("config") };
    assert_eq!(settings, br#"{"theme":"fixture"}"#);
    let Record::Frame(frame) = &result.records[1] else { panic!("frame") };
    assert_eq!(frame.ts, 17.25);
    assert_eq!(frame.title, None);
    assert_eq!(frame.app.as_deref(), Some("Fixture.exe"));
    assert_eq!(frame.path, "2026-01-12/fixture01");
    assert_eq!((frame.width, frame.height), (Some(23), Some(19)));
    assert_eq!(frame.text.as_deref(), Some("fictitious café"));
    assert_eq!(frame.image, b"\xff\0screen fixture");
    assert_eq!(frame.thumbnail, b"thumb\x01");
    assert_eq!(frame.embedding, b"\x00\x01\x02\x03");
    let Record::Meeting { name, data } = &result.records[2] else { panic!("meeting") };
    assert_eq!(name, "fixture.mtg");
    assert_eq!(data, b"notes\0fixture");
}

fn frame_end(bytes: &[u8], start: usize) -> usize {
    start + 4 + u32::from_le_bytes(bytes[start..start + 4].try_into().unwrap()) as usize
}

#[test]
fn rejects_wrong_key_tampering_order_truncation_trailing_data_and_count_changes() {
    let original = fixture("archive", &[]);
    let rejects = |input: &[u8]| assert!(backup::read_backup(input, PHRASE).is_err());
    assert!(backup::read_backup(&original[..], "incorrect synthetic key").is_err());
    rejects(&original[..original.len() - 4]);
    let mut edited = original.clone();
    *edited.last_mut().unwrap() ^= 1;
    rejects(&edited);
    let mut trailing = original.clone();
    trailing.push(0);
    rejects(&trailing);
    let check = frame_end(&original, 8);
    let config = frame_end(&original, check);
    let frame = frame_end(&original, config);
    let meeting = frame_end(&original, frame);
    let mut reordered = original[..config].to_vec();
    reordered.extend_from_slice(&original[frame..meeting]);
    reordered.extend_from_slice(&original[config..frame]);
    reordered.extend_from_slice(&original[meeting..]);
    rejects(&reordered);
    let count = b"\"snapshots\": 1";
    let start = edited[..check].windows(count.len()).position(|part| part == count).unwrap();
    let mut false_count = original;
    false_count[start + count.len() - 1] = b'2';
    rejects(&false_count);
    rejects(&fixture("bad-end", &[]));
}

