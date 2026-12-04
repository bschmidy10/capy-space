use capy_model::{stream_example, Example, DEFAULT_PORT};
use std::io::{self, Write};
use std::process::ExitCode;
use std::time::{Duration, Instant};

const HELP: &str = "capy-model <sentence|picture|pair> [--port PORT] [--cancel-after-ms MS]\n\
Streams a built-in synthetic example from the existing GenieX listener on 127.0.0.1 (default port 18181).\n\
Ctrl+C closes the connection. --cancel-after-ms also cancels an idle stream. No service is launched.";

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let first = args.next();
    if matches!(first.as_deref().and_then(|s| s.to_str()), Some("--help" | "-h")) {
        println!("{HELP}");
        return ExitCode::SUCCESS;
    }
    let usage = || { eprintln!("{HELP}"); ExitCode::from(2) };
    let example = match first.as_deref().and_then(|s| s.to_str()) {
        Some("sentence" | "text") => Example::Sentence,
        Some("picture" | "image") => Example::Picture,
        Some("pair") => Example::Pair,
        _ => return usage(),
    };
    let mut port = None;
    let mut cancel_after = None;
    while let Some(key) = args.next() {
        let Some(value) = args.next() else { return usage(); };
        let Some(value) = value.to_str() else { return usage(); };
        match key.to_str() {
            Some("--port") if port.is_none() => match value.parse::<u16>() {
                Ok(n) if n > 0 => port = Some(n),
                _ => return usage(),
            },
            Some("--cancel-after-ms") if cancel_after.is_none() => match value.parse::<u64>() {
                Ok(n) if n <= 90_000 => cancel_after = Some(Duration::from_millis(n)),
                _ => return usage(),
            },
            _ => return usage(),
        }
    }
    let started = Instant::now();
    let cancelled = || cancel_after.is_some_and(|duration| started.elapsed() >= duration);
    let mut stdout = io::stdout().lock();
    let result = stream_example(port.unwrap_or(DEFAULT_PORT), example, cancelled, |delta| {
        let safe: String = delta.chars().filter(|c| !c.is_control() || matches!(c, '\n' | '\t')).collect();
        stdout.write_all(safe.as_bytes())?;
        stdout.flush()
    });
    match result {
        Ok(()) => match writeln!(stdout) { Ok(()) => ExitCode::SUCCESS, Err(_) => ExitCode::FAILURE },
        Err(_) if cancelled() => { eprintln!("Cancelled."); ExitCode::from(130) }
        Err(error) => { eprintln!("Inference failed: {error}"); ExitCode::FAILURE }
    }
}
