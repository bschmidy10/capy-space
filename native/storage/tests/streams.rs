#![cfg(windows)]
use capy_storage::backup::{self, ArchiveReader, ArchiveWriter, Counts, MAX_SEALED_RECORD};
use serde_json::json;
use std::io::{self, Cursor, Read, Write};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};

const PHRASE: &str = "fixture only archive stream";

// One pending chunk. Neither the producer nor the verifier can spool the whole fixture in RAM.
struct Producer(SyncSender<Vec<u8>>);

impl Write for Producer {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        let n = data.len().min(256 * 1024);
        self.0.send(data[..n].to_vec()).map_err(|_| io::ErrorKind::BrokenPipe)?;
        Ok(n)
    }
    fn flush(&mut self) -> io::Result<()> { Ok(()) }
}

struct Consumer {
    queue: Receiver<Vec<u8>>,
    chunk: Cursor<Vec<u8>>,
}

impl Read for Consumer {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if out.is_empty() { return Ok(0); }
        loop {
            let n = self.chunk.read(out)?;
            if n != 0 { return Ok(n); }
            match self.queue.recv() {
                Ok(chunk) => self.chunk = Cursor::new(chunk),
                Err(_) => return Ok(0),
            }
        }
    }
}

#[test]
fn authenticates_272_mib_through_a_bounded_pipe() {
    const RECORDS: u64 = 17;
    const BYTES: usize = 16 * 1024 * 1024;
    let (tx, rx) = sync_channel(1);
    let worker = std::thread::spawn(move || {
        let counts = Counts { snapshots: 0, meetings: RECORDS };
        let mut writer = ArchiveWriter::new(Producer(tx), PHRASE, counts).unwrap();
        writer.push(json!({"type":"config"}), &[b"{}"]).unwrap();
        let mut payload = vec![0xa3; BYTES];
        for i in 0..RECORDS {
            payload[0] = i as u8;
            payload[BYTES - 1] = !i as u8;
            writer.push(json!({"type":"meeting","name":format!("fixture-{i}.mtg")}), &[&payload]).unwrap();
        }
        writer.finish().unwrap();
    });
    let input = Consumer { queue: rx, chunk: Cursor::default() };
    let mut reader = ArchiveReader::new(input, PHRASE).unwrap();
    assert!(reader.next_staged().unwrap().unwrap().ends_with(b"{}"));
    for i in 0..RECORDS {
        let raw = reader.next_staged().unwrap().unwrap();
        let n = u32::from_le_bytes(raw[..4].try_into().unwrap()) as usize;
        let (metadata, payload) = raw[4..].split_at(n);
        assert_eq!(serde_json::from_slice::<serde_json::Value>(metadata).unwrap()["name"], format!("fixture-{i}.mtg"));
        assert_eq!((payload.len(), payload[0], payload[BYTES - 1]), (BYTES, i as u8, !i as u8));
        assert!(payload[1..BYTES - 1].iter().all(|&byte| byte == 0xa3));
    }
    assert!(reader.next_staged().unwrap().is_none());
    worker.join().unwrap();
}

#[test]
fn interrupted_output_invalid_lengths_and_missing_manifest_cannot_finish() {
    // Succeed through the preamble, then inject a short write in a record.
    struct Sink<'a> { bytes: &'a mut Vec<u8>, left: usize }
    impl Write for Sink<'_> {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            if self.left == 0 { return Err(io::ErrorKind::WriteZero.into()); }
            let n = self.left.min(buf.len());
            self.bytes.extend_from_slice(&buf[..n]);
            self.left -= n;
            Ok(n)
        }
        fn flush(&mut self) -> io::Result<()> { Ok(()) }
    }
    let mut bytes = Vec::new();
    let sink = Sink { bytes: &mut bytes, left: 8192 };
    let mut writer = ArchiveWriter::new(sink, PHRASE, Counts { snapshots: 0, meetings: 1 }).unwrap();
    writer.push(json!({"type":"config"}), &[b"{}"]).unwrap();
    assert!(writer.push(json!({"type":"meeting","name":"fixture.mtg"}), &[&[0; 8192]]).is_err());
    assert!(writer.finish().is_err());
    drop(writer);
    let mut reader = ArchiveReader::new(bytes.as_slice(), PHRASE).unwrap();
    assert!(reader.next_staged().unwrap().is_some());
    assert!(reader.next_staged().is_err());
    assert!(reader.next_staged().is_err());

    let mut bytes = Vec::new();
    let mut writer = ArchiveWriter::new(&mut bytes, PHRASE, Counts::default()).unwrap();
    assert!(writer.finish().is_err()); // Required settings record was never written.
    drop(writer);
    bytes.extend_from_slice(&u32::MAX.to_le_bytes());
    assert!(backup::validate_backup(bytes.as_slice(), PHRASE).is_err());
}

#[test]
fn oversized_combined_frame_is_rejected_before_copying_or_publishing() {
    let part = vec![0; MAX_SEALED_RECORD / 3];
    let mut output = Vec::new();
    let mut writer = ArchiveWriter::new(&mut output, PHRASE, Counts { snapshots: 1, meetings: 0 }).unwrap();
    writer.push(json!({"type":"config"}), &[b"{}"]).unwrap();
    let frame = json!({"type":"frame","path":"day/fixture","ts":1.25});
    assert!(writer.push(frame, &[&part, &part, &part]).is_err());
    assert!(writer.finish().is_err());
    drop(writer);
    assert!(backup::validate_backup(output.as_slice(), PHRASE).is_err());
}

