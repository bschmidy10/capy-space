#![cfg(windows)]

use capy_model::{stream_private, ChatMessage, ChatPart, PrivateEngine, Role, ARTIFACT, MODEL};
use serde_json::{json, Value};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, TcpListener};
use std::os::windows::io::AsHandle;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

// Spawn another copy of this test executable so GetExtendedTcpTable sees the
// real accepted peer in a different, held process. No private app/store is opened.
#[test]
fn engine_stub() {
    let Ok(mode) = std::env::var("CAPY_MODEL_TEST_SERVER_MODE") else { return; };
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    listener.set_nonblocking(true).unwrap();
    println!("FIXTURE_PORT={}", listener.local_addr().unwrap().port());
    io::stdout().flush().unwrap();
    let until = Instant::now() + Duration::from_secs(5);
    let mut peer = loop {
        match listener.accept() {
            Ok((s, _)) => break s,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock && Instant::now() < until =>
                std::thread::sleep(Duration::from_millis(3)),
            other => panic!("expected fixture connection: {other:?}"),
        }
    };
    peer.set_nonblocking(false).unwrap();
    peer.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
    if mode == "no-bytes" {
        let mut buf = [0; 1];
        match peer.read(&mut buf) {
            Ok(0) => {}
            Err(e) if e.kind() == io::ErrorKind::ConnectionReset => {}
            other => panic!("unattested peer received data or was not closed: {other:?}"),
        }
        return;
    }
    let mut r = BufReader::new(&peer);
    let mut line = String::new();
    r.read_line(&mut line).unwrap();
    assert_eq!(line, "POST /v1/chat/completions HTTP/1.1\r\n");
    let mut length = 0;
    loop {
        line.clear();
        assert!(r.read_line(&mut line).unwrap() > 0);
        if line == "\r\n" { break; }
        if let Some(n) = line.strip_prefix("Content-Length: ") { length = n.trim().parse().unwrap(); }
    }
    assert!(length < 64_000);
    let mut body = vec![0; length];
    r.read_exact(&mut body).unwrap();
    let request: Value = serde_json::from_slice(&body).unwrap();
    assert_eq!(request["model"], MODEL);
    assert_eq!(request["messages"][0]["content"], "Synthetic request.");
    let mut data = String::new();
    for delta in ["One", " two"] {
        let packet = json!({"model":ARTIFACT, "choices":[{"delta":{"content":delta}}]});
        data.push_str(&format!("data: {packet}\n\n"));
    }
    data.push_str("data: [DONE]\n\n");
    write!(peer, "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\n\r\n{data}", data.len()).unwrap();
    peer.flush().unwrap();
    // PrivateEngine must stay alive through the final authorization fence.
    let _ = peer.read(&mut [0u8; 1]);
    std::thread::sleep(Duration::from_millis(80));
}

struct Fixture { process: Child, port: u16 }

impl Fixture {
    fn start(mode: &str) -> Self {
        let mut process = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "engine_stub", "--nocapture", "--test-threads=1"])
            .env("CAPY_MODEL_TEST_SERVER_MODE", mode)
            .stdin(Stdio::null()).stdout(Stdio::piped()).spawn().unwrap();
        let mut r = BufReader::new(process.stdout.take().unwrap());
        let port = loop {
            let mut line = String::new();
            assert!(r.read_line(&mut line).unwrap() > 0);
            if let Some((_, port)) = line.split_once("FIXTURE_PORT=") {
                break port.trim().parse::<u16>().unwrap();
            }
        };
        process.stdout = Some(r.into_inner());
        Self {process, port}
    }

    fn engine<'a>(&'a self, paths: &'a [PathBuf]) -> PrivateEngine<'a> {
        PrivateEngine { owner: self.process.as_handle(), pid: self.process.id(), port: self.port, installed_engines: paths }
    }

    fn finished(&mut self) {
        assert!(self.process.wait().unwrap().success());
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if self.process.try_wait().ok().flatten().is_none() {
            let _ = self.process.kill();
            let _ = self.process.wait();
        }
    }
}

fn send(engine: &PrivateEngine<'_>, grant: impl Fn() -> bool, emit: impl FnMut(&str) -> io::Result<()>) -> io::Result<()> {
    stream_private(engine, &[ChatMessage { role: Role::User, parts: &[ChatPart::Text("Synthetic request.")] }],
                   grant, || false, emit)
}

#[test]
fn attested_child_and_installed_path_receive_one_request() {
    let mut fixture = Fixture::start("answer");
    let paths = [std::env::current_exe().unwrap().canonicalize().unwrap()];
    let mut text = String::new();
    send(&fixture.engine(&paths), || true, |delta| { text.push_str(delta); Ok(()) }).unwrap();
    assert_eq!(text, "One two");
    fixture.finished();
}

#[test]
fn wrong_executable_or_other_pid_behind_listener_gets_zero_bytes() {
    let paths = [std::env::current_exe().unwrap()];
    let mut mismatch = Fixture::start("no-bytes");
    let wrong = [paths[0].with_file_name("different-synthetic-engine.exe")];
    assert_eq!(send(&mismatch.engine(&wrong), || true, |_| panic!("unexpected")).unwrap_err().kind(),
               io::ErrorKind::PermissionDenied);
    mismatch.finished();

    // Same executable at both endpoints; checking the path alone would pass.
    let owner = Fixture::start("unused");
    let mut unrelated = Fixture::start("no-bytes");
    let mut target = owner.engine(&paths);
    target.port = unrelated.port;
    assert_eq!(send(&target, || true, |_| panic!("unexpected")).unwrap_err().kind(), io::ErrorKind::PermissionDenied);
    unrelated.finished();
}

#[test]
fn replacing_the_original_grant_discards_buffered_deltas() {
    let mut fixture = Fixture::start("answer");
    let paths = [std::env::current_exe().unwrap()];
    let epoch = AtomicUsize::new(5);
    let mut text = String::new();
    let err = send(&fixture.engine(&paths), || epoch.load(Ordering::Acquire) == 5, |delta| {
        text.push_str(delta);
        epoch.store(6, Ordering::Release);
        Ok(())
    }).unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
    assert_eq!(text, "One");
    fixture.finished();
}

#[test]
fn revoked_grant_invalid_content_and_exited_owner_are_denied_before_dispatch() {
    let mut fixture = Fixture::start("unused");
    let paths = [std::env::current_exe().unwrap()];
    let engine = fixture.engine(&paths);
    assert_eq!(send(&engine, || false, |_| panic!("unexpected")).unwrap_err().kind(), io::ErrorKind::PermissionDenied);
    let long = "s".repeat(65_537);
    for part in [ChatPart::Text(&long), ChatPart::Png(b"https://example.invalid/image"), ChatPart::Jpeg(b"file:///x")] {
        let err = stream_private(&engine, &[ChatMessage {role: Role::User, parts: &[part]}],
                                 || true, || false, |_| panic!("unexpected")).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidInput);
    }
    fixture.process.kill().unwrap();
    fixture.process.wait().unwrap();
    assert_eq!(send(&fixture.engine(&paths), || true, |_| panic!("unexpected")).unwrap_err().kind(),
               io::ErrorKind::PermissionDenied);
}
