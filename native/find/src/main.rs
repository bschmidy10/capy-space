use capy_find::{scan, Manifest};
use std::io::{self, BufWriter, Read, Write};

const MAX_INPUT: u64 = 1024 * 1024;

fn run() -> io::Result<()> {
    if std::env::args_os().len() != 1 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "expected stdin manifest"));
    }
    let mut bytes = Vec::new();
    io::stdin().lock().take(MAX_INPUT + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_INPUT {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "manifest size limit"));
    }
    let manifest: Manifest = serde_json::from_slice(&bytes)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid manifest"))?;
    let batch = scan(&manifest, || Ok(()))?;
    let mut out = BufWriter::new(io::stdout().lock());
    serde_json::to_writer(&mut out, &batch)?;
    out.write_all(b"\n")?;
    out.flush()
}

fn main() {
    if let Err(error) = run() {
        // Filesystem errors and invalid inputs can contain private names.
        eprintln!("Capy Find scan failed ({:?}).", error.kind());
        std::process::exit(1);
    }
}
