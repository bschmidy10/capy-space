use crate::{
    api::{self, Api},
    job::ChildJob, model::{Action, Backoff, Events, Notice, quiet},
};
use serde_json::{json, Value};
use std::{
    collections::VecDeque, fs::OpenOptions, io::Write,
    net::{Ipv4Addr, TcpListener},
    os::windows::process::CommandExt, path::PathBuf,
    process::{Command, Stdio},
    sync::{
        Arc, Mutex,
        mpsc::{self, Receiver, RecvTimeoutError, Sender, SyncSender},
    },
    thread, time::{Duration, Instant},
};

#[derive(Default)]
pub struct State {
    pub status: Value,
    pub stopped: bool,
    pub exit: bool,
    pub notices: VecDeque<Notice>,
    silent: bool,
}
impl State {
    fn notice(&mut self, n: Notice) {
        if !self.silent && self.notices.len() < 32 {
            self.notices.push_back(n);
        }
    }
}
pub type Shared = Arc<Mutex<State>>;
#[derive(Clone)]
pub struct UiAction {
    pub menu: SyncSender<Action>,
    pub control: Sender<Control>,
}
impl UiAction {
    pub fn send(&self, action: Action) {
        match action {
            Action::Quit => { let _ = self.control.send(Control::Quit); }
            Action::Restart => {
                let _ = self.control.send(Control::Restart);
            }
            other => { let _ = self.menu.try_send(other); }
        }
    }
}

#[derive(Clone)]
pub struct Setup {
    pub root: PathBuf,
    pub api: Api,
    pub exe: PathBuf,
    pub service: PathBuf,
    pub grace: Duration,
}
impl Setup {
    pub fn installed(root: PathBuf) -> std::io::Result<Self> {
        let api = Api::new(root.clone(), api::port(&root)?);
        Ok(Self {
                exe: root.join("venv/Scripts/pythonw.exe"),
                service: root.join("app/myrecall.py"),
                api,
                root,
                grace: Duration::from_secs(10),
            })
    }
    fn overlay(&self, verb: &str) {
        // Reuse the launcher's host selection, Active Overlay preference, classic mode and exact IPC checks.
        let child =
            Command::new(&self.exe).arg(self.root.join("app/launch.py")).args(["--tray-action",
                                                verb]).current_dir(&self.root).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).creation_flags(0x08000000).spawn();
        if verb == "quit" {
            if let Ok(mut child) = child {
                let deadline = Instant::now() + Duration::from_secs(8);
                while matches!(child.try_wait(), Ok(None)) {
                    if Instant::now() >= deadline {
                        let _ = child.kill();
                        let _ = child.wait();
                        break;
                    }
                    thread::sleep(Duration::from_millis(25));
                }
            }
        }
    }
    fn log(&self, event: &str) {
        if let Ok(mut file) =
                OpenOptions::new().append(true).create(true).open(self.root.join("data/tray.log"))
            {
            let t =
                std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs();
            let _ = writeln!(file,"{t} {event}");
        }
    }
}
pub fn instance(port: u16) -> std::io::Result<TcpListener> {
    TcpListener::bind((Ipv4Addr::LOCALHOST, port))
}

#[derive(Clone,Copy)]
pub enum Control { Restart, Quit, }

pub fn supervise(cfg: Setup, rx: Receiver<Control>, shared: Shared) {
    // Dropping a generation revokes authority before the process job is released.
    let mut child: Option<(crate::peer::Registration, ChildJob)> = None;
    let mut when = Some(Instant::now());
    let mut history = Backoff::default();
    loop {
        match rx.recv_timeout(Duration::from_millis(100)) {
            Ok(cmd) => {
                if matches!(cmd,Control::Quit) { cfg.overlay("quit"); }
                if let Some((_registration, proc)) = child.take() {
                    proc.stop(||
                            {
                                let _ = cfg.api.request("/api/shutdown", Some(&json!({})));
                            }, cfg.grace);
                }
                if matches!(cmd,Control::Quit) { break; }
                history = Backoff::default();
                when = Some(Instant::now());
                shared.lock().unwrap().stopped = false;
                continue; // process another queued control before launching
            }
            Err(RecvTimeoutError::Disconnected) => break,
            Err(RecvTimeoutError::Timeout) => {}
        }
        let failure =
            if let Some((_, proc)) = &child {
                match proc.wait(Duration::ZERO) {
                    Ok(None) => continue,
                    Ok(Some(0)) => break,
                    Ok(Some(code)) =>
                        format!("myrecall.py exited with code {code}"),
                    Err(_) => "service process wait failed".to_string(),
                }
            } else if when.is_some_and(|t| Instant::now() >= t) {
                match ChildJob::spawn(&cfg.exe, &cfg.service, &cfg.root).and_then(|proc| {
                    let pin = cfg.api.authority.register(&proc, &cfg.exe, &cfg.service)?;
                    Ok((pin, proc))
                }) {
                    Ok(proc) => { child = Some(proc); continue; }
                    Err(_) =>
                        "could not start the installed service".to_string(),
                }
            } else { continue; };
        child.take();
        cfg.log(&failure);
        let now = Instant::now();
        when = history.next(now).map(|delay| now + delay);
        if when.is_none() {
            let mut s = shared.lock().unwrap();
            s.stopped = true;
            s.notice(("Capy Space keeps crashing".into(),
                    "Stopped restarting it. Use 'Restart Capy Space' in the tray menu, or check MyRecall\\data\\myrecall.log.".into()));
        }
    }
    shared.lock().unwrap().exit = true;
}

fn read_status(api: &Api, shared: &Shared, events: &mut Events) {
    let status =
        api.request("/api/status",
                        None).ok().filter(|s|
                    s["paused"].is_boolean() &&
                        s["frames"].is_u64()).unwrap_or(Value::Null);
    let mut state = shared.lock().unwrap();
    if !status.is_null() {
        state.silent = quiet(&status);
        if state.silent { state.notices.clear(); }
        for notice in events.update(&status) { state.notice(notice); }
    }
    state.status = status;
}

pub fn interact(cfg: Setup, shared: Shared, commands: Receiver<Action>,
    probes: Arc<TcpListener>) {
    let mut events = Events::default();
    let mut next = Instant::now();
    loop {
        if shared.lock().unwrap().exit { break; }
        // A connect-and-close probe is the established launch.py ownership check.
        // Drain the backlog without reading client data or accepting commands.
        for _ in 0..16 { if probes.accept().is_err() { break; } }
        if Instant::now() >= next {
            read_status(&cfg.api, &shared, &mut events);
            next = Instant::now() + Duration::from_secs(5);
        }
        let wait =
            next.saturating_duration_since(Instant::now()).min(Duration::from_millis(250));
        let action =
            match commands.recv_timeout(wait) {
                Ok(a) => a,
                Err(RecvTimeoutError::Timeout) => continue,
                Err(RecvTimeoutError::Disconnected) => break,
            };
        use Action::*;
        match action {
            Quit | Restart => continue,
            Click => { let _ = api::helper(18201, "clicktodo"); }
            Captions => { let _ = api::helper(18202, "toggle"); }
            Open | Report => cfg.overlay("home"),
            Clipboard => cfg.overlay("clipboard"),
            Meetings => cfg.overlay("meetings"),
            Prefs => cfg.overlay("prefs"),
            _ => {}
        }
        if let Some((path, body)) = action.post() {
            let reply = cfg.api.request(path, Some(&body)).ok();
            read_status(&cfg.api, &shared, &mut events);
            let msg =
                match action {
                    StartMeeting if
                        reply.as_ref().is_some_and(|v| v["recording"] == true) =>
                        "Listening to your mic and this PC's sound. Nothing is sent anywhere. Let people know their words are being transcribed.",
                    StartMeeting => "Couldn't start - check the microphone.",
                    StopMeeting if reply.is_some() =>
                        "Stopped. Writing your notes on the NPU…",
                    _ => continue,
                };
            shared.lock().unwrap().notice(("Meeting notes".into(),
                    msg.into()));
        }
    }
}

pub fn run(cfg: Setup) -> std::io::Result<()> {
    run_on(cfg, 18204, crate::shell::run)
}

pub(crate) fn run_on(cfg: Setup, port: u16,
    shell: impl FnOnce(Shared, UiAction) -> std::io::Result<()>)
    -> std::io::Result<()> {
    let lock =
        match instance(port) {
            Ok(l) => l,
            Err(e) if e.kind() == std::io::ErrorKind::AddrInUse =>
                return Ok(()),
            Err(e) => return Err(e),
        };
    run_owned(cfg, Arc::new(lock), shell)
}

pub(crate) fn run_owned(
    cfg: Setup,
    lock: Arc<TcpListener>,
    shell: impl FnOnce(Shared, UiAction) -> std::io::Result<()>,
) -> std::io::Result<()> {
    // If the service was launched independently it already owns the user's session.
    if cfg.api.existing_service()? {
        return Ok(());
    }
    std::fs::create_dir_all(cfg.root.join("data"))?;
    // Share the bound socket itself. Winsock duplicates can have a different blocking mode.
    lock.set_nonblocking(true)?;
    let probes = Arc::clone(&lock);
    let state = Shared::default();
    let (tx, rx) = mpsc::sync_channel(32);
    let (ctl, control) = mpsc::channel();
    let watch =
        {
            let (cfg, state) = (cfg.clone(), state.clone());
            thread::spawn(move || supervise(cfg, control, state))
        };
    let worker =
        {
            let state = state.clone();
            thread::spawn(move || interact(cfg, state, rx, probes))
        };
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        shell(state, UiAction { menu: tx, control: ctl.clone() })
    }));
    let _ = ctl.send(Control::Quit);
    let owner = watch.join();
    let actions = worker.join();
    match result {
        Err(panic) => std::panic::resume_unwind(panic),
        Ok(_) if owner.is_err() || actions.is_err() => Err(std::io::Error::other("tray worker exited unexpectedly")),
        Ok(result) => result,
    }
}
