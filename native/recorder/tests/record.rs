#![cfg(windows)]
use capy_recorder::{
    *, policy::*, raster::{Raster, DesktopWebp},
    storage::Writer,
};
use capy_history::store::HistoryStore;
use capy_db::Connection;
use std::{
    cell::{Cell, RefCell},
    fs, path::PathBuf, io::Write, process::{Command, Stdio},
    time::{SystemTime, UNIX_EPOCH},
};

const SCHEMA: &str =
    "PRAGMA journal_mode=WAL;
CREATE TABLE frames(id INTEGER PRIMARY KEY,ts REAL NOT NULL,app TEXT,title TEXT,path TEXT,width INTEGER,
 height INTEGER,text TEXT,emb BLOB);
CREATE VIRTUAL TABLE frames_fts USING fts5(text,title,app,content='frames',content_rowid='id');
CREATE TRIGGER frames_ai AFTER INSERT ON frames BEGIN
 INSERT INTO frames_fts(rowid,text,title,app) VALUES (new.id,new.text,new.title,new.app); END;";
struct Temp(PathBuf);
impl Temp {
    fn new() -> Self {
        let p =
            std::env::temp_dir().join(format!("capy-recorder-fixture-{}-{}",std::process::id(),
                    SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&p).unwrap();
        Connection::open(&p.join("myrecall.db"),
                        false).unwrap().execute_batch(SCHEMA).unwrap();
        Self(p)
    }
    fn images(&self) -> usize {
        self.0.join("frames").read_dir().into_iter().flatten().flatten().flat_map(|d|
                    fs::read_dir(d.path()).unwrap()).count()
    }
}
impl Drop for Temp {
    fn drop(&mut self) { fs::remove_dir_all(&self.0).unwrap(); }
}
fn policy() -> Policy {
    Policy {
        interval_seconds: 3,
        idle_seconds: 300,
        pause_on_saver: true,
        min_change: 2.5,
        min_text_change: 0.08,
        max_width: 640,
        quality: 65,
        redact_secrets: true,
        exclude_processes: vec!["vault.exe".into()],
        exclude_titles: vec!["Project Ember".into()],
        exclude_sites: vec!["example.org/private".into()],
        exclude_private: true,
    }
}
fn subject() -> Subject {
    Subject {
        hwnd: 1,
        pid: 2,
        tid: 3,
        process_birth: 4,
        title: "Fixture Garden".into(),
        app: "garden.exe".into(),
        page: Page::Native,
        assistant: false,
    }
}
struct Host {
    state: RefCell<State>,
    target: RefCell<Subject>,
    fenced_lock: Cell<bool>,
    probes: Cell<u32>,
}
impl Host {
    fn new() -> Self {
        Self {
            state: RefCell::new(State {
                    grant: Some([42; 16]),
                    epoch: 2,
                    paused: false,
                    idle_seconds: 0,
                    power: Power::Full,
                    policy: policy(),
                }),
            target: RefCell::new(subject()),
            fenced_lock: Cell::new(false),
            probes: Cell::new(0),
        }
    }
}
impl Authority for Host {
    fn state(&self) -> Result<State> { Ok(self.state.borrow().clone()) }
    fn subject(&self) -> Result<Subject> {
        self.probes.set(self.probes.get() + 1);
        Ok(self.target.borrow().clone())
    }
    fn with_commit_fence<T>(&self, f: impl FnOnce() -> Result<T>)
        -> Result<T> {
        if self.fenced_lock.get() { self.state.borrow_mut().grant = None; }
        f()
    }
}
struct Pixels(u8);
impl Source for Pixels {
    fn capture(&self, _: &CapturePermit<'_>) -> Result<Raster> {
        Raster::new(120, 60, vec![self.0;120*60*4])
    }
}
struct Ocr<'a>(&'a str);
impl Recognizer for Ocr<'_> {
    fn text(&self, _: &Raster) -> Result<String> { Ok(self.0.to_owned()) }
}
#[test]
fn initial_privacy_gates_precede_content_access_and_control_cadence() {
    let t = Temp::new();
    let w = Writer::new(t.0.clone());
    let host = Host::new();
    let mut recorder = Recorder::default();
    for reason in [Skip::Locked, Skip::Paused, Skip::Idle, Skip::Battery] {
        let mut s = Host::new().state.into_inner();
        match reason {
            Skip::Locked => s.grant = None,
            Skip::Paused => s.paused = true,
            Skip::Idle => s.idle_seconds = 301,
            _ => s.power = Power::Saver,
        }
        host.state.replace(s);
        assert_eq!(recorder.tick(&host,&Pixels(20),&Ocr("fixture"),&DesktopWebp,&w),Err(reason));
        assert_eq!(host.probes.get(),0);
    }
    let mut state = Host::new().state.into_inner();
    for (power, seconds) in
        [(Power::Full, 3), (Power::Battery, 6), (Power::Saver, 6)] {
        state.power = power;
        assert_eq!(Recorder::interval(&state.policy,&state).unwrap().as_secs(),seconds);
    }
    assert_eq!(t.images(),0);
}
#[test]
fn known_apps_owned_windows_private_and_unverified_documents() {
    let p = policy();
    for name in
        ["vault.exe", "CODEX.exe", "Claude.exe", "CredentialUIBroker.exe",
                "capy-hub.exe"] {
        assert_eq!(p.admit(&Subject{app:name.into(),..subject()}),Err(Skip::Excluded));
    }
    for title in
        ["Capy Here", "Capy Space", "MyRecall", "Project Ember — testing",
                "Fixture (Incognito)"] {
        assert_eq!(p.admit(&Subject{title:title.into(),..subject()}),Err(Skip::Excluded));
    }
    assert_eq!(p.admit(&Subject{assistant:true,..subject()}),Err(Skip::Excluded));
    for (bar, doc, mode, generation) in
        [("https://public.test", "https://private.test", Some(false), 1),
                ("https://public.test", "https://public.test", None, 1),
                ("https://public.test", "https://public.test", Some(false),
                    0),
                ("https://public.test@private.test",
                    "https://public.test@private.test", Some(false), 1)] {
        assert!(matches!(Page::browser(bar,doc,mode,generation),Err(Skip::Unknown)));
    }
    let mut browser = Subject { app: "CHROME.exe".into(), ..subject() };
    assert_eq!(p.admit(&browser),Err(Skip::Unknown));
    browser.page = Page::Unknown;
    assert_eq!(p.admit(&browser),Err(Skip::Unknown));
    for (host, path, private, outcome) in
        [("a.example.org", "/PRIVATE/sub", false, Err(Skip::Excluded)),
                ("notexample.org", "/private", false, Ok(())),
                ("example.org", "/public", false, Ok(())),
                ("example.org", "/public", true, Err(Skip::Excluded)),
                ("example.org", "/%70rivate", false, Err(Skip::Unknown))] {
        let url = format!("https://{host}{path}");
        let result =
            Page::browser(&url, &url, Some(private),
                    1).and_then(|page|
                    { browser.page = page; p.admit(&browser) });
        assert_eq!(result,outcome);
    }
}
#[test]
fn encrypted_files_fts_pending_embedding_and_dedup() {
    let t = Temp::new();
    let w = Writer::new(t.0.clone());
    let host = Host::new();
    let history = HistoryStore::new(t.0.clone());
    let mut rec = Recorder::default();
    let text = Ocr("fictional orchard harvest");
    let id = rec.tick(&host, &Pixels(24), &text, &DesktopWebp, &w).unwrap();
    assert_eq!(history.stats(&||true).unwrap()["pending_embeddings"],1);
    assert_eq!(history.detail(id,&||true).unwrap()["text"],text.0);
    assert_eq!(history.search("orchard",None,None,&||true).unwrap()[0]["id"],id);
    let full = history.image(id, false, None, &|| true).unwrap();
    let thumb = history.image(id, true, None, &|| true).unwrap();
    assert_eq!(&full[..4],b"RIFF");
    assert_ne!(full,thumb);
    for folder in t.0.join("frames").read_dir().unwrap().flatten() {
        for file in folder.path().read_dir().unwrap().flatten() {
            let sealed = fs::read(file.path()).unwrap();
            assert_ne!(&sealed[..4],b"RIFF");
            assert!(capy_storage::dpapi::Profile::MemoryAndSim.unprotect(&sealed).is_err());
        }
    }
    assert_eq!(rec.tick(&host,&Pixels(24),&Ocr("never reached"),&DesktopWebp,&w),Err(Skip::NoVisualChange));
    assert_eq!(rec.tick(&host,&Pixels(180),&text,&DesktopWebp,&w),Err(Skip::NoTextChange));
    assert_eq!(t.images(),2);
}
#[test]
fn late_revocation_rolls_back_row_fts_files_and_dedup_state() {
    let t = Temp::new();
    let w = Writer::new(t.0.clone());
    let host = Host::new();
    // If SQL runs before the host fence, the test sees Storage instead of Locked.
    let db = Connection::open(&t.0.join("myrecall.db"), false).unwrap();
    db.execute_batch("CREATE TRIGGER reject_early BEFORE INSERT ON frames BEGIN
        SELECT RAISE(ABORT, 'pre-fence insertion'); END;").unwrap();
    drop(db);
    host.fenced_lock.set(true);
    let mut rec = Recorder::default();
    let text = Ocr("fictional orchard harvest");
    assert_eq!(rec.tick(&host,&Pixels(24),&text,&DesktopWebp,&w),Err(Skip::Locked));
    let history = HistoryStore::new(t.0.clone());
    assert_eq!(history.stats(&||true).unwrap()["frames"],0);
    assert!(history.search("orchard",None,None,&||true).unwrap().as_array().unwrap().is_empty());
    assert_eq!(t.images(),0);
    host.state.borrow_mut().grant = Some([43; 16]);
    Connection::open(&t.0.join("myrecall.db"), false).unwrap()
        .execute_batch("DROP TRIGGER reject_early").unwrap();
    host.fenced_lock.set(false);
    assert!(rec.tick(&host,&Pixels(24),&text,&DesktopWebp,&w).is_ok());
}
#[test]
fn secret_frame_and_identity_change_after_render_are_discarded() {
    let t = Temp::new();
    let w = Writer::new(t.0.clone());
    let host = Host::new();
    let mut rec = Recorder::default();
    for raw in
        ["password: synthetic", "API key = simulated", "4111 1111 1111 1111",
                "123-45-6789", "-----BEGIN TEST PRIVATE KEY-----",
                "GB82 WEST 1234 5698 7654 32", "Capy Here"] {
        assert_eq!(rec.tick(&host,&Pixels(20),&Ocr(raw),&DesktopWebp,&w),Err(Skip::Sensitive));
    }
    struct Swap<'a>(&'a Host);
    impl Source for Swap<'_> {
        fn capture(&self, s: &CapturePermit<'_>) -> Result<Raster> {
            self.0.target.borrow_mut().process_birth += 1;
            Pixels(56).capture(s)
        }
    }
    assert_eq!(rec.tick(&host,&Swap(&host),&Ocr("fake"),&DesktopWebp,&w),Err(Skip::Changed));
    assert_eq!(t.images(),0);
}
#[test]
fn webp_independent_decoder_reads_colors_and_repeated_runs() {
    let mut data = Vec::new();
    for i in 0..12000u32 {
        let j = if i < 7000 { 0 } else { i };
        data.extend_from_slice(&[j as u8, (j >> 4) as u8,
                        (255 - j % 256) as u8, 255]);
    }
    let r = Raster::new(200, 60, data).unwrap();
    let py =
        std::env::var_os("CAPY_FIXTURE_PIL_PYTHON").map(PathBuf::from).unwrap_or_else(||
                PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../venv/Scripts/python.exe"));
    for q in [0, 55, 100] {
        let bytes = DesktopWebp.encode(&r, q).unwrap();
        let script =
            r#"from PIL import Image
import io,sys
im=Image.open(io.BytesIO(sys.stdin.buffer.read())).convert('RGB')
assert im.size==(200,60)
q=int(sys.argv[1])
s=1+(100-q)//10
for i,c in enumerate(im.get_flattened_data()):
 j=0 if i<7000 else i
 rgb=[255-j%256,(j>>4)%256,j%256]
 assert c==tuple(min(255,(v+s//2)//s*s) for v in rgb),(i,c,rgb)
"#;
        let mut child =
            Command::new(&py).args(["-I", "-B", "-c", script,
                                    &q.to_string()]).stdin(Stdio::piped()).spawn().unwrap();
        child.stdin.take().unwrap().write_all(&bytes).unwrap();
        assert!(child.wait().unwrap().success(),"external libwebp decoder rejected fixture");
    }
}


#[test]
fn sql_abort_and_bad_encoded_result_never_publish_files() {
    let t = Temp::new();
    let host = Host::new();
    let w = Writer::new(t.0.clone());
    let mut rec = Recorder::default();
    struct Broken;
    impl WebpEncoder for Broken {
        fn encode(&self, _: &Raster, _: u8) -> Result<Vec<u8>> {
            Ok(b"bad".to_vec())
        }
    }
    assert_eq!(rec.tick(&host,&Pixels(0),&Ocr("synthetic"),&Broken,&w),Err(Skip::Encoding));
    Connection::open(&t.0.join("myrecall.db"),
                    false).unwrap().execute_batch("CREATE TRIGGER mock_abort BEFORE INSERT ON frames BEGIN SELECT RAISE(ABORT,'fixture'); END;").unwrap();
    assert_eq!(rec.tick(&host,&Pixels(0),&Ocr("synthetic"),&DesktopWebp,&w),Err(Skip::Storage));
    assert_eq!(t.images(),0);
    assert_eq!(HistoryStore::new(t.0.clone()).stats(&||true).unwrap()["frames"],0);
}

#[test]
fn navigator_change_and_pause_during_ocr_block_before_encoding() {
    let t = Temp::new();
    let w = Writer::new(t.0.clone());
    let mut rec = Recorder::default();
    const URL: &str = "https://fixture.example/test";
    struct Change<'a>(&'a Host, u8);
    impl Recognizer for Change<'_> {
        fn text(&self, _: &Raster) -> Result<String> {
            match self.1 {
                0 => self.0.state.borrow_mut().paused = true,
                1 =>
                    self.0.target.borrow_mut().page =
                        Page::browser(URL, URL, Some(false), 23)?,
                2 =>
                    self.0.state.borrow_mut().policy.exclude_sites.push("fixture.example".into()),
                _ => {
                    let mut s = self.0.state.borrow_mut();
                    s.epoch += 1;
                    s.grant = Some([67; 16]);
                }
            }
            Ok("synthetic document".into())
        }
    }
    for (mode, reason) in
        [(0, Skip::Paused), (1, Skip::Changed), (2, Skip::Excluded),
                (3, Skip::Changed)] {
        let host = Host::new();
        host.target.borrow_mut().page =
            Page::browser(URL, URL, Some(false), 22).unwrap();
        let result =
            rec.tick(&host, &Pixels(70), &Change(&host, mode), &DesktopWebp,
                &w);
        if mode == 2 {
            assert!(matches!(result,Err(Skip::Changed|Skip::Excluded)));
        } else { assert_eq!(result,Err(reason)); }
    }
    assert_eq!(t.images(),0);
}

#[test]
fn writer_rejects_hard_linked_profile_database() {
    let t = Temp::new();
    let w = Writer::new(t.0.clone());
    let host = Host::new();
    fs::hard_link(t.0.join("myrecall.db"),
            t.0.join("fixture-alias")).unwrap();
    assert_eq!(Recorder::default().tick(&host,&Pixels(11),&Ocr("synthetic"),&DesktopWebp,&w),Err(Skip::Storage));
    assert_eq!(t.images(),0);
}

#[test]
fn stopped_worker_does_not_probe_any_window() {
    let t = Temp::new();
    let host = Host::new();
    let mut recorder = Recorder::default();
    recorder.run(&host, &Writer::new(t.0.clone()),
        |delay| { assert_eq!(delay.as_secs(),3); true },
        |_| panic!("unexpected tick"));
    assert_eq!(host.probes.get(),0);
}

#[test]
fn process_exit_before_publication_drops_new_ciphertext_and_row() {
    const CHILD: &str = "CAPY_RECORDER_INTERRUPTED_FIXTURE";
    if let Some(name) = std::env::var_os(CHILD) {
        let basename = std::path::Path::new(&name);
        assert_eq!(basename.components().count(),1);
        assert!(name.to_str().unwrap().starts_with("capy-recorder-fixture-"));
        let folder = std::env::temp_dir().join(basename);
        assert_eq!(fs::read(folder.join("interrupt-test")).unwrap(),b"disposable recording fixture");
        struct Interrupt(Host);
        impl Authority for Interrupt {
            fn state(&self) -> Result<State> { self.0.state() }
            fn subject(&self) -> Result<Subject> { self.0.subject() }
            fn with_commit_fence<T>(&self, _: impl FnOnce() -> Result<T>)
                -> Result<T> {
                std::process::exit(87)
            }
        }
        let _ =
            Recorder::default().tick(&Interrupt(Host::new()), &Pixels(20),
                &Ocr("synthetic"), &DesktopWebp, &Writer::new(folder));
        panic!("did not reach the test interruption");
    }
    let temp = Temp::new();
    fs::write(temp.0.join("interrupt-test"),
            b"disposable recording fixture").unwrap();
    let exit =
        Command::new(std::env::current_exe().unwrap()).args(["--exact",
                                "process_exit_before_publication_drops_new_ciphertext_and_row"]).env(CHILD,
                    temp.0.file_name().unwrap()).status().unwrap();
    assert_eq!(exit.code(),Some(87));
    assert_eq!(temp.images(),0);
    assert_eq!(HistoryStore::new(temp.0.clone()).stats(&||true).unwrap()["frames"],0);
}
