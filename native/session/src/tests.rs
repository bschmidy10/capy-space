//! Synthetic namespace only. No production token, workstations, WTS state or Hello API.
use super::*;
use broker::{serve, Interval};
use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
use std::thread;
use std::time::{Duration, Instant};

const TEST_PREFIX: &str = "Local\\Capy.Session.Test.";
pub(super) struct Fixture {
    pub session: Session, pub id: GrantId, _map: Mapping, cancel: Handle, published: Handle,
}
impl Fixture {
    pub fn new() -> Self {
        Self::in_namespace(format!("{TEST_PREFIX}{}", hex(&random().unwrap())))
    }
    fn in_namespace(name: String) -> Self {
        let session = Session { name: name.clone(), broker: PathBuf::from(r"Z:\fixture\never-run.exe") };
        let id = random().unwrap();
        let a = attempt(&name, id);
        let cancel = Handle::event(&format!("{a}.cancel"), true).unwrap();
        let published = Handle::event(&format!("{a}.published"), true).unwrap();
        let map = Mapping::open(&name).unwrap();
        map.write(false, id);
        Self { session, id, _map: map, cancel, published }
    }
    pub fn start(&self, interval: Fake) -> thread::JoinHandle<Result<()>> {
        let name = self.session.name.clone();
        let id = self.id;
        thread::spawn(move || serve(&name, id, || Ok(interval)))
    }
    pub fn published(&self) {
        assert_eq!(unsafe { WaitForSingleObject(self.published.0, 5000) }, 0);
    }
}
impl Drop for Fixture { fn drop(&mut self) { let _ = self.cancel.signal(); } }

pub(super) struct Fake {
    pub skip_one_probe: Arc<AtomicBool>,
    retired: Arc<AtomicBool>, reached: Arc<AtomicBool>, hold: bool, fail: bool, start: Instant,
}
impl Fake {
    pub fn healthy() -> Self {
        Self { skip_one_probe: Arc::new(AtomicBool::new(false)), retired: Arc::new(AtomicBool::new(false)), reached: Arc::new(AtomicBool::new(false)), hold: false, fail: false, start: Instant::now() }
    }
}
impl Interval for Fake {
    fn verify(&mut self, cancel: &Handle) -> Result<()> {
        self.reached.store(true, Ordering::SeqCst);
        while self.hold && !self.retired.load(Ordering::SeqCst) && cancel.pending() &&
                self.start.elapsed() < Duration::from_secs(8) { thread::sleep(Duration::from_millis(2)); }
        if self.fail { Err(why("RetriesExhausted")) } else { Ok(()) }
    }
    fn check(&mut self, _: bool) -> Result<()> {
        if self.retired.load(Ordering::SeqCst) || self.start.elapsed() >= Duration::from_secs(15) { Err(denied()) } else { Ok(()) }
    }
    fn wait(&mut self, hs: &[HANDLE]) -> Result<u32> {
        let outcome = unsafe { WaitForMultipleObjects(hs.len() as u32, hs.as_ptr(), 0, 20) };
        if outcome == 1 && self.skip_one_probe.swap(false, Ordering::SeqCst) {
            return Ok(WAIT_TIMEOUT);
        }
        Ok(outcome)
    }
}

#[test]
fn name_matches_python_hmac_and_splits_installations_and_logons() {
    let path = Path::new("C:/Synthetic/CapySIM");
    let token = [b'x'; 80];
    let luid = [0,1,2,3,4,5,6,7];
    let ns = namespace(path, &token, luid).unwrap();
    assert_eq!(ns, format!("{PREFIX}6e54d599052a235e853ea7475fbafc1cba7aa0436ec4a5f9cc48d08980541491"));
    assert_eq!(ns, namespace(Path::new(r"c:\synthetic\CAPYSIM"), &[&b"\t "[..], &token, b"\r\n"].concat(), luid).unwrap());
    assert_ne!(ns, namespace(path, &token, [1;8]).unwrap());
    assert_ne!(ns, namespace(Path::new(r"C:\Synthetic\other"), &token, luid).unwrap());
    assert_ne!(ns, namespace(path, &[b'y';80], luid).unwrap());
    assert!(namespace(path, b" \ttoo short ", luid).is_err());
}
#[test]
fn unknown_hello_availability_keeps_configured_protection_required() {
    for status in [None,Some(Availability::DeviceBusy),Some(Availability::Available)] {
        assert!(Availability::protection_required(true,status));
        assert!(!Availability::protection_required(false,status));
    }
    for status in [Availability::DeviceNotPresent, Availability::NotConfiguredForUser, Availability::DisabledByPolicy] {
        assert!(!Availability::protection_required(true,Some(status)));
    }
}
#[test]
fn unsolicited_and_failed_verification_never_publish() {
    let f = Fixture::new();
    assert!(serve::<Fake>(&f.session.name, ZERO, || panic!("attempt not reserved")).is_err());
    assert!(serve::<Fake>(&f.session.name, random().unwrap(), || panic!("wrong attempt")).is_err());
    assert!(f.session.locked());
    let mut fail = Fake::healthy();
    fail.fail = true;
    assert_eq!(f.start(fail).join().unwrap().unwrap_err().to_string(), "RetriesExhausted");
    assert!(f.published.pending());
    assert!(f.session.locked());
}

#[test]
fn manual_lock_and_session_boundary_during_hello_fence_late_verified_result() {
    for manual in [true,false] {
        let f = Fixture::new();
        let mut fake = Fake::healthy();
        fake.hold = true;
        let reached = fake.reached.clone();
        let retired = fake.retired.clone();
        let t = f.start(fake);
        let start = Instant::now();
        while !reached.load(Ordering::SeqCst) && start.elapsed() < Duration::from_secs(4) { thread::yield_now(); }
        assert!(reached.load(Ordering::SeqCst));
        if manual { f.session.revoke().unwrap(); } else { retired.store(true,Ordering::SeqCst); }
        assert!(t.join().unwrap().is_err());
        assert!(f.published.pending());
        assert!(!f.session.validate_grant(&f.id));
    }
}

#[test]
fn concurrent_challenges_survive_hub_restart_and_revoke_fences_reuse() {
    let f = Fixture::new();
    let t = f.start(Fake::healthy());
    f.published();
    let mut checks = Vec::new();
    for _ in 0..8 {
        let other_client = f.session.clone();
        checks.push(thread::spawn(move || other_client.current_grant()));
    }
    for c in checks { assert_eq!(c.join().unwrap(),Some(f.id)); }
    assert_eq!(f.session.verify_user_initiated().unwrap(),f.id); // existing grant; broker path is deliberately invalid
    assert!(!f.session.validate_grant(&random().unwrap()));
    let other = Fixture::new();
    assert!(!other.session.validate_grant(&f.id));
    other.session.revoke().unwrap();
    assert!(f.session.validate_grant(&f.id));
    f.session.revoke().unwrap();
    assert!(!f.session.validate_grant(&f.id));
    assert!(t.join().unwrap().is_err());
}
#[test]
fn boundary_after_grant_revokes_once_even_if_session_is_healthy_again() {
    let f = Fixture::new();
    let fake = Fake::healthy();
    let retired = fake.retired.clone();
    let t = f.start(fake);
    f.published();
    assert_eq!(f.session.current_grant(),Some(f.id));
    retired.store(true,Ordering::SeqCst);
    assert!(t.join().unwrap().is_err());
    retired.store(false,Ordering::SeqCst);
    assert!(f.session.locked());
    assert!(!f.session.validate_grant(&f.id));
    assert!(!f.cancel.pending());
}

#[test]
fn revoke_during_inflight_probe_fences_late_reply_even_after_new_grant() {
    let f = Fixture::new();
    let a = attempt(&f.session.name, f.id);
    let probe = Handle::event(&format!("{a}.probe"), false).unwrap();
    let observer = f.session.clone();
    let original = f.id;
    let pending = thread::spawn(move || observer.validate_grant(&original));
    assert_eq!(unsafe { WaitForSingleObject(probe.0, 5000) }, WAIT_OBJECT_0);
    let reply = Handle::open(&format!("{a}{}", hex(&f._map.read(true)))).unwrap().unwrap();
    f.session.revoke().unwrap();
    let next = Fixture::in_namespace(f.session.name.clone());
    let t = next.start(Fake::healthy());
    next.published();
    reply.signal().unwrap();
    assert!(!pending.join().unwrap());
    assert_eq!(f.session.current_grant(), Some(next.id));
    assert!(!f.session.validate_grant(&original));
    next.session.revoke().unwrap();
    assert!(t.join().unwrap().is_err());
}

#[test]
fn death_of_separate_broker_denies_even_with_open_probe_mapping_and_prior_reply() {
    let f = Fixture::new();
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args(["--exact","tests::synthetic_child_responder","--ignored"])
        .env("CAPY_SESSION_FIXTURE", &f.session.name)
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW).spawn().unwrap();
    f.published();
    let a = attempt(&f.session.name,f.id);
    let _probe = Handle::open(&format!("{a}.probe")).unwrap().unwrap();
    assert_eq!(f.session.current_grant(),Some(f.id));
    let old_challenge = f._map.read(true);
    let old = Handle::event(&format!("{a}{}",hex(&old_challenge)),true).unwrap();
    old.signal().unwrap();
    child.kill().unwrap();
    child.wait().unwrap();
    assert!(f.cancel.pending()); // abrupt death: no destructor signal
    assert!(!f.session.validate_grant(&f.id));
    assert_ne!(old_challenge, f._map.read(true));
}
#[test]
fn python_and_rust_can_challenge_and_revoke_each_others_brokers() {
    let project = std::env::var_os("CAPY_SESSION_PARITY_ROOT").map(PathBuf::from)
        .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().to_owned());
    let python = project.join("venv/Scripts/python.exe");
    let script = project.join("app/hello_session.py");
    assert!(python.is_file() && script.is_file(), "point CAPY_SESSION_PARITY_ROOT to the Capy checkout");
    let peer = |f: &Fixture, mode: &str| {
        Command::new(&python).args(["-I","-B","-c",include_str!("../tests/python_peer.py")])
            .arg(&script).arg(&f.session.name).arg(hex(&f.id)).arg(mode)
            .stdin(Stdio::null()).stdout(Stdio::null()).creation_flags(CREATE_NO_WINDOW).spawn().unwrap()
    };
    let f = Fixture::new();
    let t = f.start(Fake::healthy());
    f.published();
    assert!(peer(&f,"observer").wait().unwrap().success());
    assert!(t.join().unwrap().is_err());
    assert!(f.session.locked());
    let g = Fixture::new();
    let mut python_broker = peer(&g,"broker");
    g.published();
    assert_eq!(g.session.current_grant(), Some(g.id));
    assert_eq!(g.session.verify_user_initiated().unwrap(), g.id);
    assert!(g.session.validate_grant(&g.id));
    g.session.revoke().unwrap();
    assert!(python_broker.wait().unwrap().success());
    assert!(g.session.locked());
}

#[test]
#[ignore = "subprocess fixture invoked by death_of_separate_broker"]
fn synthetic_child_responder() {
    let name = std::env::var("CAPY_SESSION_FIXTURE").unwrap();
    let suffix = name.strip_prefix(TEST_PREFIX).unwrap();
    assert!(suffix.len() == 32 && suffix.bytes().all(|b| b.is_ascii_hexdigit()));
    let m = Mapping::open(&name).unwrap();
    let _ = serve(&name, m.read(false), || Ok(Fake::healthy()));
}
