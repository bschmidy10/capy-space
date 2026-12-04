use capy_model::{stream_example, Example, ARTIFACT, MODEL};
use serde_json::{json, Value};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
use std::thread;
use std::time::{Duration, Instant};

struct Request {
    first_line: String,
    body: Vec<u8>,
}

fn receive(socket: &TcpStream) -> Request {
    let mut r = BufReader::new(socket);
    let mut first_line = String::new();
    r.read_line(&mut first_line).unwrap();
    let mut len = 0;
    loop {
        let mut line = String::new();
        assert!(r.read_line(&mut line).unwrap() > 0);
        if line == "\r\n" { break; }
        if let Some(value) = line.strip_prefix("Content-Length: ") {
            len = value.trim().parse().unwrap();
        }
    }
    assert!(len <= 256 * 1024);
    let mut body = vec![0; len];
    r.read_exact(&mut body).unwrap();
    Request { first_line, body }
}

fn server(n: usize, reply: impl Fn(usize, &mut TcpStream) + Send + 'static)
    -> (u16, thread::JoinHandle<Vec<Request>>)
{
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let port = listener.local_addr().unwrap().port();
    listener.set_nonblocking(true).unwrap();
    let worker = thread::spawn(move || {
        let mut captured = Vec::new();
        for i in 0..n {
            let until = Instant::now() + Duration::from_secs(5);
            let mut socket = loop {
                match listener.accept() {
                    Ok((s, addr)) => { assert!(addr.ip().is_loopback()); break s; }
                    Err(err) if err.kind() == io::ErrorKind::WouldBlock && Instant::now() < until =>
                        thread::sleep(Duration::from_millis(2)),
                    Err(err) => panic!("fixture did not receive expected connection: {err}"),
                }
            };
            // Windows can inherit the listener's nonblocking mode on accept.
            socket.set_nonblocking(false).unwrap();
            socket.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
            socket.set_write_timeout(Some(Duration::from_secs(3))).unwrap();
            captured.push(receive(&socket));
            reply(i, &mut socket);
        }
        captured
    });
    (port, worker)
}

fn fixed(mime: &str, data: &[u8]) -> Vec<u8> {
    let mut bytes = format!("HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {}\r\n\r\n", data.len()).into_bytes();
    bytes.extend_from_slice(data);
    bytes
}

fn models(id: &str) -> Vec<u8> {
    fixed("application/json; charset=utf-8", json!({"data":[{"id":id}]}).to_string().as_bytes())
}

fn event(model: &str, text: &str) -> String {
    let packet = json!({"model":model, "choices":[{"index":0,"delta":{"content":text}}]});
    format!("data: {packet}\n\n")
}

fn exchange(example: Example, replies: Vec<Vec<u8>>) -> (io::Result<()>, String, Vec<Request>) {
    let (port, worker) = server(replies.len(), move |i, socket| { let _ = socket.write_all(&replies[i]); });
    let mut output = String::new();
    let result = stream_example(port, example, || false, |s| { output.push_str(s); Ok(()) });
    (result, output, worker.join().unwrap())
}

#[test]
fn sentence_stream_handles_chunked_utf8_multiline_and_private_fields() {
    let mut data = format!("\u{feff}:keepalive\r\n\r\ndata: {{\"model\":\"{ARTIFACT}\",\r\ndata: \"choices\":[{{\"delta\":{{\"reasoning_content\":\"hidden\"}}}}]}}\r\n\r\n");
    data.push_str(&event(MODEL, "Alder • 🌱"));
    data.push_str("data: [DONE]\r\r");
    data.push_str(&event(MODEL, "ignored after end"));
    let mut chunked = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec();
    for &b in data.as_bytes() {
        chunked.extend_from_slice(b"1;test=yes\r\n");
        chunked.push(b);
        chunked.extend_from_slice(b"\r\n");
    }
    chunked.extend_from_slice(b"0\r\nFixture: done\r\n\r\n");
    let (result, answer, requests) = exchange(Example::Sentence, vec![models(ARTIFACT), chunked]);
    result.unwrap();
    assert_eq!(answer, "Alder • 🌱");
    assert_eq!(requests[0].first_line, "GET /v1/models HTTP/1.1\r\n");
    assert_eq!(requests[1].first_line, "POST /v1/chat/completions HTTP/1.1\r\n");
    let body: Value = serde_json::from_slice(&requests[1].body).unwrap();
    assert_eq!(body["model"], MODEL);
    assert_eq!(body["stream"], true);
    assert_eq!(body["messages"][0]["content"], "Repeat this sentence exactly: The blue canoe is ready for the clipboard test.");
}

#[test]
fn picture_is_a_bounded_embedded_png_and_close_framing_works() {
    let mut response = b"HTTP/1.0 200 OK\r\nContent-Type: text/event-stream\r\n\r\n".to_vec();
    response.extend_from_slice(event(ARTIFACT, "green").as_bytes());
    response.extend_from_slice(b"data: [DONE]\n\n");
    let (result, answer, captured) = exchange(Example::Picture, vec![models(MODEL), response]);
    result.unwrap();
    assert_eq!(answer, "green");
    let body: Value = serde_json::from_slice(&captured[1].body).unwrap();
    let parts = body["messages"][0]["content"].as_array().unwrap();
    assert_eq!(parts.len(), 2);
    assert_eq!(parts[0]["type"], "text");
    let question = parts[0]["text"].as_str().unwrap();
    assert!(question.contains("objects") && question.contains("colors") && question.contains("slope"));
    assert_eq!(parts[1]["type"], "image_url");
    assert!(parts[1]["image_url"]["url"].as_str().unwrap().starts_with("data:image/png;base64,iVBORw0KGgo"));
}

#[test]
fn redirects_unexpected_models_and_bad_framing_prevent_post() {
    for reply in [
        models("some-other-model"),
        b"HTTP/1.1 307 Temporary Redirect\r\nLocation: /other\r\n\r\n".to_vec(),
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 9999999\r\n\r\n".to_vec(),
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec(),
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\nZ\r\n".to_vec(),
    ] {
        let (result, text, captured) = exchange(Example::Sentence, vec![reply]);
        assert!(result.is_err());
        assert!(text.is_empty());
        assert_eq!(captured.len(), 1);
    }
}

#[test]
fn rejects_corrupt_partial_or_unidentified_events() {
    for (data, expected_output) in [
        (event("wrong", "other model"), ""),
        ("data: {\"choices\":[{\"delta\":{\"content\":\"no model\"}}]}\n\n".into(), ""),
        ("data: {bad}\n\ndata: [DONE]\n\n".into(), ""),
        (format!("data: {}\n\n", "x".repeat(33_000)), ""),
        (event(MODEL, "partial"), "partial"),
        ("data: [DONE]\n\n".into(), ""),
    ] {
        let (result, text, _) = exchange(Example::Sentence, vec![models(MODEL), fixed("text/event-stream", data.as_bytes())]);
        assert!(result.is_err());
        assert_eq!(text, expected_output);
    }
    let mut broken = event(MODEL, "good").into_bytes();
    broken.extend_from_slice(b"data: \xff\n\ndata: [DONE]\n\n");
    let (result, text, _) = exchange(Example::Sentence, vec![models(MODEL), fixed("text/event-stream", &broken)]);
    assert!(result.is_err());
    assert_eq!(text, "good");
}

#[test]
fn cancellation_interrupts_a_silent_stream_and_closes_its_socket() {
    let cancel = Arc::new(AtomicBool::new(false));
    let signal = Arc::clone(&cancel);
    let (port, worker) = server(2, move |i, s| {
        if i == 0 { s.write_all(&models(MODEL)).unwrap(); return; }
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n").unwrap();
        thread::sleep(Duration::from_millis(120));
        signal.store(true, Ordering::Release);
        let mut byte = [0; 1];
        match s.read(&mut byte) {
            Ok(0) => {}
            Err(e) if e.kind() == io::ErrorKind::ConnectionReset => {}
            other => panic!("client did not close cancelled connection: {other:?}"),
        }
    });
    let result = stream_example(port, Example::Picture, || cancel.load(Ordering::Acquire), |_| panic!("unexpected answer"));
    assert_eq!(result.unwrap_err().kind(), io::ErrorKind::ConnectionAborted);
    worker.join().unwrap();
}

#[test]
fn sink_cancellation_discards_other_deltas_already_in_same_read() {
    let data = event(MODEL, "first") + &event(MODEL, "second") + "data: [DONE]\n\n";
    let (port, worker) = server(2, move |i, s| {
        let response = if i == 0 { models(MODEL) } else { fixed("text/event-stream", data.as_bytes()) };
        s.write_all(&response).unwrap();
    });
    let cancel = AtomicBool::new(false);
    let mut output = String::new();
    let result = stream_example(port, Example::Sentence, || cancel.load(Ordering::Relaxed), |s| {
        output.push_str(s);
        cancel.store(true, Ordering::Relaxed);
        Ok(())
    });
    assert_eq!(result.unwrap_err().kind(), io::ErrorKind::ConnectionAborted);
    assert_eq!(output, "first");
    worker.join().unwrap();
}

#[test]
fn cli_flushes_first_delta_before_the_server_sends_done() {
    let (ack, wait) = std::sync::mpsc::channel();
    let (port, worker) = server(2, move |i, peer| {
        if i == 0 {
            peer.write_all(&models(MODEL)).unwrap();
            return;
        }
        peer.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n").unwrap();
        peer.write_all(event(ARTIFACT, "First\n").as_bytes()).unwrap();
        wait.recv_timeout(Duration::from_secs(3)).expect("first delta should already be visible");
        peer.write_all(event(ARTIFACT, "Second").as_bytes()).unwrap();
        peer.write_all(b"data: [DONE]\n\n").unwrap();
    });
    let mut child = std::process::Command::new(env!("CARGO_BIN_EXE_capy-model"))
        .args(["pair", "--port", &port.to_string()]).stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped()).spawn().unwrap();
    let mut stdout = BufReader::new(child.stdout.take().unwrap());
    let mut first = String::new();
    stdout.read_line(&mut first).unwrap();
    assert_eq!(first.trim_end(), "First");
    ack.send(()).unwrap();
    let mut tail = String::new();
    stdout.read_to_string(&mut tail).unwrap();
    assert_eq!(tail.trim_end(), "Second");
    let result = child.wait_with_output().unwrap();
    assert!(result.status.success());
    assert!(result.stderr.is_empty());
    let requests = worker.join().unwrap();
    let payload: Value = serde_json::from_slice(&requests[1].body).unwrap();
    let parts = payload["messages"][0]["content"].as_array().unwrap();
    assert!(parts[0]["text"].as_str().unwrap().contains("The blue canoe is ready for the clipboard test."));
    assert!(parts[1]["image_url"]["url"].as_str().unwrap().starts_with("data:image/png;base64,"));
}

#[test]
fn cli_matches_the_profile_cache_artifact_in_discovery_and_completion() {
    let home = if cfg!(windows) { "C:/Fixture Profiles/Model User" } else { "/fixture/model-user" };
    let relative = format!(".cache/geniex/models/local/capy-chat-vl/{ARTIFACT}");
    let full = format!("{home}/{relative}");
    let native = full.replace('/', "\\");
    let other_profile = format!("{home}-other/{relative}");
    let other_directory = format!("{home}/downloads/{ARTIFACT}");
    let traversed = format!("{home}/unused/../{relative}");
    for (listed, completion, allowed) in [
        (native.as_str(), Some(full.as_str()), true),
        (full.as_str(), Some(native.as_str()), true),
        (full.as_str(), Some(MODEL), true),
        (relative.as_str(), Some(relative.as_str()), true),
        (other_profile.as_str(), None, false),
        (other_directory.as_str(), None, false),
        (traversed.as_str(), None, false),
        (MODEL, Some(other_directory.as_str()), false),
    ] {
        let mut replies = vec![models(listed)];
        if let Some(id) = completion {
            let stream = event(id, "fixture answer") + "data: [DONE]\n\n";
            replies.push(fixed("text/event-stream", stream.as_bytes()));
        }
        let (port, worker) = server(replies.len(), move |i, peer| {
            peer.write_all(&replies[i]).unwrap();
        });
        let result = std::process::Command::new(env!("CARGO_BIN_EXE_capy-model"))
            .args(["pair", "--port", &port.to_string()])
            .env(if cfg!(windows) { "USERPROFILE" } else { "HOME" }, home)
            .output().unwrap();
        assert_eq!(result.status.success(), allowed, "unexpected result for fixture ID {listed}");
        let requests = worker.join().unwrap();
        if completion.is_some() {
            let body: Value = serde_json::from_slice(&requests[1].body).unwrap();
            assert_eq!(body["model"], MODEL);
        }
        assert_eq!(String::from_utf8(result.stdout).unwrap().trim(), if allowed { "fixture answer" } else { "" });
    }
}

#[test]
fn cli_only_accepts_fixed_examples_and_numeric_ports() {
    let cli = env!("CARGO_BIN_EXE_capy-model");
    for args in [vec!["arbitrary-prompt"], vec!["picture", "--url", "https://fixture.invalid"],
                 vec!["sentence", "--port", "localhost"], vec!["picture", "--file", "example.png"]] {
        assert_eq!(std::process::Command::new(cli).args(args).output().unwrap().status.code(), Some(2));
    }
    assert_eq!(std::process::Command::new(cli).args(["sentence", "--cancel-after-ms", "0"])
               .output().unwrap().status.code(), Some(130));
}
