use capy_platform::{Command, Error, Status, View};
use std::{env, process::ExitCode};

enum Operation { Status, Ready, Send(Command) }

fn parse(args: &[String]) -> Option<Operation> {
    match args {
        [] => Some(Operation::Status),
        [verb] => match verb.as_str() {
            "status" => Some(Operation::Status),
            "ready" => Some(Operation::Ready),
            "show" => Some(Operation::Send(Command::Show(View::Home))),
            "hide" => Some(Operation::Send(Command::Hide)),
            _ => None,
        },
        [verb, view] if verb == "show" => Some(Operation::Send(Command::Show(View::parse(view)?))),
        _ => None,
    }
}

fn run(op: Operation) -> Result<u8, Error> {
    if let Operation::Send(command) = op {
        capy_platform::send(command)?;
        println!(r#"{{"accepted":true}}"#);
        return Ok(0);
    }
    let (present, responsive, visible) = match capy_platform::status()? {
        Status::Absent => (false, false, None),
        Status::Host { responsive, visible } => (true, responsive, visible),
    };
    let visibility = match visible { Some(true) => "true", Some(false) => "false", None => "null" };
    println!(r#"{{"host_present":{present},"ipc_ready":{responsive},"visible":{visibility},"page_ready":null}}"#);
    Ok(if matches!(op, Operation::Ready) && !responsive { 1 } else { 0 })
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).map(|s| s.into_string()).collect::<Result<_, _>>().unwrap_or_else(|_| vec![String::new()]);
    let op = match parse(&args) {
        Some(op) => op,
        None => {
            eprintln!("Usage: capy-platform [status | ready | show [view] | hide]");
            return ExitCode::from(2);
        }
    };
    match run(op) {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            eprintln!(r#"{{"error":"{}"}}"#, error.code());
            ExitCode::from(3)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_is_read_only_and_extra_arguments_fail_closed() {
        assert!(matches!(parse(&[]), Some(Operation::Status)));
        for bad in [&["show", "files", "more"][..], &["hide", "anything"], &["ready", "0x1234"], &["prep"], &["quit"]] {
            let args: Vec<_> = bad.iter().map(|s| s.to_string()).collect();
            assert!(parse(&args).is_none());
        }
    }
}
