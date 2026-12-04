use super::*;use serde_json::json;use std::{
    fs, io::{Read, Write},
    net::{Ipv4Addr, TcpListener, TcpStream},
    path::{Path, PathBuf},
    ptr::null,
    sync::{
        atomic::{AtomicUsize, Ordering},
        mpsc,
    },
    thread, time::{Duration, Instant},
};
use windows_sys::Win32::{
    Foundation::*, System::Threading::GetCurrentThreadId,
    UI::{Shell::*, WindowsAndMessaging::*},
};
use model::{Action, Backoff, Events};

struct Scratch(PathBuf);
impl Scratch {
    fn new(label: &str) -> Self {
        static N: AtomicUsize = AtomicUsize::new(0);
        let p =
            std::env::temp_dir().join(format!("capy-tray-{label}-{}-{}",std::process::id(),N.fetch_add(1,Ordering::SeqCst)));
        fs::create_dir(&p).unwrap();
        fs::create_dir(p.join("data")).unwrap();
        fs::create_dir(p.join("app")).unwrap();
        fs::write(p.join("data/token.txt"), "fixture-token").unwrap();
        Self(p)
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        let deadline = Instant::now() + Duration::from_secs(4);
        loop {
            match fs::remove_dir_all(&self.0) {
                Ok(()) => return,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => return,
                Err(e) if matches!(e.raw_os_error(), Some(32 | 33 | 145)) && Instant::now() < deadline => {
                    thread::sleep(Duration::from_millis(25));
                }
                Err(e) if !thread::panicking() => panic!("scratch cleanup failed: {e}"),
                Err(_) => return,
            }
        }
    }
}
fn install_fixture_server(root: &Path) {
    fs::write(root.join("app/fixture_server.py"), include_str!("../tests/fixture_server.py")).unwrap();
}
fn python() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../venv/Scripts/python.exe").canonicalize().unwrap()
}
const COLD_START: Duration = Duration::from_secs(35);

#[track_caller]
fn until(predicate: impl FnMut() -> bool) {
    wait_until(Duration::from_secs(12), predicate);
}
#[track_caller]
fn wait_until(timeout: Duration, mut predicate: impl FnMut() -> bool) {
    let deadline = Instant::now() + timeout;
    while !predicate() {
        assert!(Instant::now()<deadline,"fixture did not reach expected state");
        thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn menu_is_complete_and_start_is_an_explicit_selection() {
    let s = json!({"paused":false,"meeting":{"recording":false}});
    let menu = model::menu(&s);
    assert_eq!(menu.len(),14);
    let actions: Vec<_> = menu.iter().filter_map(|i| i.action).collect();
    assert_eq!(actions,vec![Action::Open,Action::Clipboard,Action::Click,Action::Captions,Action::StartMeeting,
    Action::Meetings,Action::Pause,Action::Dnd(true),Action::Prefs,Action::Report,Action::Restart,Action::Quit]);
    let s = json!({"paused":true,"dnd":true,"meeting":{"recording":true}});
    let menu = model::menu(&s);
    assert_eq!(menu[4].action,Some(Action::StopMeeting));
    assert!(menu[4].checked);
    assert_eq!(menu[7].action,Some(Action::Resume));
    assert!(menu[7].checked);
    assert_eq!(menu[8].action,Some(Action::Dnd(false)));
    assert!(menu[8].checked);
    assert!(!model::menu(&json!(null))[4].enabled);
    assert_eq!(Action::StartMeeting.post(),Some(("/api/meetings/start",json!({"sources":"both"}))));
    assert_eq!(Action::StopMeeting.post(),Some(("/api/meetings/stop",json!({}))));
    assert_eq!(Action::Open.post(),None);
}

#[test]
fn occupied_startup_port_refuses_before_any_http_or_launch() {
    let tmp = Scratch::new("preflight");
    fs::remove_file(tmp.0.join("data/token.txt")).unwrap();
    let listener = runtime::instance(0).unwrap();
    let api = api::Api::new(tmp.0.clone(), listener.local_addr().unwrap().port());
    let server = thread::spawn(move || {
        let (mut socket, _) = listener.accept().unwrap();
        socket.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        let mut data = Vec::new();
        socket.read_to_end(&mut data).unwrap();
        assert!(data.is_empty());
    });
    let cfg = runtime::Setup { root: tmp.0.clone(), api, exe: tmp.0.join("absent.exe"),
        service: tmp.0.join("absent.py"), grace: Duration::ZERO };
    let err = runtime::run_on(cfg, 0, |_,_| panic!("occupied port launched the tray")).unwrap_err();
    assert_eq!(err.kind(), std::io::ErrorKind::PermissionDenied);
    server.join().unwrap();
}

#[test]
fn helper_in_owned_job_and_exited_generation_cannot_receive_requests() {
    let root = Scratch::new("helper");
    let service = root.0.join("app/service.py");
    let helper = root.0.join("app/helper.py");
    fs::write(&service, r#"
import subprocess,sys
from pathlib import Path
subprocess.run([sys._base_executable,str(Path("app/helper.py").resolve())])
"#).unwrap();
    fs::write(&helper, r#"
import socket
from pathlib import Path
with socket.socket() as s:
 s.bind(("127.0.0.1",0));s.listen()
 Path("port.tmp").write_text(str(s.getsockname()[1]));Path("port.tmp").replace("socket-port")
 conn,_=s.accept()
 with conn: assert conn.recv(1)==b""
Path("empty-receipt").touch()
"#).unwrap();
    let exe = python();
    let original = job::ChildJob::spawn(&exe, &service, &root.0).unwrap();
    let api = api::Api::fixture(root.0.clone());
    let _pin = api.authority.register(&original, &exe, &service).unwrap();
    wait_until(COLD_START, || root.0.join("socket-port").exists());
    assert_eq!(api.request("/api/status", None).unwrap_err().kind(), std::io::ErrorKind::PermissionDenied);
    until(|| original.wait(Duration::ZERO).unwrap() == Some(0));
    assert!(root.0.join("empty-receipt").exists());

    // Leave the old generation registered after its actual process has exited.
    let other = runtime::instance(0).unwrap();
    fs::write(root.0.join("socket-port"), other.local_addr().unwrap().port().to_string()).unwrap();
    assert_eq!(api.request("/api/status", None).unwrap_err().kind(), std::io::ErrorKind::PermissionDenied);
    let (mut socket, _) = other.accept().unwrap();
    socket.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
    assert_eq!(socket.read(&mut [0u8; 1]).unwrap(), 0);
}

#[test]
fn same_interpreter_and_script_in_another_job_get_zero_bytes() {
    let first = Scratch::new("authorized");
    let other = Scratch::new("unrelated");
    let script = first.0.join("app/read.py");
    // Both jobs run the same interpreter, same script and same arguments. Only
    // the originally registered job may receive a request on its own socket.
    fs::write(&script, r#"
import socket
from pathlib import Path
with socket.socket() as listener:
 listener.bind(("127.0.0.1",0))
 listener.listen()
 Path("pending").write_text(str(listener.getsockname()[1]))
 Path("pending").replace("socket-port")
 for i in range(4):
  conn,_=listener.accept()
  with conn:
   data=b""
   while b"\r\n\r\n" not in data:
    part=conn.recv(4096)
    if not part: break
    data+=part
   if data:
    assert b"X-MyRecall-Token: fixture-token\r\n" in data
    conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}")
   p=Path("count.tmp");p.write_text(str(len(data)));p.replace("count"+str(i))
"#).unwrap();
    let exe = python();
    let owned = job::ChildJob::spawn(&exe, &script, &first.0).unwrap();
    let unrelated = job::ChildJob::spawn(&exe, &script, &other.0).unwrap();
    wait_until(COLD_START, || first.0.join("socket-port").is_file() && other.0.join("socket-port").is_file());
    let good = api::Api::fixture(first.0.clone());
    let registration = good.authority.register(&owned, &exe, &script).unwrap();
    let mut wrong = api::Api::fixture(other.0.clone());
    wrong.authority = good.authority.clone();
    let denied = |api: &api::Api| {
        let err = api.request("/api/shutdown", Some(&json!({}))).unwrap_err();
        assert_eq!(err.kind(), std::io::ErrorKind::PermissionDenied);
    };
    denied(&wrong);
    // Missing token must still produce the peer refusal, proving check ordering.
    fs::remove_file(other.0.join("data/token.txt")).unwrap();
    denied(&wrong);
    assert_eq!(good.request("/api/status", None).unwrap(), json!({}));
    drop(registration);
    denied(&good);
    let _replacement = good.authority.register(&unrelated, &exe, &script).unwrap();
    denied(&good);
    for (root, i) in [(&first.0, 1), (&first.0, 2), (&other.0, 0), (&other.0, 1)] {
        let count = root.join(format!("count{i}"));
        until(|| count.exists());
        assert_eq!(fs::read_to_string(count).unwrap(), "0");
    }
}

#[test]
fn notifications_quiet_edges_and_tooltips() {
    let mut events = Events::default();
    let mut s =
        json!({"paused":false,"frames":3,"meeting":{"processing":{"x":1},"call":{}},
                "selfcheck":{"time":1},"nudges":[{"id":1,"title":"old","text":"old"}]});
    assert!(events.update(&s).is_empty());
    s["meeting"] =
        json!({"processing":{},"call":{"mode":"auto","prompt":{"app":"Fixture","t":2},"ended":{"t":3,"app":"Fixture"}},
                "recording":true,"id":"call","auto_app":"Fixture","elapsed":124});
    s["selfcheck"] = json!({"time":2,"summary":{"fail":2}});
    s["nudges"] = json!([{"id":2,"title":"new","text":"new"}]);
    let notices = events.update(&s);
    assert_eq!(notices.iter().map(|n|n.0.as_str()).collect::<Vec<_>>(),
    ["Meeting notes ready","Call detected","Call ended","Capy Space self-check","Meeting notes","new"]);
    assert!(events.update(&s).is_empty());
    assert_eq!(model::presentation(&s,false),("meeting","Capy Space - taking meeting notes · 2 min".into()));
    s["quiet"] = json!("presenting");
    s["nudges"] = json!([{"id":3,"title":"silent","text":"silent"}]);
    assert!(events.update(&s).is_empty());
    s["quiet"] = json!(null);
    assert!(events.update(&s).is_empty());
    s["meeting"] = json!({});
    s["power"] = json!({"mode":"battery"});
    s["dnd"] = json!(true);
    assert!(model::quiet(&s));
    assert!(model::presentation(&s,false).1.contains("saving battery · do not disturb"));
    assert_eq!(model::presentation(&s,true).0,"error");
}

#[test]
fn retries_and_window_expiry() {
    let mut b = Backoff::default();
    let now = Instant::now();
    for delay in [2, 5, 15, 30, 30] {
        assert_eq!(b.next(now),Some(Duration::from_secs(delay)));
    }
    assert_eq!(b.next(now),None);
    assert_eq!(b.next(now+Duration::from_secs(600)),Some(Duration::from_secs(2)));
}

#[test]
fn local_api_auth_bounds_redirect_and_single_instance() {
    let tmp = Scratch::new("http");
    for (response, ok) in
        [("200 OK\r\nContent-Length: 11\r\n\r\n{\"ok\":true}", true),
                ("303 See Other\r\nLocation: http://127.0.0.1:1/\r\n\r\n",
                    false)] {
        let l = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = l.local_addr().unwrap().port();
        let serve =
            thread::spawn(move ||
                    {
                        let (mut sock, _) = l.accept().unwrap();
                        let mut buf = Vec::new();
                        let mut one = [0; 1];
                        while !buf.ends_with(b"\r\n\r\n") {
                            sock.read_exact(&mut one).unwrap();
                            buf.push(one[0]);
                        }
                        let mut body = [0; 2];
                        sock.read_exact(&mut body).unwrap();
                        assert_eq!(&body,b"{}");
                        let hdr = String::from_utf8(buf).unwrap();
                        assert!(hdr.contains("X-MyRecall-Token: fixture-token\r\n"));
                        assert!(hdr.contains("X-MyRecall: 1\r\n"));
                        assert!(hdr.starts_with("POST /api/pause HTTP/1.0"));
                        write!(sock,"HTTP/1.0 {response}").unwrap();
                    });
        let a = api::Api::new(tmp.0.clone(), port);
        let _pin = a.authority.register_test_server().unwrap();
        assert_eq!(a.request("/api/pause",Some(&json!({}))).is_ok(),ok);
        serve.join().unwrap();
    }
    let lock = std::sync::Arc::new(runtime::instance(0).unwrap());
    let lifetime = std::sync::Arc::downgrade(&lock);
    let port = lock.local_addr().unwrap().port();
    assert!(runtime::instance(port).is_err());
    assert!(TcpStream::connect((Ipv4Addr::LOCALHOST,port)).is_ok());
    drop(lock);
    assert!(lifetime.upgrade().is_none());
}

#[test]
fn only_explicit_menu_selections_send_mutations_and_quiet_suppresses_feedback() {
    let tmp = Scratch::new("consent");
    let hub = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let port = hub.local_addr().unwrap().port();
    let (out, requests) = mpsc::channel();
    let server =
        thread::spawn(move ||
                {
                    let mut recording = false;
                    let mut paused = false;
                    let mut dnd = false;
                    for _ in 0..9 {
                        let (mut s, _) = hub.accept().unwrap();
                        let mut h = Vec::new();
                        let mut b = [0; 1];
                        while !h.ends_with(b"\r\n\r\n") {
                            s.read_exact(&mut b).unwrap();
                            h.push(b[0]);
                        }
                        let hdr = String::from_utf8(h).unwrap();
                        let path = hdr.split_whitespace().nth(1).unwrap();
                        let n =
                            hdr.lines().find_map(|l|
                                                l.strip_prefix("Content-Length: ")).unwrap().parse::<usize>().unwrap();
                        let mut payload = vec![0;n];
                        s.read_exact(&mut payload).unwrap();
                        assert!(hdr.contains("X-MyRecall-Token: fixture-token\r\n"));
                        let body =
                            if n > 0 {
                                serde_json::from_slice(&payload).unwrap()
                            } else { json!(null) };
                        match path {
                            "/api/meetings/start" => {
                                assert_eq!(body,json!({"sources":"both"}));
                                recording = true;
                            }
                            "/api/meetings/stop" => {
                                assert_eq!(body,json!({}));
                                recording = false;
                            }
                            "/api/pause" => paused = true,
                            "/api/prefs/all" => {
                                assert_eq!(body,json!({"dnd":true}));
                                dnd = true;
                            }
                            "/api/status" => assert_eq!(body,json!(null)),
                            _ => panic!("unexpected endpoint"),
                        }
                        let status =
                            json!({"paused":paused,"frames":0,"dnd":dnd,"quiet":"presenting","recording":recording,
                                    "meeting":{"recording":recording,"call":{"prompt":{"app":"Fixture","t":8}}}});
                        write!(s,"HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{}",status.to_string().len(),status).unwrap();
                        out.send(path.to_owned()).unwrap();
                    }
                });
    let api = api::Api::new(tmp.0.clone(), port);
    let _pin = api.authority.register_test_server().unwrap();
    let cfg =
        runtime::Setup {
            root: tmp.0.clone(),
            exe: python(),
            service: tmp.0.join("unused"),
            grace: Duration::ZERO,
            api,
        };
    let state = runtime::Shared::default();
    let reference = state.clone();
    let (tx, rx) = mpsc::sync_channel(8);
    let probes = runtime::instance(0).unwrap();
    probes.set_nonblocking(true).unwrap();
    let worker =
        thread::spawn(move || runtime::interact(cfg, reference, rx, std::sync::Arc::new(probes)));
    let take = || requests.recv_timeout(Duration::from_secs(3)).unwrap();
    assert_eq!(take(),"/api/status");
    until(|| !state.lock().unwrap().status.is_null());
    assert!(requests.try_recv().is_err());
    for (action, path) in
        [(Action::StartMeeting, "/api/meetings/start"),
                (Action::StopMeeting, "/api/meetings/stop"),
                (Action::Pause, "/api/pause"),
                (Action::Dnd(true), "/api/prefs/all")] {
        tx.send(action).unwrap();
        assert_eq!(take(),path);
        assert_eq!(take(),"/api/status");
    }
    drop(tx);
    worker.join().unwrap();
    server.join().unwrap();
    let s = state.lock().unwrap();
    assert!(s.notices.is_empty());
    assert_eq!(s.status["paused"],true);
}

#[test]
fn supervisor_recovers_after_crash_and_manual_restart_has_one_owner() {
    let tmp = Scratch::new("watch");
    install_fixture_server(&tmp.0);
    let script = tmp.0.join("app/service.py");
    fs::write(&script,
            format!(r#"
from pathlib import Path
p=Path('runs'); n=int(p.read_text())+1 if p.exists() else 1
p.write_text(str(n))
import time
if n==1:
 Path("crash-time").write_text(str(time.monotonic()))
 raise SystemExit(9)
if n==2:
 Path("retry-delay").write_text(str(time.monotonic()-float(Path("crash-time").read_text())))
from http.server import BaseHTTPRequestHandler
from fixture_server import PublishedHTTPServer as HTTPServer
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def do_POST(self):
  assert self.path=='/api/shutdown' and self.headers['X-MyRecall-Token']=='fixture-token'
  self.rfile.read(int(self.headers['Content-Length']))
  self.send_response(200);self.end_headers();self.wfile.write(b'{{}}')
  Path('shutdown'+str(n)).touch()
  self.server.done=True
with HTTPServer(('127.0.0.1',0),Handler) as server:
 Path('ready'+str(n)).touch()
 while not getattr(server,'done',False):server.handle_request()
"#)).unwrap();
    fs::write(tmp.0.join("app/launch.py"), "").unwrap();
    let cfg =
        runtime::Setup {
            root: tmp.0.clone(),
            service: script,
            exe: python(),
            api: api::Api::fixture(tmp.0.clone()),
            grace: Duration::from_secs(2),
        };
    let shared = runtime::Shared::default();
    let (tx, rx) = mpsc::channel();
    let state = shared.clone();
    let started = Instant::now();
    let actor = thread::spawn(move || runtime::supervise(cfg, rx, state));
    let ready = |generation| {
        let marker = tmp.0.join(format!("ready{generation}"));
        // Cold venv process startup can dominate under concurrent workspace builds.
        // The crash-to-retry lower bound is checked independently in both processes.
        let deadline = Instant::now() + COLD_START;
        while !marker.exists() {
            assert!(Instant::now() < deadline, "generation {generation} did not bind: runs={:?}, exits={:?}",
                fs::read_to_string(tmp.0.join("runs")), fs::read_to_string(tmp.0.join("data/tray.log")));
            thread::sleep(Duration::from_millis(20));
        }
    };
    ready(2);
    assert!(started.elapsed()>=Duration::from_secs(2));
    let retry: f64 = fs::read_to_string(tmp.0.join("retry-delay")).unwrap().parse().unwrap();
    assert!(retry >= 2.0, "service restarted after {retry:.3}s");
    tx.send(runtime::Control::Restart).unwrap();
    ready(3);
    tx.send(runtime::Control::Quit).unwrap();
    actor.join().unwrap();
    assert!(shared.lock().unwrap().exit);
    assert_eq!(fs::read_to_string(tmp.0.join("runs")).unwrap(),"3");
    for generation in [2, 3] {
        assert!(tmp.0.join(format!("shutdown{generation}")).exists());
    }
}

#[test]
#[ignore = "rehearses the full 82-second production backoff"]
fn six_real_crashes_stop_and_explicit_restart_recovers() {
    let tmp = Scratch::new("six");
    let script = tmp.0.join("app/service.py");
    fs::write(&script,
            "from pathlib import Path\np=Path('runs');p.open('a').write('x');raise SystemExit(9)\n").unwrap();
    let l = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let port = l.local_addr().unwrap().port();
    drop(l);
    let cfg =
        runtime::Setup {
            root: tmp.0.clone(),
            exe: python(),
            service: script.clone(),
            grace: Duration::from_secs(1),
            api: api::Api::new(tmp.0.clone(), port),
        };
    let shared = runtime::Shared::default();
    let reference = shared.clone();
    let (tx, rx) = mpsc::channel();
    let actor = thread::spawn(move || runtime::supervise(cfg, rx, reference));
    let start = Instant::now();
    while !shared.lock().unwrap().stopped {
        assert!(start.elapsed()<Duration::from_secs(110));
        thread::sleep(Duration::from_millis(50));
    }
    assert!(start.elapsed()>=Duration::from_secs(82));
    assert_eq!(fs::read_to_string(tmp.0.join("runs")).unwrap(),"xxxxxx");
    fs::write(&script,
            "from pathlib import Path\nPath('recovered').touch()\n").unwrap();
    tx.send(runtime::Control::Restart).unwrap();
    actor.join().unwrap();
    assert!(tmp.0.join("recovered").exists());
    assert!(shared.lock().unwrap().exit);
    assert!(!shared.lock().unwrap().stopped);
}

#[test]
fn timeout_terminates_only_the_owned_child_tree() {
    let tmp = Scratch::new("job");
    let script = tmp.0.join("parent.py");
    fs::write(&script,
            r#"import subprocess,sys,time
subprocess.run([sys._base_executable,'-c',"import os,time;from pathlib import Path;p=Path('pid.tmp');p.write_text(str(os.getpid()));p.replace('ready');time.sleep(120)"])
"#).unwrap();
    let job = job::ChildJob::spawn(&python(), &script, &tmp.0).unwrap();
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::System::{JobObjects::IsProcessInJob, Threading::*};
    wait_until(COLD_START, || tmp.0.join("ready").exists());
    let pid = fs::read_to_string(tmp.0.join("ready")).unwrap().parse().unwrap();
    let raw = unsafe { OpenProcess(PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    assert!(!raw.is_null());
    let descendant = unsafe { OwnedHandle::from_raw_handle(raw) };
    let (_, job_handle) = job.pin_handles().unwrap();
    let mut member = 0;
    assert_ne!(unsafe { IsProcessInJob(raw, job_handle.as_raw_handle(), &mut member) }, 0);
    assert_ne!(member, 0);
    assert_eq!(unsafe { WaitForSingleObject(raw, 0) }, WAIT_TIMEOUT);
    let started = Instant::now();
    job.stop(|| {}, Duration::from_millis(120));
    assert!(started.elapsed()>=Duration::from_millis(100));
    assert!(job.wait(Duration::ZERO).unwrap().is_some());
    assert_eq!(unsafe { WaitForSingleObject(descendant.as_raw_handle(), 3000) }, WAIT_OBJECT_0);
}

#[test]
fn combined_lifecycle_uses_only_the_owned_service() {
    let tmp = Scratch::new("lifecycle");
    install_fixture_server(&tmp.0);
    let script = tmp.0.join("app/service.py");
    fs::write(&script,
            format!(r#"
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from fixture_server import PublishedHTTPServer as HTTPServer
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  assert self.path=='/api/status' and self.headers['X-MyRecall-Token']=='fixture-token'
  self.send_response(200);self.end_headers();self.wfile.write(b'{{"frames":17,"paused":true}}')
 def do_POST(self):
  assert self.path=='/api/shutdown' and self.headers['X-MyRecall-Token']=='fixture-token'
  assert self.rfile.read(int(self.headers['Content-Length']))==b'{{}}'
  self.send_response(200);self.end_headers();self.wfile.write(b'{{}}')
  self.server.done=True;Path('clean-stop').touch()
with HTTPServer(('127.0.0.1',0),Handler) as s:
 while not getattr(s,'done',False):s.handle_request()
"#)).unwrap();
    fs::write(tmp.0.join("app/launch.py"),
            "import sys\nfrom pathlib import Path\nassert sys.argv[1:]==['--tray-action','quit']\nPath('overlay-quit').touch()\n").unwrap();
    let cfg =
        runtime::Setup {
            root: tmp.0.clone(),
            exe: python(),
            service: script,
            grace: Duration::from_secs(2),
            api: api::Api::fixture(tmp.0.clone()),
        };
    let locked = std::sync::Arc::new(runtime::instance(0).unwrap());
    let lifetime = std::sync::Arc::downgrade(&locked);
    let singleton = locked.local_addr().unwrap().port();
    runtime::run_on(cfg.clone(), singleton,
            |_, _| panic!("second tray started")).unwrap();
    runtime::run_owned(cfg, locked,
            // Native shell registration is separately exercised on a private desktop.
            // Drive this lifecycle through exactly the same shell action channel.
            |shared, actions|
                {
                    let deadline = Instant::now() + Duration::from_secs(20);
                    while shared.lock().unwrap().status["frames"] != 17 {
                        if Instant::now() >= deadline {
                            return Err(std::io::Error::other("combined fixture status did not arrive"));
                        }
                        thread::sleep(Duration::from_millis(20));
                    }
                    assert!(runtime::instance(singleton).is_err());
                    actions.send(Action::Quit);
                    until(|| shared.lock().unwrap().exit);
                    Ok(())
                }).unwrap();
    // Last owner of the one OS socket has gone. Another parallel fixture may
    // legitimately acquire its old ephemeral port before this assertion runs.
    assert!(lifetime.upgrade().is_none());
    assert!(tmp.0.join("clean-stop").exists() &&
    tmp.0.join("overlay-quit").exists());
}

#[link(name="user32")]
extern "system" {
    fn CreateDesktopW(name: *const u16, device: *const u16,
    mode: *const std::ffi::c_void, flags: u32, access: u32,
    sa: *const std::ffi::c_void)
    -> HANDLE;
    fn GetThreadDesktop(t: u32)
    -> HANDLE;
    fn SetThreadDesktop(h: HANDLE)
    -> i32;
    fn CloseDesktop(h: HANDLE)
    -> i32;
}
static TRAY_PACKET: AtomicUsize = AtomicUsize::new(0);
unsafe extern "system" fn fixture_notify(msg: u32,
    data: *const NOTIFYICONDATAW) -> i32 {
    let d = &*data;
    if msg == NIM_ADD {
        TRAY_PACKET.fetch_or(1, Ordering::SeqCst);
        PostMessageW(d.hWnd, WM_APP + 51, 0,
            WM_USER as isize + 1); // keyboard select on fixture HWND
    }
    if msg == NIM_SETVERSION { TRAY_PACKET.fetch_or(2, Ordering::SeqCst); }
    if msg == NIM_DELETE { TRAY_PACKET.fetch_or(4, Ordering::SeqCst); }
    1
}
#[test]
fn private_desktop_menu_icons_keyboard_and_teardown() {
    thread::spawn(||
                    unsafe {
                        let original = GetThreadDesktop(GetCurrentThreadId());
                        let name: Vec<u16> =
                            format!("CapyTrayFixture-{}-{}",std::process::id(),GetCurrentThreadId()).encode_utf16().chain(Some(0)).collect();
                        let desk =
                            CreateDesktopW(name.as_ptr(), null(), null(), 0, 0x1ff,
                                null());
                        assert!(!desk.is_null());
                        assert_ne!(SetThreadDesktop(desk),0);
                        for state in
                            ["starting", "normal", "paused", "meeting", "error"] {
                            shell::Icon::load(state).unwrap();
                        }
                        let items =
                            model::menu(&json!({"paused":true,"dnd":true,"meeting":{"recording":true}}));
                        {
                            let menu = shell::Menu::make(&items).unwrap();
                            assert_eq!(GetMenuItemCount(menu.0),14);
                            assert_ne!(GetMenuState(menu.0,5,MF_BYCOMMAND)&MF_CHECKED,0);
                        }
                        let state = runtime::Shared::default();
                        let state2 = state.clone();
                        let (tx, rx) = mpsc::sync_channel(4);
                        let (ctl, _) = mpsc::channel();
                        let worker =
                            thread::spawn(move ||
                                    {
                                        let key = rx.recv_timeout(Duration::from_secs(5));
                                        state2.lock().unwrap().exit = true;
                                        assert_eq!(key.unwrap(),Action::Open);
                                    });
                        shell::run_with(state,
                                runtime::UiAction { menu: tx, control: ctl },
                                fixture_notify).unwrap();
                        worker.join().unwrap();
                        assert_eq!(TRAY_PACKET.load(Ordering::SeqCst),7);
                        assert_ne!(SetThreadDesktop(original),0);
                        assert_ne!(CloseDesktop(desk),0);
                    }).join().unwrap();
}
