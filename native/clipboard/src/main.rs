//! Differential driver. Reads supplied fixture bytes only. No clipboard, paths, or DB access.
use capy_clipboard::{retention::{self, Row}, storage_digest, Kind, MAX_PNG, MAX_TEXT};
use std::io::{self, Read};

fn bounded_stdin(limit: usize) -> Result<Vec<u8>, ()> {
    let mut data = Vec::new();
    io::stdin().lock().take(limit as u64 + 1).read_to_end(&mut data).map_err(|_| ())?;
    if data.len() > limit { return Err(()); }
    Ok(data)
}

fn digest(name: &str) -> Result<(), ()> {
    let kind = match name {
        "text" => Kind::Text, "rich" => Kind::Rich, "files" => Kind::Files, "image" => Kind::Image,
        _ => return Err(()),
    };
    let input = bounded_stdin(4 + MAX_TEXT * 4 + MAX_PNG)?;
    let len = u32::from_be_bytes(input.get(..4).ok_or(())?.try_into().map_err(|_| ())?) as usize;
    let body = &input[4..];
    let text = std::str::from_utf8(body.get(..len).ok_or(())?).map_err(|_| ())?;
    let hash = storage_digest(kind, text, &body[len..]).ok_or(())?;
    for byte in hash { print!("{byte:02x}"); }
    println!();
    Ok(())
}

fn rows() -> Result<Vec<Row>, ()> {
    fn flag(s: &str) -> Result<bool, ()> { match s { "0" => Ok(false), "1" => Ok(true), _ => Err(()) } }
    let input = bounded_stdin(8 * 1024 * 1024)?;
    let text = std::str::from_utf8(&input).map_err(|_| ())?;
    text.lines().map(|line| {
        let mut cols = line.split('\t');
        let mut next = || cols.next().ok_or(());
        let row = Row {
            id: next()?.parse().map_err(|_| ())?,
            ts: next()?.parse().map_err(|_| ())?,
            pinned: flag(next()?)?,
            legacy: flag(next()?)?,
            cost: next()?.parse().map_err(|_| ())?,
            protected_bytes: next()?.parse().map_err(|_| ())?,
        };
        if cols.next().is_some() { return Err(()); }
        Ok(row)
    }).collect()
}

fn run() -> Result<(), ()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let ids = match args.as_slice() {
        [op, kind] if op == "digest" => return digest(kind),
        [op, n, b] if op == "prune" => {
            retention::prune(&rows()?, n.parse().map_err(|_| ())?, b.parse().map_err(|_| ())?).map_err(|_| ())?
        }
        [op, ts] if op == "expire" => retention::expire(&rows()?, ts.parse().map_err(|_| ())?).map_err(|_| ())?,
        _ => return Err(()),
    };
    for id in ids { println!("{id}"); }
    Ok(())
}

fn main() {
    if run().is_err() {
        eprintln!("Invalid fixture. Expected digest KIND, prune COUNT BYTES, or expire CUTOFF.");
        std::process::exit(2);
    }
}
