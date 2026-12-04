use super::*;
use serde_json::{json, Value};

fn fixture_header() -> Value {
    json!({
        "v": 1, "app": "MyRecall", "cipher": "AES-256-GCM",
        "kdf": {"alg": "PBKDF2-HMAC-SHA256", "iter": ITERATIONS, "salt": "00112233445566778899aabbccddeeff"},
        "counts": {"snapshots": 1, "meetings": 0}
    })
}

fn framed(data: &[u8]) -> Vec<u8> {
    let mut bytes = (data.len() as u32).to_le_bytes().to_vec();
    bytes.extend_from_slice(data);
    bytes
}

fn parse_header(value: &Value) -> io::Result<(Counts, [u8; 16])> {
    let mut bytes = b"MRBAK001".to_vec();
    bytes.extend(framed(&serde_json::to_vec(value).unwrap()));
    header(&mut bytes.as_slice())
}

#[test]
fn header_pins_cipher_kdf_salt_and_bounds_before_crypto() {
    let base = fixture_header();
    let (counts, salt) = parse_header(&base).unwrap();
    assert_eq!(counts.snapshots, 1);
    assert_eq!((salt[0], salt[15]), (0, 255));
    for (path, bad) in [
        ("/kdf/iter", json!(100)), ("/kdf/salt", json!("z".repeat(32))),
        ("/cipher", json!("AES-CBC")), ("/v", json!(true)),
        ("/counts/snapshots", json!(true)), ("/counts/meetings", json!(-1)),
        ("/counts/snapshots", json!(u64::MAX)),
    ] {
        let mut value = base.clone();
        *value.pointer_mut(path).unwrap() = bad;
        assert!(parse_header(&value).is_err(), "{path}");
    }
    let mut huge = b"MRBAK001".to_vec();
    huge.extend(u32::MAX.to_le_bytes());
    assert!(header(&mut huge.as_slice()).is_err());
}

#[test]
fn envelope_rejects_truncation_bad_arity_and_mismatched_sizes() {
    for n in 0..4 {
        assert!(envelope(&[0; 4][..n]).is_err());
    }
    for meta in [
        json!({"type":"config", "sizes":[1]}), json!({"type":"config", "sizes":[]}),
        json!({"type":"meeting", "name":"f.mtg", "sizes":[-1]}),
        json!({"type":"end", "records":2, "sizes":[0]}),
        json!({"type":"unrecognized", "sizes":[]}),
        json!({"type":"frame", "ts":0, "path":"ok", "sizes":[u64::MAX,1,0]}),
    ] {
        assert!(envelope(&framed(&serde_json::to_vec(&meta).unwrap())).is_err());
    }
    let mut extra = framed(br#"{"type":"config","sizes":[0]}"#);
    extra.push(1);
    assert!(envelope(&extra).is_err());
}

#[test]
fn record_paths_and_settings_are_validated_without_accessing_any_files() {
    for path in ["", "../item", "/outside", "a/../b", "C:relative", r"\\host\dir",
                 "a/nul.txt", "a/COM¹.any", "a/dir.", "a/file:stream", "a/CON .ext", "a\0b"] {
        let metadata = json!({"type":"frame", "sizes":[0,0,0], "ts":0.5, "path":path});
        let encoded = framed(&serde_json::to_vec(&metadata).unwrap());
        let (meta, bytes) = envelope(&encoded).unwrap();
        assert!(decode(meta, bytes).is_err(), "{path:?}");
    }
    for name in [r"a\file.mtg", "../f.mtg", "bad.txt", "LPT1.mtg"] {
        let meta = Metadata::Meeting { name: name.into(), sizes: [0] };
        assert!(decode(meta, &[]).is_err());
    }
    for data in [b"[".as_slice(), b"[]", b"null", b"{\"x\":1} trailing"] {
        assert!(decode(Metadata::Config { sizes: [data.len()] }, data).is_err());
    }
    assert!(decode(Metadata::Config { sizes: [0] }, &[]).is_ok());
}

