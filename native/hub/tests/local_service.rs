use std::{
    io::{BufRead, BufReader, Read, Write},
    net::{Ipv4Addr, TcpStream},
    process::{Child, Command, Stdio},
    time::Duration,
};

struct Hub(Child);
impl Drop for Hub {
    fn drop(&mut self) { let _ = self.0.kill(); let _ = self.0.wait(); }
}

fn request(port: u16, method: &str, path: &str, host: &str, headers: &str, body: &str) -> Vec<u8> {
    let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).unwrap();
    stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    write!(stream, "{method} {path} HTTP/1.1\r\nHost: {host}\r\n{headers}Content-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len()).unwrap();
    let mut bytes = Vec::new();
    stream.read_to_end(&mut bytes).unwrap();
    bytes
}

#[test]
fn native_process_serves_real_app_assets_and_rejects_unapproved_origins() {
    let token="disposable_native_session_token_1234567890";
    let mut hub=Hub(Command::new(env!("CARGO_BIN_EXE_capy-hub")).args(["--port","0"])
        .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap());
    writeln!(hub.0.stdin.take().unwrap(),"{token}").unwrap();
    let mut ready=String::new();
    BufReader::new(hub.0.stdout.take().unwrap()).read_line(&mut ready).unwrap();
    let port=serde_json::from_str::<serde_json::Value>(&ready).unwrap()["port"].as_u64().unwrap() as u16;
    let host=format!("127.0.0.1:{port}");
    let cookie=format!("Cookie: capy_native_{port}={token}\r\n");
    let route=format!("/?%74={token}&view=home");
    let reply=request(port,"GET",&route,&host,"","");
    assert!(reply.starts_with(b"HTTP/1.1 303"));
    let text=String::from_utf8(reply).unwrap().to_lowercase();
    assert!(text.contains("location: /?view=home\r\n"));
    assert!(text.contains("httponly; samesite=strict; path=/"));
    assert!(request(port,"GET","/hub.js",&host,"","").starts_with(b"HTTP/1.1 403"));
    let reply=request(port,"GET","/hub.js",&host,&cookie,"");
    assert!(reply.starts_with(b"HTTP/1.1 200"));
    assert!(reply.ends_with(include_bytes!("../../../app/web/hub.js")));
    assert!(request(port,"GET","/","untrusted.invalid",&cookie,"").starts_with(b"HTTP/1.1 403"));
    assert!(request(port,"GET","/api/lock/status",&host,&cookie,"").ends_with(br#"{"locked":true}"#));
    assert!(request(port,"GET","/api/native/status",&host,&cookie,"").starts_with(b"HTTP/1.1 200"));
    assert!(request(port,"GET","/../data/token.txt",&host,&cookie,"").starts_with(b"HTTP/1.1 404"));
    assert!(request(port,"POST","/api/shutdown",&host,&cookie,"{}").starts_with(b"HTTP/1.1 403"));
    let headers=format!("{cookie}X-MyRecall: 1\r\n");
    let foreign=format!("{headers}Origin: https://untrusted.invalid\r\n");
    assert!(request(port,"POST","/api/shutdown",&host,&foreign,"{}").starts_with(b"HTTP/1.1 403"));
    assert!(request(port,"POST","/api/shutdown",&host,&headers,"{}").starts_with(b"HTTP/1.1 200"));
    assert!(hub.0.wait().unwrap().success());
}
