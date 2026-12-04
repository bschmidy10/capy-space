//! MRBAK001 encrypted archive streams and fully verified in-memory reads.
use crate::os::Gcm;
use serde::Deserialize;
use std::io::{self, Read, Write};

pub const ITERATIONS: u64 = 600_000;
pub const MAX_SEALED_RECORD: usize = 128 * 1024 * 1024;
pub const MAX_RETAINED_PLAINTEXT: usize = 256 * 1024 * 1024;
const MAX_HEADER: usize = 65_536;
pub(crate) const MAX_METADATA: usize = 8 * 1024 * 1024;
const MAX_CONFIG: usize = 4 * 1024 * 1024;
const CHECK: &[u8] = b"MyRecall backup passphrase check";

#[derive(Deserialize, Debug, Default, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Counts {
    pub snapshots: u64,
    pub meetings: u64,
}

pub struct VerifiedBackup {
    pub counts: Counts,
    pub records: Vec<Record>,
}

pub enum Record {
    /// Original JSON bytes. Settings are never applied by this crate.
    Config(Vec<u8>),
    Frame(Frame),
    Meeting { name: String, data: Vec<u8> },
}

pub struct Frame {
    pub ts: f64,
    pub app: Option<String>,
    pub title: Option<String>,
    pub path: String,
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub text: Option<String>,
    pub image: Vec<u8>,
    pub thumbnail: Vec<u8>,
    pub embedding: Vec<u8>,
}

#[derive(Deserialize)]
struct Header {
    app: String,
    v: u32,
    kdf: Kdf,
    cipher: String,
    counts: Counts,
}

#[derive(Deserialize)]
struct Kdf {
    alg: String,
    iter: u64,
    salt: String,
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn read_u32(reader: &mut impl Read) -> io::Result<usize> {
    let mut bytes = [0; 4];
    reader.read_exact(&mut bytes)?;
    Ok(u32::from_le_bytes(bytes) as usize)
}

// Read incrementally so a truncated input cannot force allocation of its declared length.
fn exact_bytes(reader: &mut impl Read, len: usize) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    reader.take(len as u64).read_to_end(&mut data)?;
    if data.len() != len {
        return Err(invalid("incomplete backup"));
    }
    Ok(data)
}

fn header(reader: &mut impl Read) -> io::Result<(Counts, [u8; 16])> {
    let mut magic = [0; 8];
    reader.read_exact(&mut magic)?;
    if &magic != b"MRBAK001" {
        return Err(invalid("unsupported backup signature"));
    }
    let len = read_u32(reader)?;
    if !(1..=MAX_HEADER).contains(&len) {
        return Err(invalid("invalid header length"));
    }
    parse_header(&exact_bytes(reader, len)?)
}

fn parse_header(raw: &[u8]) -> io::Result<(Counts, [u8; 16])> {
    if raw.is_empty() || raw.len() > MAX_HEADER {
        return Err(invalid("invalid header length"));
    }
    let header: Header = serde_json::from_slice(raw)
        .map_err(|_| invalid("invalid backup header"))?;
    if header.app != "MyRecall" || header.v != 1 || header.cipher != "AES-256-GCM"
        || header.kdf.alg != "PBKDF2-HMAC-SHA256" || header.kdf.iter != ITERATIONS
    {
        return Err(invalid("unsupported backup parameters"));
    }
    if header.counts.snapshots.checked_add(header.counts.meetings).and_then(|n| n.checked_add(2)).is_none() {
        return Err(invalid("too many records"));
    }
    let hex = header.kdf.salt.as_bytes();
    if hex.len() != 32 || !hex.iter().all(u8::is_ascii_hexdigit) {
        return Err(invalid("invalid salt"));
    }
    let mut salt = [0; 16];
    for (i, byte) in salt.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&header.kdf.salt[i * 2..i * 2 + 2], 16)
            .map_err(|_| invalid("invalid salt"))?;
    }
    Ok((header.counts, salt))
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Metadata {
    Config { sizes: [usize; 1] },
    Frame {
        sizes: [usize; 3], ts: f64, app: Option<String>, title: Option<String>,
        path: String, width: Option<u32>, height: Option<u32>, text: Option<String>,
    },
    Meeting { sizes: [usize; 1], name: String },
    End { sizes: [usize; 0], records: u64 },
}

// Validate Windows names on every host without resolving or accessing any paths.
fn safe_component(value: &str) -> bool {
    if value.is_empty() || value.ends_with(['.', ' '])
        || value.chars().any(|c| c < ' ' || r#"<>:"/\|?*"#.contains(c))
    {
        return false;
    }
    let device = value.split('.').next().unwrap_or("").trim_end_matches(' ').to_ascii_uppercase();
    if matches!(device.as_str(), "CON" | "AUX" | "NUL" | "PRN" | "CONIN$" | "CONOUT$" | "CLOCK$") {
        return false;
    }
    let numbered = device.strip_prefix("COM").or_else(|| device.strip_prefix("LPT"));
    !matches!(numbered, Some("1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"))
}

fn envelope(raw: &[u8]) -> io::Result<(Metadata, &[u8])> {
    let mut rest = raw;
    let len = read_u32(&mut rest)?;
    if len > MAX_METADATA || len > rest.len() {
        return Err(invalid("invalid metadata length"));
    }
    let (json, payload) = rest.split_at(len);
    let meta: Metadata = serde_json::from_slice(json).map_err(|_| invalid("invalid record metadata"))?;
    let sizes: &[usize] = match &meta {
        Metadata::Config { sizes } | Metadata::Meeting { sizes, .. } => sizes,
        Metadata::Frame { sizes, .. } => sizes,
        Metadata::End { sizes, .. } => sizes,
    };
    if sizes.iter().try_fold(0usize, |sum, n| sum.checked_add(*n)) != Some(payload.len()) {
        return Err(invalid("record sizes do not match payload"));
    }
    Ok((meta, payload))
}

fn validate_fields(meta: &Metadata, payload: &[u8]) -> io::Result<()> {
    match meta {
        Metadata::Config { .. } if !payload.is_empty() => {
            if payload.len() > MAX_CONFIG || serde_json::from_slice::<serde_json::Map<String, serde_json::Value>>(payload).is_err() {
                return Err(invalid("invalid settings object"));
            }
        }
        Metadata::Frame { ts, path, .. } if !ts.is_finite() || !path.split(['/', '\\']).all(safe_component) => {
            return Err(invalid("invalid frame metadata"));
        }
        Metadata::Meeting { name, .. } if !safe_component(name) || !name.ends_with(".mtg") => {
            return Err(invalid("invalid meeting name"));
        }
        _ => {}
    }
    Ok(())
}

fn decode(meta: Metadata, payload: &[u8]) -> io::Result<Record> {
    validate_fields(&meta, payload)?;
    match meta {
        Metadata::Config { .. } => {
            let json = if payload.is_empty() { &b"{}"[..] } else { payload };
            Ok(Record::Config(json.to_vec()))
        }
        Metadata::Frame { sizes, ts, app, title, path, width, height, text } => {
            let (image, rest) = payload.split_at(sizes[0]);
            let (thumbnail, embedding) = rest.split_at(sizes[1]);
            Ok(Record::Frame(Frame {
                ts, app, title, path, width, height, text,
                image: image.to_vec(), thumbnail: thumbnail.to_vec(), embedding: embedding.to_vec(),
            }))
        }
        Metadata::Meeting { name, .. } => {
            Ok(Record::Meeting { name, data: payload.to_vec() })
        }
        Metadata::End { .. } => Err(invalid("unexpected end record")),
    }
}

#[derive(Default)]
struct Manifest {
    declared: Counts,
    actual: Counts,
    has_config: bool,
    index: u64,
}

impl Manifest {
    fn new(declared: Counts) -> io::Result<Self> {
        declared.snapshots.checked_add(declared.meetings).and_then(|n| n.checked_add(2))
            .ok_or_else(|| invalid("manifest record count overflows"))?;
        Ok(Self { declared, index: 1, ..Self::default() })
    }

    fn accept(&mut self, meta: &Metadata, payload: &[u8]) -> io::Result<()> {
        validate_fields(meta, payload)?;
        match meta {
            Metadata::Config { .. } if !self.has_config => self.has_config = true,
            Metadata::Frame { .. } if self.actual.snapshots < self.declared.snapshots => self.actual.snapshots += 1,
            Metadata::Meeting { .. } if self.actual.meetings < self.declared.meetings => self.actual.meetings += 1,
            _ => return Err(invalid("record does not match manifest")),
        }
        self.index += 1;
        Ok(())
    }

    fn complete(&self) -> io::Result<()> {
        if self.has_config && self.actual == self.declared {
            Ok(())
        } else {
            Err(invalid("incomplete backup manifest"))
        }
    }
}

#[derive(PartialEq)]
enum State { Active, Failed, Complete }

/// Incremental MRBAK001 reader. Each returned record has a verified GCM tag.
/// Stage records privately. Only Ok(None) authorizes publishing the complete archive.
pub struct ArchiveReader<R> {
    input: R,
    key: Gcm,
    manifest: Manifest,
    state: State,
}

fn open_record(input: &mut impl Read, key: &Gcm, index: u64, maximum: usize) -> io::Result<Vec<u8>> {
    let n = read_u32(input)?;
    if !(28..=maximum).contains(&n) {
        return Err(invalid("invalid sealed record length"));
    }
    key.open(exact_bytes(input, n)?, index)
}

impl<R: Read> ArchiveReader<R> {
    pub fn new(mut input: R, passphrase: &str) -> io::Result<Self> {
        let parameters = header(&mut input)?;
        Self::from_parameters(input, passphrase, parameters)
    }

    /// The caller consumed the signature, length and these exact header bytes from this stream.
    #[cfg(windows)]
    pub(crate) fn after_header(input: R, passphrase: &str, raw: &[u8]) -> io::Result<Self> {
        Self::from_parameters(input, passphrase, parse_header(raw)?)
    }

    fn from_parameters(mut input: R, passphrase: &str, (counts, salt): (Counts, [u8; 16])) -> io::Result<Self> {
        let manifest = Manifest::new(counts)?;
        let key = Gcm::derive(passphrase, &salt)?;
        if open_record(&mut input, &key, 0, CHECK.len() + 28)? != CHECK {
            return Err(invalid("invalid backup passphrase check"));
        }
        Ok(Self { input, key, manifest, state: State::Active })
    }

    pub fn next_staged(&mut self) -> io::Result<Option<Vec<u8>>> {
        match self.state {
            State::Complete => return Ok(None),
            State::Failed => return Err(invalid("backup reader failed")),
            State::Active => self.state = State::Failed,
        }
        let raw = open_record(&mut self.input, &self.key, self.manifest.index, MAX_SEALED_RECORD)?;
        let (meta, payload) = envelope(&raw)?;
        if let Metadata::End { records, .. } = meta {
            if records != self.manifest.index {
                return Err(invalid("invalid terminal index"));
            }
            self.manifest.complete()?;
            let mut trailing = [0];
            match self.input.read_exact(&mut trailing) {
                Err(err) if err.kind() == io::ErrorKind::UnexpectedEof => (),
                Err(err) => return Err(err),
                Ok(()) => return Err(invalid("trailing backup data")),
            }
            self.state = State::Complete;
            return Ok(None);
        }
        self.manifest.accept(&meta, payload)?;
        self.state = State::Active;
        Ok(Some(raw))
    }
}

/// Write only to a caller-owned partial destination. Drop never writes an end marker.
/// Publish the partial destination only after finish succeeds and the grant is still valid.
pub struct ArchiveWriter<W> {
    output: W,
    key: Gcm,
    manifest: Manifest,
    state: State,
}

fn write_block(output: &mut impl Write, bytes: &[u8]) -> io::Result<()> {
    let n = u32::try_from(bytes.len()).map_err(|_| invalid("backup block too large"))?;
    output.write_all(&n.to_le_bytes())?;
    output.write_all(bytes)
}

fn pack(mut meta: serde_json::Value, blobs: &[&[u8]]) -> io::Result<Vec<u8>> {
    let fields = meta.as_object_mut().ok_or_else(|| invalid("invalid record metadata"))?;
    if blobs.len() > 3 || fields.contains_key("sizes") {
        return Err(invalid("invalid record blobs"));
    }
    fields.insert("sizes".into(), blobs.iter().map(|b| serde_json::Value::from(b.len())).collect());
    let json = serde_json::to_vec(&meta).map_err(|_| invalid("invalid record metadata"))?;
    let size = blobs.iter().try_fold(4 + json.len(), |n, b| n.checked_add(b.len()));
    let size = size.filter(|n| *n <= MAX_SEALED_RECORD - 28 && json.len() <= MAX_METADATA)
        .ok_or_else(|| invalid("record too large"))?;
    let mut data = Vec::with_capacity(size);
    write_block(&mut data, &json)?;
    for blob in blobs { data.extend_from_slice(blob); }
    Ok(data)
}

impl<W: Write> ArchiveWriter<W> {
    pub fn new(mut output: W, passphrase: &str, counts: Counts) -> io::Result<Self> {
        if passphrase.chars().count() < 8 {
            return Err(invalid("passphrase must have at least eight characters"));
        }
        let manifest = Manifest::new(counts)?;
        let salt: [u8; 16] = crate::os::random_bytes()?;
        let key = Gcm::derive(passphrase, &salt)?;
        let created = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
            .map_err(|_| invalid("invalid system time"))?.as_secs_f64();
        let header = serde_json::json!({
            "app": "MyRecall", "v": 1, "created": created, "cipher": "AES-256-GCM",
            "kdf": {"alg": "PBKDF2-HMAC-SHA256", "iter": ITERATIONS,
                    "salt": salt.iter().map(|b| format!("{b:02x}")).collect::<String>()},
            "counts": {"snapshots": manifest.declared.snapshots, "meetings": manifest.declared.meetings}
        });
        output.write_all(b"MRBAK001")?;
        write_block(&mut output, &serde_json::to_vec(&header)?)?;
        write_block(&mut output, &key.seal(CHECK, 0)?)?;
        Ok(Self { output, key, manifest, state: State::Active })
    }

    fn begin(&mut self) -> io::Result<()> {
        if self.state != State::Active {
            return Err(invalid("backup writer is closed or failed"));
        }
        self.state = State::Failed;
        Ok(())
    }

    pub fn push(&mut self, metadata: serde_json::Value, blobs: &[&[u8]]) -> io::Result<()> {
        self.begin()?;
        let raw = pack(metadata, blobs)?;
        let (meta, payload) = envelope(&raw)?;
        let index = self.manifest.index;
        self.manifest.accept(&meta, payload)?;
        write_block(&mut self.output, &self.key.seal(&raw, index)?)?;
        self.state = State::Active;
        Ok(())
    }

    pub fn finish(&mut self) -> io::Result<()> {
        self.begin()?;
        self.manifest.complete()?;
        let index = self.manifest.index;
        let end = pack(serde_json::json!({"type":"end", "records":index}), &[])?;
        write_block(&mut self.output, &self.key.seal(&end, index)?)?;
        self.output.flush()?;
        self.state = State::Complete;
        Ok(())
    }
}

/// Authenticate one record at a time without retaining prior records or trusting header counts for allocation.
pub fn validate_backup(source: impl Read, passphrase: &str) -> io::Result<Counts> {
    let mut reader = ArchiveReader::new(source, passphrase)?;
    while reader.next_staged()?.is_some() {}
    Ok(reader.manifest.actual)
}

/// Convenience API for small archives. Large restores use ArchiveReader with private staging.
pub fn read_backup(source: impl Read, passphrase: &str) -> io::Result<VerifiedBackup> {
    let mut reader = ArchiveReader::new(source, passphrase)?;
    let mut records = Vec::new();
    let mut remaining = MAX_RETAINED_PLAINTEXT;
    while let Some(raw) = reader.next_staged()? {
        remaining = remaining.checked_sub(raw.len()).ok_or_else(|| invalid("in-memory backup limit exceeded"))?;
        let (meta, payload) = envelope(&raw)?;
        records.push(decode(meta, payload)?);
    }
    Ok(VerifiedBackup { counts: reader.manifest.actual, records })
}


#[cfg(test)]
#[path = "format_tests.rs"]
mod format_tests;
