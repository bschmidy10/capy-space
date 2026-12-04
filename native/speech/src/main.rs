//! One utterance. stdin: 16 kHz mono PCM16-LE; stdout: UTF-8, only after successful end-of-stream.
use std::{io::{self, Read, Write}, process::ExitCode, sync::mpsc, thread, time::Duration};

#[cfg(windows)]
mod desktop;
#[cfg(windows)]
mod identity;

const MAX_PCM: usize = 60 * 16_000 * 2;
const MAX_TEXT: usize = 16_384;

#[derive(Debug, PartialEq)]
enum Failure { Failed, Unavailable }

fn read_pcm(reader: impl Read) -> Result<Vec<u8>, Failure> {
    let mut pcm = Vec::new();
    reader.take(MAX_PCM as u64 + 1).read_to_end(&mut pcm).map_err(|_| Failure::Failed)?;
    if pcm.is_empty() || pcm.len() > MAX_PCM || pcm.len() % 2 != 0 {
        return Err(Failure::Failed);
    }
    Ok(pcm)
}

fn append_phrase(output: &mut String, phrase: &str) -> Result<(), Failure> {
    let phrase = phrase.trim();
    if phrase.is_empty() { return Ok(()); }
    if output.len() + usize::from(!output.is_empty()) + phrase.len() > MAX_TEXT {
        return Err(Failure::Failed);
    }
    if !output.is_empty() { output.push(' '); }
    output.push_str(phrase);
    Ok(())
}

#[derive(Clone, Copy, PartialEq)]
enum Mode { Dictate, Wake, WakePcm }

#[cfg(windows)]
fn run(mode: Mode) -> Result<(), Failure> {
    if mode == Mode::Wake {
        // An open supervisor pipe is the live opt-in. EOF or any subsequent byte
        // cancels even when the recognizer or audio driver is blocked.
        let mut start = [0; 7];
        io::stdin().read_exact(&mut start).map_err(|_| Failure::Failed)?;
        if &start != b"LISTEN\n" { return Err(Failure::Failed); }
        thread::spawn(|| {
            let _ = io::stdin().read(&mut [0]);
            std::process::exit(0);
        });
    }
    let engine = identity::Inbox::open()?;
    let session = desktop::Session::open(&engine)?;
    if mode == Mode::Wake { return session.listen(None, io::stdout().lock()); }
    let pcm = read_pcm(io::stdin().lock())?;
    if mode == Mode::WakePcm { return session.listen(Some(&pcm), io::stdout().lock()); }
    let text = session.recognize(&pcm)?;
    io::stdout().lock().write_all(text.as_bytes()).map_err(|_| Failure::Failed)
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let mode = match args.next().as_deref().and_then(|s| s.to_str()) {
        None if std::env::args_os().len() == 1 => Mode::Dictate,
        Some("--wake") => Mode::Wake,
        Some("--wake-pcm") => Mode::WakePcm,
        _ => return ExitCode::FAILURE,
    };
    if args.next().is_some() { return ExitCode::FAILURE; }
    // Covers COM, blocked input and blocked output even if the supervising process exits.
    let (finish, done) = mpsc::channel();
    let timer = thread::spawn(move || {
        if mode != Mode::Wake && matches!(done.recv_timeout(Duration::from_secs(70)), Err(mpsc::RecvTimeoutError::Timeout)) {
            std::process::exit(1);
        }
    });
    #[cfg(windows)]
    let result = run(mode);
    #[cfg(not(windows))]
    let result = Err(Failure::Unavailable);
    let _ = finish.send(());
    let _ = timer.join();
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(Failure::Unavailable) => ExitCode::from(2),
        Err(Failure::Failed) => ExitCode::FAILURE,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_pcm_alignment_and_duration() {
        for count in [0, 1, MAX_PCM + 1, MAX_PCM + 2] {
            assert_eq!(read_pcm(vec![0; count].as_slice()), Err(Failure::Failed));
        }
        assert_eq!(read_pcm(vec![0; MAX_PCM].as_slice()).unwrap().len(), MAX_PCM);
    }

    #[test]
    fn bounds_utf8_before_appending() {
        let mut out = String::new();
        append_phrase(&mut out, "  sun ").unwrap();
        append_phrase(&mut out, "").unwrap();
        append_phrase(&mut out, "blue").unwrap();
        assert_eq!(out, "sun blue");
        assert_eq!(append_phrase(&mut out, &"é".repeat(MAX_TEXT / 2)), Err(Failure::Failed));
        assert_eq!(out, "sun blue");
    }
}
