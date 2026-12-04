//! Explicit local text and raster inference. Host authority and the child executable are never request parameters.
use super::{header_text, json, response, Session};
use axum::{body::{Body, Bytes}, extract::Request, http::StatusCode, response::Response};
use capy_model::{ChatMessage, ChatPart, PrivateEngine, Role};
use super::installed::Installed;
#[path="modelplan.rs"] mod modelplan;
#[path="shieldreview.rs"] pub(super) mod shieldreview;
use modelplan::Plan;
use capy_session::GrantId;
use futures_util::stream;
use serde_json::{json, Value};
use std::{io, net::{Ipv4Addr, TcpListener}, os::windows::{fs::MetadataExt, io::{AsHandle, AsRawHandle, FromRawHandle, OwnedHandle}, process::CommandExt},
          path::{Path, PathBuf}, process::{Child, Command, Stdio}, sync::{Arc, Mutex, mpsc as handoff, atomic::{AtomicU16, Ordering}}, thread, time::{Duration, Instant}};
use tokio::sync::{mpsc, watch, Semaphore};
use windows_sys::Win32::System::JobObjects::*;

trait Authority: Send + Sync {
    fn capture(&self) -> Option<GrantId>;
    fn valid(&self, id: &GrantId) -> bool;
}
impl Authority for Installed {
    fn capture(&self) -> Option<GrantId> { Installed::capture(self) }
    fn valid(&self, id: &GrantId) -> bool { Installed::valid(self, id) }
}

struct OwnedEngine { child: Child, port: u16, exe: PathBuf, plan: Plan, vision: bool, _job: OwnedHandle }
// Windows may take time to finish an NPU driver call after termination is requested.
static STOPPING_GENIE: Mutex<Option<OwnedHandle>> = Mutex::new(None);
fn permit_genie_launch() -> io::Result<()> {
    use windows_sys::Win32::System::Threading::WaitForSingleObject;
    let mut previous=STOPPING_GENIE.lock().map_err(|_|io::Error::other("model state unavailable"))?;
    if previous.as_ref().is_some_and(|h|unsafe {WaitForSingleObject(h.as_raw_handle(),0)}!=0) {
        return Err(io::ErrorKind::ResourceBusy.into());
    }
    previous.take();
    modelplan::available_for_genie()
}
impl Drop for OwnedEngine {
    fn drop(&mut self) {
        let _=self.child.kill();
        if matches!(self.plan,Plan::Genie{..}) {
            use windows_sys::Win32::System::Threading::WaitForSingleObject;
            if unsafe {WaitForSingleObject(self.child.as_raw_handle(),3000)} != 0 {
                if let Ok(handle)=self.child.as_handle().try_clone_to_owned() {
                    *STOPPING_GENIE.lock().unwrap_or_else(|e|e.into_inner())=Some(handle);
                }
            }
        } else {let _=self.child.wait();}
    }
}
impl OwnedEngine {
    fn spawn(mut command: Command, exe: PathBuf, port: u16) -> io::Result<Self> {
        // Only this request's new child can join the private kill-on-close job.
        let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if raw.is_null() { return Err(io::Error::last_os_error()); }
        let job = unsafe { OwnedHandle::from_raw_handle(raw) };
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if unsafe { SetInformationJobObject(raw, JobObjectExtendedLimitInformation,
            (&info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(), std::mem::size_of_val(&info) as u32) } == 0 {
            return Err(io::Error::last_os_error());
        }
        let child = command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null())
            .creation_flags(0x08000000 | 0x00004000).spawn()?; // no window, below normal priority
        let owned = Self { child, port, exe, plan: Plan::cpu(), vision: false, _job: job };
        if unsafe { AssignProcessToJobObject(raw, owned.child.as_raw_handle()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(owned)
    }
}

fn loopback_port() -> io::Result<u16> {
    Ok(TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?.local_addr()?.port())
}

fn installed_file(path: &Path) -> io::Result<()> {
    use std::path::{Component, Prefix};
    if !matches!(path.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_)))
        || !path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(io::Error::other("invalid installation"));
    }
    use std::os::windows::ffi::OsStrExt;
    #[link(name="kernel32")] extern "system" { fn GetDriveTypeW(root:*const u16)->u32; }
    let root=path.ancestors().last().ok_or_else(||io::Error::other("missing local drive"))?;
    let drive:Vec<_>=root.as_os_str().encode_wide().chain(Some(0)).collect();
    if !matches!(unsafe {GetDriveTypeW(drive.as_ptr())},2|3|6) {return Err(io::Error::other("nonlocal model drive"));}
    for ancestor in path.ancestors() {
        let meta = ancestor.symlink_metadata()?;
        // No reparse points, cloud recall flags, or offline fixtures.
        if meta.file_attributes() & (0x400 | 0x1000 | 0x40000 | 0x400000) != 0
            || (ancestor == path && !meta.is_file()) {
            return Err(io::Error::other("unavailable local engine"));
        }
    }
    Ok(())
}

fn launch(root: &Path, plan: &Plan, vision: bool) -> io::Result<OwnedEngine> {
    let (weights, projector) = modelplan::artifacts()?;
    installed_file(&weights)?;
    if vision || matches!(plan,Plan::Genie{..}) { installed_file(&projector)?; }
    if matches!(plan,Plan::Genie{..}) { permit_genie_launch()?; modelplan::verify_descriptor(&weights.with_file_name("geniex.json"))?; }
    let exe = match plan { Plan::Genie {..} => modelplan::genie_path()?, Plan::Cpu {..} => root.join("bin/llama-server.exe") };
    installed_file(&exe)?;
    let port = loopback_port()?;
    let mut cmd = Command::new(&exe);
    cmd.env_clear().current_dir(exe.parent().unwrap());
    if let Some(system) = std::env::var_os("SystemRoot") {
        cmd.env("SystemRoot", &system).env("PATH", PathBuf::from(system).join("System32"));
    }
    cmd.env("HF_HUB_OFFLINE","1");
    match plan {
        Plan::Cpu {threads,speculative} => {
            cmd.arg("-m").arg(&weights)
                .args(["--offline","--host","127.0.0.1","--port",&port.to_string(),"--alias",capy_model::MODEL,
                       "-c","8192","--threads",&threads.to_string(),"--parallel","1","--device","none","-ngl","0",
                       "--cache-ram","0","--no-warmup","--no-webui","--no-slots","--no-cache-prompt","--log-disable",
                       "--jinja","--reasoning","off","--chat-template-kwargs",r#"{"enable_thinking":false}"#]);
            if vision {cmd.arg("--mmproj").arg(&projector);}
            if *speculative {cmd.args(["--spec-type","ngram-simple"]);}
        }
        Plan::Genie {power,spec,keepalive} => {
            for key in ["USERPROFILE","LOCALAPPDATA","APPDATA","TEMP","TMP","ProgramData","WINDIR"] {
                if let Some(value)=std::env::var_os(key) {cmd.env(key,value);}
            }
            let cache=std::env::home_dir().ok_or_else(||io::Error::other("missing model profile"))?.join(".cache/geniex");
            cmd.env("GGML_HEXAGON_HOSTBUF","0").args(["serve","--data-dir"]).arg(cache)
                .args(["--host",&format!("127.0.0.1:{port}"),"--origins",&format!("http://127.0.0.1:{port}"),
                       "--model",capy_model::MODEL,"-c","npu","--vit-compute","CPU","--nctx","8192",
                       "--think=false","--skip-update","--log","none","--keepalive",&keepalive.to_string(),
                       "--spec-type",spec,"--power-mode",power]);
        }
    }
    let mut owned=OwnedEngine::spawn(cmd,exe,port)?;
    owned.plan=plan.clone();
    owned.vision=vision || matches!(plan,Plan::Genie{..});
    Ok(owned)
}

pub(super) struct LocalChat {
    policy: Arc<dyn Authority>,
    start: Box<dyn Fn(&Plan,bool) -> io::Result<OwnedEngine> + Send + Sync>,
    select: Box<dyn Fn() -> io::Result<Plan> + Send + Sync>,
    admission: Arc<Semaphore>,
    parked: Mutex<Option<Parked>>,
    idle_limit: Duration,
}

// Only the idle thread owns the child while parked. A caller can claim it once.
// Closing the control channel (including on host drop) releases the child.
struct Parked {
    grant: GrantId,
    plan: Plan,
    vision: bool,
    claim: handoff::Sender<handoff::Sender<OwnedEngine>>,
    worker: thread::JoinHandle<()>,
}

impl Drop for LocalChat {
    fn drop(&mut self) {
        // A normal host exit must finish releasing the mapped engine and DLLs.
        let slot = self.parked.get_mut().unwrap_or_else(|e| e.into_inner());
        if let Some(Parked {claim, worker, ..}) = slot.take() {
            drop(claim);
            let _ = worker.join();
        }
    }
}

impl LocalChat {
    pub(super) fn installed(host: Arc<Installed>) -> Self {
        let root = host.root().to_owned();
        let policy = host.clone();
        Self::new(host, move || modelplan::for_host(&policy), move |p,v| launch(&root,p,v), Duration::from_secs(60))
    }

    fn new(policy: Arc<dyn Authority>, select: impl Fn() -> io::Result<Plan> + Send + Sync + 'static,
           start: impl Fn(&Plan,bool) -> io::Result<OwnedEngine> + Send + Sync + 'static,
           idle_limit: Duration) -> Self {
        Self { policy, select: Box::new(select), start: Box::new(start), admission: Arc::new(Semaphore::new(1)),
               parked: Mutex::new(None), idle_limit }
    }

    fn checkout(&self, ticket: &Ticket, plan: &Plan, image: bool) -> io::Result<OwnedEngine> {
        let old = self.parked.lock().map_err(|_| io::Error::other("engine state unavailable"))?.take();
        if let Some(Parked {grant, plan: previous, vision, claim, worker}) = old {
            let (reply, rx) = handoff::channel();
            let requested = grant == ticket.id && &previous == plan && (!image || vision) && ticket.valid() && claim.send(reply).is_ok();
            drop(claim);
            // Reap the old child before accepting a different grant or launching its successor.
            let _ = worker.join();
            if requested {
                if let Ok(mut child) = rx.try_recv() {
                    if child.child.try_wait()?.is_none() { return Ok(child); }
                }
            }
        }
        if !ticket.valid() { return Err(io::ErrorKind::PermissionDenied.into()); }
        (self.start)(plan,image)
    }

    fn park(&self, mut owned: OwnedEngine, ticket: Ticket) {
        let deadline = Instant::now() + self.idle_limit;
        let grant = ticket.id;
        let plan = owned.plan.clone();
        let vision = owned.vision;
        let (claim, rx) = handoff::channel::<handoff::Sender<OwnedEngine>>();
        let worker = thread::Builder::new().name("capy-idle-model".into()).spawn(move || {
            while ticket.valid() && matches!(owned.child.try_wait(), Ok(None)) {
                let remaining = deadline.saturating_duration_since(Instant::now());
                if remaining.is_zero() { break; }
                match rx.recv_timeout(remaining.min(Duration::from_millis(250))) {
                    Ok(reply) => {
                        if ticket.valid() && Instant::now() < deadline { let _ = reply.send(owned); }
                        return;
                    }
                    Err(handoff::RecvTimeoutError::Disconnected) => break,
                    Err(handoff::RecvTimeoutError::Timeout) => {}
                }
            }
        });
        if let (Ok(worker), Ok(mut slot)) = (worker, self.parked.lock()) {
            *slot = Some(Parked {grant, plan, vision, claim, worker});
        }
    }
}

#[derive(Clone)]
struct Ticket { policy: Arc<dyn Authority>, id: GrantId, stop: watch::Receiver<bool> }
impl Ticket {
    fn valid(&self) -> bool { !*self.stop.borrow() && self.policy.valid(&self.id) }
    async fn confirm(&self) -> bool {
        let ticket = self.clone();
        tokio::task::spawn_blocking(move || ticket.valid()).await.unwrap_or(false)
    }
}

fn problem(status: StatusCode) -> Response {
    let value = match status {
        StatusCode::LOCKED => json!({"locked":true}),
        StatusCode::UNPROCESSABLE_ENTITY => json!({"error":"Choose explicit local chat with text or one inline picture."}),
        StatusCode::TOO_MANY_REQUESTS => json!({"error":"A local answer is already in progress."}),
        StatusCode::CONFLICT => json!({"error":"The local model is already in use by another engine. Try again when it is free."}),
        StatusCode::NOT_ACCEPTABLE => json!({"error":"The selected GenieX engine declined this inline picture. Local vision is available with llama.cpp."}),
        StatusCode::SERVICE_UNAVAILABLE => json!({"error":"The local model is unavailable."}),
        _ => json!({"error":"Invalid local chat request."}),
    };
    json(status, value)
}

struct Turn { role: Role, text: String, png: Option<Vec<u8>> }

fn conversation(body: &[u8], events: bool) -> Result<Vec<Turn>, StatusCode> {
    let value: Value = serde_json::from_slice(body).map_err(|_| StatusCode::BAD_REQUEST)?;
    let obj = value.as_object().ok_or(StatusCode::BAD_REQUEST)?;
    let unsupported = StatusCode::UNPROCESSABLE_ENTITY;
    if obj.keys().any(|k| !matches!(k.as_str(), "messages" | "local_only" | "deep" | "web" | "previous_turn" | "fresh"))
        || (events || obj.contains_key("local_only")) && obj.get("local_only") != Some(&Value::Bool(true))
        || ["web","deep"].iter().any(|k| obj.get(*k).is_some_and(|v| v.as_bool() != Some(false)))
        || obj.get("previous_turn").is_some_and(|v| !v.is_null())
        || obj.get("fresh").is_some_and(|v| !v.is_boolean()) { return Err(unsupported); }
    let rows = value["messages"].as_array().ok_or(StatusCode::BAD_REQUEST)?;
    if rows.is_empty() { return Err(StatusCode::BAD_REQUEST); }
    if rows.len() > 11 { return Err(StatusCode::PAYLOAD_TOO_LARGE); }
    let mut result = vec![Turn {role:Role::System, text:"Answer from this conversation and any attached picture. You have no access to the user's screen, stored records, tools, memory, or the web.".into(), png:None}];
    for (index,row) in rows.iter().enumerate() {
        if row.as_object().is_none_or(|o| o.len() != 2) { return Err(unsupported); }
        let role = match row["role"].as_str() { Some("user") => Role::User, Some("assistant") => Role::Assistant, _ => return Err(unsupported) };
        let (text,png) = if let Some(text)=row["content"].as_str() { (text,None) } else {
            let parts=row["content"].as_array().ok_or(unsupported)?;
            if parts.len()!=2 || role!=Role::User || index+1!=rows.len() {return Err(unsupported);}
            let text=parts.iter().find(|p|p["type"]=="text").ok_or(unsupported)?;
            let image=parts.iter().find(|p|p["type"]=="image_url").ok_or(unsupported)?;
            if [text,image].iter().any(|p| p.as_object().is_none_or(|o|o.len()!=2)) ||
                image["image_url"].as_object().is_none_or(|o|o.len()!=1) {return Err(unsupported);}
            let url=image["image_url"]["url"].as_str().ok_or(unsupported)?;
            (text["text"].as_str().ok_or(unsupported)?,Some(capy_model::normalize_inline_image(url).map_err(|_|unsupported)?))
        };
        if text.trim().is_empty() { return Err(StatusCode::BAD_REQUEST); }
        if text.chars().count() > 4000 { return Err(StatusCode::PAYLOAD_TOO_LARGE); }
        result.push(Turn {role,text:text.to_owned(),png});
    }
    if result.last().unwrap().png.is_none() && body.len()>96*1024 {return Err(StatusCode::PAYLOAD_TOO_LARGE);}
    if result.last().unwrap().role != Role::User { return Err(StatusCode::BAD_REQUEST); }
    Ok(result)
}

fn deliver(tx: &mpsc::Sender<Bytes>, mut frame: Bytes, ticket: &Ticket) -> io::Result<()> {
    let limit = std::time::Instant::now() + Duration::from_secs(5);
    loop {
        if !ticket.valid() { return Err(io::ErrorKind::PermissionDenied.into()); }
        match tx.try_send(frame) {
            Ok(()) => return Ok(()),
            Err(mpsc::error::TrySendError::Full(back)) if std::time::Instant::now() < limit => frame = back,
            Err(_) => return Err(io::ErrorKind::BrokenPipe.into()),
        }
        thread::sleep(Duration::from_millis(15));
    }
}

fn produce(chat: &LocalChat, ticket: &Ticket, tx: &mpsc::Sender<Bytes>, rows: Vec<Turn>, events: bool) -> io::Result<()> {
    let cancelled = || tx.is_closed() || *ticket.stop.borrow();
    let granted = || ticket.valid();
    if cancelled() || !granted() { return Err(io::ErrorKind::PermissionDenied.into()); }
    let started = std::time::Instant::now();
    let plan=(chat.select)()?;
    let owned = chat.checkout(ticket,&plan,rows.iter().any(|r|r.png.is_some()))?;
    let paths = [owned.exe.clone()];
    let engine = PrivateEngine { owner: owned.child.as_handle(), pid: owned.child.id(), port: owned.port, installed_engines: &paths };
    // Windows can report a short connect timeout while the new server binds its port.
    // Retry only the metadata probe; a private completion is dispatched exactly once.
    let deadline = Instant::now() + Duration::from_secs(90);
    let startup_cancelled = || cancelled() || Instant::now() >= deadline;
    loop {
        match capy_model::wait_private_ready(&engine, granted, startup_cancelled) {
            Err(e) if e.kind() == io::ErrorKind::TimedOut && !startup_cancelled() => continue,
            result => { result?; break; }
        }
    }
    let parts: Vec<_> = rows.iter().map(|row| {
        let mut p=vec![ChatPart::Text(&row.text)];
        if let Some(png)=&row.png {p.push(ChatPart::Png(png));}
        p
    }).collect();
    let messages: Vec<_> = rows.iter().zip(&parts).map(|(row,part)| ChatMessage {role:row.role,parts:part}).collect();
    capy_model::stream_hub_chat(&engine, &messages, granted, cancelled, |delta| {
        let frame = if events { json!({"t":delta}).to_string() + "\n" } else { delta.to_owned() };
        deliver(tx, Bytes::from(frame), ticket)
    }).map_err(|err| {
        if err.kind()==io::ErrorKind::InvalidInput && matches!(plan,Plan::Genie{..}) && rows.iter().any(|r|r.png.is_some()) {
            io::Error::new(io::ErrorKind::Unsupported,"selected engine declined picture")
        } else {err}
    })?;
    if events {
        let (backend,device,settings)=owned.plan.attribution();
        let work = json!({"model_work":{"model":capy_model::MODEL,"phase":"answer","backend":backend,
                           "device":device,"settings":settings,"context":8192,"ms":started.elapsed().as_millis() as u64}});
        deliver(tx, Bytes::from(work.to_string() + "\n"), ticket)?;
    }
    if !cancelled() && granted() { chat.park(owned, ticket.clone()); }
    Ok(())
}

pub(super) async fn handle(session: &Session, request: Request, events: bool) -> Response {
    let Some(chat) = session.local_chat.clone() else { return problem(StatusCode::LOCKED); };
    let policy = chat.policy.clone();
    let Some(id) = tokio::task::spawn_blocking(move || policy.capture()).await.ok().flatten() else { return problem(StatusCode::LOCKED); };
    let ticket = Ticket {policy:chat.policy.clone(), id, stop:session.stop.subscribe()};
    if *ticket.stop.borrow() { return problem(StatusCode::LOCKED); }
    let Ok(permit) = chat.admission.clone().try_acquire_owned() else { return problem(StatusCode::TOO_MANY_REQUESTS); };
    let h = request.headers();
    if request.uri().query().is_some() || h.contains_key("content-encoding") ||
        header_text(h,"content-type").and_then(|m|m.split(';').next()).is_none_or(|m|!m.trim().eq_ignore_ascii_case("application/json")) {
        return problem(StatusCode::UNSUPPORTED_MEDIA_TYPE);
    }
    let body = match tokio::time::timeout(Duration::from_secs(3), axum::body::to_bytes(request.into_body(), 3 * 1024 * 1024)).await {
        Ok(Ok(b)) => b, Ok(Err(_)) => return problem(StatusCode::PAYLOAD_TOO_LARGE), Err(_) => return problem(StatusCode::REQUEST_TIMEOUT),
    };
    if !ticket.confirm().await { return problem(StatusCode::LOCKED); }
    let rows = match tokio::task::spawn_blocking(move || conversation(&body,events)).await {
        Ok(Ok(rows))=>rows, Ok(Err(status))=>return problem(status), Err(_)=>return problem(StatusCode::SERVICE_UNAVAILABLE)
    };
    let (tx, mut rx) = mpsc::channel(1);
    let producer = ticket.clone();
    // Publish completion out of band so a stalled consumer cannot strand the owned engine.
    let terminal = Arc::new(AtomicU16::new(StatusCode::SERVICE_UNAVAILABLE.as_u16()));
    let outcome = terminal.clone();
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        let status = match produce(&chat, &producer, &tx, rows, events) {
            Ok(()) => StatusCode::OK,
            Err(_) if !producer.valid() => StatusCode::LOCKED,
            Err(err) if err.kind()==io::ErrorKind::ResourceBusy => StatusCode::CONFLICT,
            Err(err) if err.kind()==io::ErrorKind::Unsupported => StatusCode::NOT_ACCEPTABLE,
            Err(_) => StatusCode::SERVICE_UNAVAILABLE,
        };
        outcome.store(status.as_u16(), Ordering::Release);
    });
    let Some(first) = rx.recv().await else {
        return problem(StatusCode::from_u16(terminal.load(Ordering::Acquire)).unwrap_or(StatusCode::SERVICE_UNAVAILABLE));
    };
    if !ticket.confirm().await { return problem(StatusCode::LOCKED); }
    let chunks = stream::unfold((Some(first), Some(rx), ticket, terminal), |(first, rx, ticket, terminal)| async move {
        let mut rx = rx?;
        let frame = match first { Some(frame) => Some(frame), None => rx.recv().await };
        if ticket.confirm().await {
            if let Some(bytes) = frame { return Some((Ok(bytes), (None, Some(rx), ticket, terminal))); }
            if terminal.load(Ordering::Acquire) == StatusCode::OK.as_u16() { return None; }
        }
        Some((Err(io::Error::other("local chat interrupted")), (None, None, ticket, terminal)))
    });
    let mime = if events { "application/x-ndjson; charset=utf-8" } else { "text/plain; charset=utf-8" };
    let mut reply = response(StatusCode::OK, mime, Bytes::new());
    *reply.body_mut() = Body::from_stream(chunks);
    reply
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, io::{BufRead, BufReader, Read, Write},
              sync::{Mutex, atomic::{AtomicU8, AtomicUsize, Ordering}}, time::Instant};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    const TOKEN: &str = "synthetic_local_hub_session_0123456789";
    static NEXT: AtomicUsize = AtomicUsize::new(0);

    struct Fixture { path: PathBuf, generation: AtomicU8, children: Mutex<Vec<OwnedHandle>> }
    impl Fixture {
        fn new() -> Arc<Self> {
            let path = std::env::temp_dir().join(format!("capy-hub-chat-{}-{}", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir(&path).unwrap();
            Arc::new(Self { path, generation: 1.into(), children: Mutex::new(Vec::new()) })
        }
        fn session(self: &Arc<Self>, port: u16, mode: &'static str) -> Session {
            let fixture = self.clone();
            let start = move |plan:&Plan, vision:bool| {
                let port = loopback_port()?;
                let mut engine = if mode == "installed" {
                    launch(Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap(),plan,vision)?
                } else {
                    let exe = std::env::current_exe()?;
                    let mut cmd = Command::new(&exe);
                    cmd.args(["--exact", "chat::tests::engine_fixture", "--nocapture"]).env("CAPY_STUB_PORT", port.to_string())
                        .env("CAPY_STUB_DIR", &fixture.path).env("CAPY_STUB_MODE", mode);
                    OwnedEngine::spawn(cmd, exe, port)?
                };
                engine.plan=plan.clone();
                engine.vision=vision;
                fixture.children.lock().unwrap().push(engine.child.as_handle().try_clone_to_owned()?);
                Ok(engine)
            };
            let (stop, _rx) = watch::channel(false);
            let mut session = Session::new(port, TOKEN.into(), stop).unwrap();
            let idle = if mode == "expire" { Duration::from_millis(1500)  /* 350 ms expired a slow-starting engine under load */ } else { Duration::from_secs(60) };
            let prefs=self.clone();
            session.local_chat = Some(Arc::new(LocalChat::new(self.clone(), move || {
                if mode=="busy-genie" {return Err(io::ErrorKind::ResourceBusy.into());}
                if mode=="declines-picture" || mode=="change-plan" && prefs.path.join("switch").is_file() {
                    Ok(Plan::Genie { power:"balanced".into(),spec:"none".into(),keepalive:60 })
                } else { Ok(Plan::cpu()) }
            }, start, idle)));
            session
        }
        fn dead(&self) -> bool {
            use windows_sys::Win32::System::Threading::WaitForSingleObject;
            let handles = self.children.lock().unwrap();
            !handles.is_empty() && handles.iter().all(|h| unsafe { WaitForSingleObject(h.as_raw_handle(), 0) } == 0)
        }
    }
    impl Drop for Fixture { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.path); } }
    impl Authority for Fixture {
        fn capture(&self) -> Option<GrantId> {
            let generation = self.generation.load(Ordering::SeqCst);
            (generation > 0).then_some([generation; 16])
        }
        fn valid(&self, id: &GrantId) -> bool {
            !self.path.join("replace-grant").exists() && self.capture().as_ref() == Some(id)
        }
    }

    #[test]
    fn engine_fixture() {
        let Ok(port) = std::env::var("CAPY_STUB_PORT") else { return; };
        let dir = PathBuf::from(std::env::var_os("CAPY_STUB_DIR").unwrap());
        let mode = std::env::var("CAPY_STUB_MODE").unwrap();
        if mode == "slow-ready" { thread::sleep(Duration::from_millis(1200)); }
        if mode == "died-starting" { return; }
        let server = TcpListener::bind((Ipv4Addr::LOCALHOST, port.parse::<u16>().unwrap())).unwrap();
        for peer in server.incoming() {
            let mut peer = peer.unwrap();
            peer.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            let mut reader = BufReader::new(&peer);
            let mut first = String::new();
            reader.read_line(&mut first).unwrap();
            if first.is_empty() { continue; }
            let mut length = 0;
            loop {
                let mut field = String::new();
                assert!(reader.read_line(&mut field).unwrap() > 0);
                if field == "\r\n" { break; }
                if let Some(n) = field.strip_prefix("Content-Length: ") { length = n.trim().parse().unwrap(); }
            }
            if first.starts_with("GET /v1/models ") {
                if mode == "slow-ready" && !dir.join("loading").exists() {
                    fs::write(dir.join("loading"), []).unwrap();
                    peer.write_all(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n").unwrap();
                    continue;
                }
                let model = if mode == "wrong-model" { "unexpected" } else { capy_model::MODEL };
                let data = json!({"data":[{"id":model}]}).to_string();
                if mode == "revoke-ready" { fs::write(dir.join("replace-grant"), []).unwrap(); }
                let _ = write!(peer,"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{data}",data.len());
                continue;
            }
            assert!(first.starts_with("POST /v1/chat/completions ") && length < 100_000);
            let mut data = vec![0; length];
            reader.read_exact(&mut data).unwrap();
            let body: Value = serde_json::from_slice(&data).unwrap();
            assert_eq!(body["model"],capy_model::MODEL);
            assert_eq!(body["messages"][0]["role"], "system");
            assert_eq!(body["temperature"],0.6);
            assert_eq!(body["max_tokens"],900);
            if matches!(mode.as_str(),"vision"|"declines-picture") {
                let parts=body["messages"][1]["content"].as_array().unwrap();
                assert_eq!(parts[0],json!({"type":"text","text":"Synthetic question?"}));
                assert!(parts[1]["image_url"]["url"].as_str().unwrap().starts_with("data:image/png;base64,"));
            } else { assert_eq!(body["messages"][1]["content"],"Synthetic question?"); }
            fs::write(dir.join("private-post"), []).unwrap();
            if mode == "died-after-post" { return; }
            if mode == "declines-picture" {
                peer.write_all(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n").unwrap();
                continue;
            }
            peer.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n").unwrap();
            if mode == "stall" {
                // Stay silent until the client actually disconnects, even on a busy test host.
                peer.set_read_timeout(None).unwrap();
                let _ = peer.read(&mut [0u8]);
                continue;
            }
            for word in ["Measured ", "reply."] {
                let delta = json!({"model":capy_model::MODEL, "choices":[{"delta":{"content":word}}]});
                if write!(peer, "data: {delta}\n\n").is_err() { break; }
            }
            let _ = peer.write_all(b"data: [DONE]\n\n");
        }
    }

    fn input(text: &str) -> Value {
        json!({"messages":[{"role":"user","content":text}], "local_only":true,
               "fresh":true,"previous_turn":null,"web":false,"deep":false})
    }
    fn request(v: Value) -> Request {
        Request::builder().method("POST").uri("/api/webchat").header("content-type","application/json")
            .body(Body::from(v.to_string())).unwrap()
    }
    async fn wait_for(mut condition: impl FnMut() -> bool) {
        tokio::time::timeout(Duration::from_secs(7), async {
            while !condition() { tokio::time::sleep(Duration::from_millis(20)).await; }
        }).await.expect("fixture condition timed out");
    }
    async fn start_http(f: &Arc<Fixture>, mode: &'static str) -> (u16, tokio::task::JoinHandle<()>) {
        let socket = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST,0)).await.unwrap();
        let port = socket.local_addr().unwrap().port();
        let session = if mode == "standalone" {
            Session::new(port, TOKEN.into(), watch::channel(false).0).unwrap()
        } else { f.session(port, mode) };
        let router = crate::router(session);
        (port,tokio::spawn(async move { axum::serve(socket,router).await.unwrap(); }))
    }
    async fn post(port:u16,body:Value,path:&str)->tokio::net::TcpStream {
        post_with(port, body, path, &format!("X-MyRecall-Token: {TOKEN}\r\nX-MyRecall: 1\r\n")).await
    }
    async fn post_with(port:u16,body:Value,path:&str,headers:&str)->tokio::net::TcpStream {
        let mut socket = tokio::net::TcpStream::connect((Ipv4Addr::LOCALHOST,port)).await.unwrap();
        let body = body.to_string();
        let head = format!("POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{headers}Content-Type: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n",body.len());
        socket.write_all((head + &body).as_bytes()).await.unwrap();
        socket
    }
    async fn wire(port:u16,body:Value,path:&str)->(String,Vec<u8>) {
        let mut socket = post(port,body,path).await;
        let mut bytes = Vec::new();
        tokio::time::timeout(Duration::from_secs(175),socket.read_to_end(&mut bytes)).await.unwrap().unwrap();
        let end = bytes.windows(4).position(|w|w == b"\r\n\r\n").unwrap();
        let headers = String::from_utf8(bytes[..end].to_vec()).unwrap();
        let mut body = &bytes[end+4..];
        if !headers.to_lowercase().contains("transfer-encoding: chunked") { return (headers,body.to_vec()); }
        let mut frames = Vec::new();
        loop {
            let n = body.windows(2).position(|w| w == b"\r\n").unwrap();
            let size = usize::from_str_radix(std::str::from_utf8(&body[..n]).unwrap(),16).unwrap();
            if size == 0 { break; }
            frames.extend_from_slice(&body[n+2..n+2+size]);
            body = &body[n+size+4..];
        }
        (headers,frames)
    }

    #[tokio::test]
    async fn locked_or_mixed_never_launches() {
        let f = Fixture::new();
        let session = f.session(1,"unused");
        f.generation.store(0, Ordering::SeqCst);
        assert_eq!(handle(&session,request(input("Synthetic question?")),true).await.status(),423);
        f.generation.store(2, Ordering::SeqCst);
        for patch in [json!({"deep":true}), json!({"web":true}), json!({"previous_turn":"source"}),
                      json!({"local_only":false}), json!({"source":"clipboard"}),
                      json!({"messages":[{"role":"system","content":"bad"}]}),
                      json!({"messages":[{"role":"user","content":[{"type":"image_url"}]}]})] {
            let mut v = input("Synthetic question?");
            v.as_object_mut().unwrap().extend(patch.as_object().unwrap().clone());
            assert_eq!(handle(&session,request(v),true).await.status(),422);
        }
        assert_eq!(handle(&session,request(json!({"messages":[{"role":"user","content":"test"}]})),true).await.status(),422);
        assert!(f.children.lock().unwrap().is_empty());
    }

    #[tokio::test(flavor="multi_thread", worker_threads=2)]
    async fn authenticated_http_denials_start_no_engine() {
        let f = Fixture::new();
        let (port, server) = start_http(&f, "answer").await;
        let cookie = format!("Cookie: capy_native_{port}={TOKEN}\r\n");
        for headers in [cookie.clone(), "X-MyRecall: 1\r\n".into(), format!("{cookie}X-MyRecall: 1\r\nOrigin: https://untrusted.invalid\r\n")] {
            let mut peer = post_with(port, input("Synthetic question?"), "/api/webchat", &headers).await;
            let mut reply = Vec::new();
            peer.read_to_end(&mut reply).await.unwrap();
            assert!(reply.starts_with(b"HTTP/1.1 403"));
        }
        let mut mixed = input("Synthetic question?");
        mixed["web"] = json!(true);
        assert!(wire(port, mixed, "/api/webchat").await.0.starts_with("HTTP/1.1 422"));
        f.generation.store(0, Ordering::SeqCst);
        assert!(wire(port, input("Synthetic question?"), "/api/webchat").await.0.starts_with("HTTP/1.1 423"));
        assert!(f.children.lock().unwrap().is_empty());
        server.abort();
        let (port, server) = start_http(&f, "busy-genie").await;
        f.generation.store(2, Ordering::SeqCst);
        assert!(wire(port,input("Synthetic question?"),"/api/chat").await.0.starts_with("HTTP/1.1 409"));
        assert!(f.children.lock().unwrap().is_empty());
        server.abort();
        let (port, server) = start_http(&f, "standalone").await;
        for path in ["/api/chat", "/api/webchat"] {
            assert!(wire(port, input("Synthetic question?"), path).await.0.starts_with("HTTP/1.1 423"));
        }
        server.abort();
    }

    #[tokio::test(flavor="multi_thread", worker_threads=2)]
    async fn startup_retries_loading_but_never_replays_chat() {
        for mode in ["slow-ready", "wrong-model", "died-starting", "died-after-post"] {
            let f = Fixture::new();
            let (port, server) = start_http(&f, mode).await;
            let (headers, body) = wire(port, input("Synthetic question?"), "/api/chat").await;
            if mode == "slow-ready" {
                assert_eq!(body, b"Measured reply.");
                assert!(f.path.join("loading").exists());
            } else {
                assert!(headers.starts_with("HTTP/1.1 503"), "{mode}");
                wait_for(|| f.dead()).await;
            }
            assert_eq!(f.path.join("private-post").exists(), matches!(mode, "slow-ready" | "died-after-post"));
            assert_eq!(f.children.lock().unwrap().len(), 1);
            server.abort();
            wait_for(|| f.dead()).await;
        }
    }

    #[tokio::test]
    async fn replaces_grant_before_private_dispatch() {
        let f = Fixture::new();
        let session = f.session(1,"revoke-ready");
        let res = handle(&session,request(input("Synthetic question?")),true).await;
        assert_eq!(res.status(),423);
        assert!(!f.path.join("private-post").exists());
        wait_for(||f.dead()).await;
    }

    #[tokio::test]
    async fn queued_delta_is_fenced_at_delivery() {
        let f=Fixture::new(); let session=f.session(1,"answer");
        let res=handle(&session,request(input("Synthetic question?")),true).await;
        assert_eq!(res.status(),200);
        f.generation.store(2,Ordering::SeqCst);
        assert!(axum::body::to_bytes(res.into_body(),65_536).await.is_err());
        wait_for(||f.dead()).await;
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    async fn disconnect_during_silent_model_cancels_and_reaps_child() {
        let f=Fixture::new(); let (port,server)=start_http(&f,"stall").await;
        let socket=post(port,input("Synthetic question?"),"/api/webchat").await;
        wait_for(||f.path.join("private-post").exists()).await;
        assert!(wire(port, input("Synthetic question?"), "/api/chat").await.0.starts_with("HTTP/1.1 429"));
        drop(socket);
        wait_for(||f.dead()).await;
        server.abort();
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    async fn actual_http_streams_browser_events_and_plain_text() {
        let f=Fixture::new(); let (port,server)=start_http(&f,"answer").await;
        let (headers,data)=wire(port,input("Synthetic question?"),"/api/webchat").await;
        assert!(headers.starts_with("HTTP/1.1 200") && headers.contains("application/x-ndjson"));
        let records: Vec<Value> = std::str::from_utf8(&data).unwrap().lines().map(|s|serde_json::from_str(s).unwrap()).collect();
        assert_eq!(records[0],json!({"t":"Measured "})); assert_eq!(records[1],json!({"t":"reply."}));
        assert_eq!(records[2]["model_work"]["device"],"CPU");
        let (_,text)=wire(port,input("Synthetic question?"),"/api/chat").await;
        assert_eq!(text,b"Measured reply.");
        assert_eq!(f.children.lock().unwrap().len(), 1, "both routes must use the same warm engine");
        server.abort();
        wait_for(|| f.dead()).await;
    }

    #[tokio::test(flavor="multi_thread", worker_threads=2)]
    async fn idle_expiry_shutdown_and_replaced_grants_reap() {
        for mode in ["expire", "shutdown", "lock", "replace"] {
            let f = Fixture::new();
            let (port, server) = start_http(&f, mode).await;
            let (_, body) = wire(port, input("Synthetic question?"), "/api/chat").await;
            assert_eq!(body, b"Measured reply.");
            assert!(!f.dead());
            match mode {
                "shutdown" => { assert!(wire(port, json!({}), "/api/shutdown").await.0.starts_with("HTTP/1.1 200")); }
                "lock" => { f.generation.store(0, Ordering::SeqCst); }
                "replace" => { f.generation.store(2, Ordering::SeqCst); }
                _ => {}
            }
            wait_for(|| f.dead()).await;
            let (headers, _) = wire(port, input("Synthetic question?"), "/api/chat").await;
            let denied = matches!(mode, "shutdown" | "lock");
            assert!(headers.starts_with(if denied { "HTTP/1.1 423" } else { "HTTP/1.1 200" }));
            assert_eq!(f.children.lock().unwrap().len(), if denied { 1 } else { 2 });
            server.abort();
            wait_for(|| f.dead()).await;
        }
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    async fn normalized_raster_uses_the_ordinary_route() {
        let f=Fixture::new();
        let (p,server)=start_http(&f,"vision").await;
        let mut v=input("Synthetic question?");
        for (url,status) in [("https://outside.invalid/test.png","422"),("file:///C:/test.png","422"),
                             ("data:image/png;base64,AAAA","422"),
                             (include_str!("../../model/fixtures/picture.data-url").trim(),"200")] {
            v["messages"][0]["content"]=json!([{"type":"text","text":"Synthetic question?"},{"type":"image_url","image_url":{"url":url}}]);
            let (headers,_)=wire(p,v.clone(),"/api/webchat").await;
            assert!(headers.starts_with(&format!("HTTP/1.1 {status}")));
            if status=="422" {assert!(f.children.lock().unwrap().is_empty());}
        }
        assert!(f.path.join("private-post").is_file());
        server.abort();
        wait_for(||f.dead()).await;
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    async fn engine_picture_refusal_is_actionable_without_replay() {
        let f=Fixture::new();
        let (p,server)=start_http(&f,"declines-picture").await;
        let mut v=input("Synthetic question?");
        v["messages"][0]["content"]=json!([{"type":"text","text":"Synthetic question?"},
            {"type":"image_url","image_url":{"url":include_str!("../../model/fixtures/picture.data-url").trim()}}]);
        let (headers,body)=wire(p,v,"/api/webchat").await;
        assert!(headers.starts_with("HTTP/1.1 406"));
        assert!(serde_json::from_slice::<Value>(&body).unwrap()["error"].as_str().unwrap().contains("llama.cpp"));
        assert_eq!(f.children.lock().unwrap().len(),1);
        wait_for(||f.dead()).await;
        server.abort();
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    async fn changing_policy_replaces_only_the_owned_idle_model() {
        let f=Fixture::new();
        let (p,server)=start_http(&f,"change-plan").await;
        assert_eq!(wire(p,input("Synthetic question?"),"/api/chat").await.1,b"Measured reply.");
        fs::write(f.path.join("switch"),[]).unwrap();
        let (_,bytes)=wire(p,input("Synthetic question?"),"/api/webchat").await;
        let last:Value=serde_json::from_str(std::str::from_utf8(&bytes).unwrap().lines().last().unwrap()).unwrap();
        assert_eq!(last["model_work"]["backend"],"geniex");
        let handles=f.children.lock().unwrap();
        assert_eq!(handles.len(),2);
        assert_eq!(unsafe {windows_sys::Win32::System::Threading::WaitForSingleObject(handles[0].as_raw_handle(),0)},0);
        drop(handles);
        server.abort();
        wait_for(||f.dead()).await;
    }

    #[test]
    fn host_drop_waits_for_parked_child_exit() {
        let f = Fixture::new();
        let mut session = f.session(1, "answer");
        let chat = session.local_chat.take().unwrap();
        let ticket = Ticket {policy: f.clone(), id: f.capture().unwrap(), stop: session.stop.subscribe()};
        chat.park((chat.start)(&Plan::cpu(),false).unwrap(), ticket);
        assert!(!f.dead());
        drop(chat);
        assert!(f.dead());
    }

    #[tokio::test(flavor="multi_thread", worker_threads=2)]
    async fn crashed_warm_child_replaced_on_next_request() {
        let f = Fixture::new();
        let (port, server) = start_http(&f, "answer").await;
        let (_, first) = wire(port, input("Synthetic question?"), "/api/chat").await;
        assert_eq!(first, b"Measured reply.");
        {
            let handles = f.children.lock().unwrap();
            // This handle is a duplicate of our synthetic child, never a discovered PID.
            assert_ne!(unsafe { windows_sys::Win32::System::Threading::TerminateProcess(handles[0].as_raw_handle(), 17) }, 0);
        }
        wait_for(|| f.dead()).await;
        let (_, second) = wire(port, input("Synthetic question?"), "/api/chat").await;
        assert_eq!(second, first);
        assert_eq!(f.children.lock().unwrap().len(), 2);
        server.abort();
        wait_for(|| f.dead()).await;
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    #[ignore="uses a separate owned CPU process with the installed Gemma weights"]
    async fn installed_gemma_synthetic_sentence() {
        let f=Fixture::new(); let (port,server)=start_http(&f,"installed").await;
        let sentence = "The blue canoe is ready for the clipboard test.";
        for pass in ["cold", "warm"] {
            let now = Instant::now();
            let (headers,data) = wire(port,input(&format!("Repeat this sentence exactly, without commentary: {sentence}")),"/api/webchat").await;
            assert!(headers.starts_with("HTTP/1.1 200"), "local HTTP status {}",headers.lines().next().unwrap());
            let rows: Vec<Value> = std::str::from_utf8(&data).unwrap().lines().map(|l|serde_json::from_str(l).unwrap()).collect();
            let answer: String = rows.iter().filter_map(|r|r["t"].as_str()).collect();
            assert!(answer.contains(sentence), "synthetic sentence missing");
            assert_eq!(rows.last().unwrap()["model_work"]["model"], capy_model::MODEL);
            assert_eq!(f.children.lock().unwrap().len(), 1);
            println!("Installed CPU synthetic HTTP {pass} request: {} ms", now.elapsed().as_millis());
        }
        server.abort();
        wait_for(|| f.dead()).await;
    }
}

