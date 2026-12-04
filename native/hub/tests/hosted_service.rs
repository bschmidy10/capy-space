// (named hosted_service, not installed_service: Windows treats programs with "install" in their name as installers needing admin)
#![cfg(windows)]
use std::{
    fs, io::{Read, Write}, net::{Ipv4Addr, TcpListener, TcpStream}, path::PathBuf,
    process::{Child, Command, Stdio}, thread, time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
const TOKEN: &str = "fixture_installed_session_456789abcdef_1234";

struct Profile(PathBuf);
impl Profile {
    fn new(port: u16) -> Self {
        let id = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let root = std::env::temp_dir().join(format!("capy-installed-hub-{}-{id}",std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("data")).unwrap();
        fs::create_dir(root.join("bin")).unwrap();
        fs::copy(env!("CARGO_BIN_EXE_capy-hub"),root.join("bin/capy-hub.exe")).unwrap();
        fs::write(root.join("data/token.txt"),TOKEN).unwrap();
        fs::write(root.join("config.json"),format!(r#"{{"lock_with_hello":false,"web_port":{port}}}"#)).unwrap();
        Self(root)
    }
    fn launch(&self) -> Running {
        Running(Command::new(self.0.join("bin/capy-hub.exe")).arg("--installed")
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped()).spawn().unwrap())
    }
}
impl Drop for Profile { fn drop(&mut self){let _=fs::remove_dir_all(&self.0);} }
struct Running(Child);
impl Drop for Running { fn drop(&mut self){let _=self.0.kill(); let _=self.0.wait();} }
impl Running {
    fn wait_exit(&mut self) -> std::process::ExitStatus {
        let start=Instant::now();
        loop {
            if let Some(status)=self.0.try_wait().unwrap(){return status;}
            assert!(start.elapsed()<Duration::from_secs(10),"hub did not stop");
            thread::sleep(Duration::from_millis(15));
        }
    }
}
fn serve(port:u16,method:&str,path:&str,headers:&str,body:&str) -> (u16,String) {
    let mut s=TcpStream::connect((Ipv4Addr::LOCALHOST,port)).unwrap();
    s.set_read_timeout(Some(Duration::from_secs(6))).unwrap();
    write!(s,"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{headers}Connection: close\r\nContent-Length: {}\r\n\r\n{body}",body.len()).unwrap();
    let mut text=String::new(); s.read_to_string(&mut text).unwrap();
    let (head,body)=text.split_once("\r\n\r\n").unwrap();
    let length = head.split_whitespace().nth(1).unwrap().parse().unwrap();
    if head.lines().any(|line|line.eq_ignore_ascii_case("transfer-encoding: chunked")) {
        let mut chunks = body.as_bytes();
        let mut decoded = Vec::new();
        loop {
            let end=chunks.windows(2).position(|w|w==b"\r\n").unwrap();
            let size=usize::from_str_radix(std::str::from_utf8(&chunks[..end]).unwrap(),16).unwrap();
            if size==0 {break;}
            chunks=&chunks[end+2..];
            decoded.extend_from_slice(&chunks[..size]);
            assert_eq!(&chunks[size..size+2],b"\r\n");
            chunks=&chunks[size+2..];
        }
        return (length,String::from_utf8(decoded).unwrap());
    }
    (length,body.to_owned())
}
#[test]
fn fixed_profile_starts_without_python_and_cannot_displace_the_running_hub() {
    let listener=TcpListener::bind((Ipv4Addr::LOCALHOST,0)).unwrap();
    let port=listener.local_addr().unwrap().port();
    let profile=Profile::new(port);
    drop(listener);
    let mut hub=profile.launch();
    let start=Instant::now();
    while TcpStream::connect((Ipv4Addr::LOCALHOST,port)).is_err() {
        if let Some(status)=hub.0.try_wait().unwrap(){
            let mut error=String::new(); hub.0.stderr.take().unwrap().read_to_string(&mut error).unwrap();
            panic!("hub exited {status}: {error}");
        }
        assert!(start.elapsed()<Duration::from_secs(10));
        thread::sleep(Duration::from_millis(20));
    }
    let auth=format!("X-MyRecall-Token: {TOKEN}\r\n");
    let change=format!("{auth}X-MyRecall: 1\r\n");
    let post=|route,headers:&str,body:&str|serve(port,"POST",route,headers,body);
    assert_eq!(serve(port,"GET","/hub.js","","").0,403);
    assert_eq!(serve(port,"GET","/hub.js",&auth,"").0,200);
    assert!(serve(port,"GET","/api/native/status",&auth,"").1.contains(r#""mode":"installed""#));
    assert_eq!(serve(port,"GET","/api/lock/status",&auth,""),(200,r#"{"locked":false}"#.into()));
    assert_eq!(post("/api/unlock",&auth,"{}").0,403);
    assert_eq!(post("/api/unlock",&format!("{change}Origin: https://unrelated.invalid\r\n"),"{}").0,403);
    assert_eq!(post("/api/unlock",&change,r#"{"extra":1}"#).0,400);
    assert_eq!(post("/api/unlock",&change,"{}"),(200,r#"{"unlocked":true}"#.into()));
    let mut duplicate=profile.launch(); assert!(!duplicate.wait_exit().success());
    assert_eq!(post("/api/lock",&change,"{}"),(200,r#"{"locked":false}"#.into()));
    assert_eq!(post("/api/shutdown",&change,"{}").0,200);
    assert!(hub.wait_exit().success());
}
#[test]
fn invalid_protection_or_token_exits_before_starting_a_service() {
    let reservation=TcpListener::bind((Ipv4Addr::LOCALHOST,0)).unwrap();
    let profile=Profile::new(reservation.local_addr().unwrap().port());
    fs::write(profile.0.join("data/token.txt"),"bad").unwrap();
    let exe=profile.0.join("bin/capy-hub.exe");
    assert!(capy_hub::installed::BootProfile::from_executable(&exe).is_err());
    fs::write(profile.0.join("data/token.txt"),TOKEN).unwrap();
    fs::write(profile.0.join("config.json"),br#"{"lock_with_hello":"false"}"#).unwrap();
    assert!(capy_hub::installed::BootProfile::from_executable(&exe).is_err());
    assert!(capy_hub::installed::BootProfile::from_executable(&profile.0.join("capy-hub.exe")).is_err());
}
