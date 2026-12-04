//! Grant-bound clipboard access on the pinned installation.
#[path="clips_runtime.rs"] mod runtime;
#[allow(unused_imports)] pub(super) use runtime::{attachment, ClipAttachment, start_watcher};
use super::{installed::Installed, json, response};
use axum::{body::{Body, Bytes}, extract::Request, http::{header, HeaderValue, Method, StatusCode}, response::Response};
use capy_clipboard::{manager, query::{self, Connection, Error, Manager}};
use serde_json::{json, Value};
use std::{fs::{File,OpenOptions}, io, os::windows::{fs::{MetadataExt,OpenOptionsExt}, io::AsRawHandle},
    path::{Path, PathBuf}, sync::Arc};
use tokio::sync::Semaphore;

/// Explicit lifecycle entry point for the designated capture owner.
impl super::Session {
    pub fn start_clipboard_watcher(&self)->io::Result<std::thread::JoinHandle<()>> {
        let host=self.installed.clone().ok_or_else(||io::Error::other("An installed session is required."))?;
        start_watcher(host,self.stop.subscribe())
    }
}

static READERS:Semaphore=Semaphore::const_new(4);
static IMAGE:Semaphore=Semaphore::const_new(1);
static WRITER:Semaphore=Semaphore::const_new(1);
const MANAGER:&str="/api/clips/manager";

pub(super) fn matches_write(path:&str) -> bool { manager::route(path).is_some() || capy_clipboard::transfer::route(path) }

fn image_id(path:&str) -> Option<&str> {
    path.strip_prefix("/api/clips/")?.strip_suffix("/image").filter(|s| !s.is_empty() && s.bytes().all(|c|c.is_ascii_digit()))
}
pub(super) fn matches(path:&str) -> bool {path==MANAGER || path=="/api/clips" || image_id(path).is_some()}

fn fields(query:&str) -> Result<Vec<(String,String)>,Error> {
    if query.len()>4096 {return Err(Error::Arguments);}
    let mut pairs=Vec::new();
    for raw in query.split('&').filter(|p| !p.is_empty()) {
        let (k,v)=raw.split_once('=').unwrap_or((raw,""));
        pairs.push((super::decoded(k).ok_or(Error::Arguments)?,super::decoded(v).ok_or(Error::Arguments)?));
    }
    Ok(pairs)
}

enum Route { Manager(Manager), List(String), Image(i64) }
impl Route {
    fn parse(path:&str, query:&str) -> Result<Self,Error> {
        let args=fields(query)?;
        if path==MANAGER {return Ok(Self::Manager(Manager::parse(&args)?));}
        if path=="/api/clips" {
            return match args.as_slice() {
                []=>Ok(Self::List(String::new())),
                [(k,v)] if k=="q" && v.chars().count()<=300 && !v.contains('\0')=>Ok(Self::List(v.clone())),
                _=>Err(Error::Arguments),
            };
        }
        if !args.is_empty() {return Err(Error::Arguments);}
        Ok(Self::Image(query::number(image_id(path).ok_or(Error::Arguments)?,1,i64::MAX)?))
    }
}

#[repr(C)]
#[derive(Default)]
struct FileInfo {attributes:u32, times:[u32;6], volume:u32,size_high:u32,size_low:u32,links:u32,index:[u32;2]}
#[link(name="kernel32")]
extern "system" { fn GetFileInformationByHandle(handle:*mut std::ffi::c_void,info:*mut FileInfo)->i32; }

// BootProfile already pins every parent of data. Hold each remaining database file against
// rename while reading it. Reject cloud placeholders, reparse points and links to other files.
fn pin(path:&Path) -> io::Result<File> {
    let file=OpenOptions::new().read(true).share_mode(1|2).custom_flags(0x00200000).open(path)?;
    let meta=file.metadata()?;
    let mut info=FileInfo::default();
    if unsafe {GetFileInformationByHandle(file.as_raw_handle(),&mut info)}==0 {return Err(io::Error::last_os_error());}
    if !meta.is_file() || info.links!=1 || meta.file_attributes()&(0x0400|0x1000|0x40000|0x400000)!=0 {
        return Err(io::Error::other("Unavailable local database"));
    }
    Ok(file)
}

fn pin_sidecars(dir:&Path, pins:&mut Vec<File>) -> Result<(),Error> {
    for name in ["myrecall.db-wal","myrecall.db-shm","myrecall.db-journal"] {
        match pin(&dir.join(name)) {
            Ok(f)=>pins.push(f),
            Err(e) if e.kind()==io::ErrorKind::NotFound=>(),
            Err(_)=>return Err(Error::Database)
        }
    }
    Ok(())
}

struct Store { db:Connection, _pins:Vec<File> }
impl Store {
    fn open(root:&Path, writable:bool) -> Result<Self,Error> {
        let dir=root.join("data");
        let file=dir.join("myrecall.db");
        let mut pins=vec![pin(&file).map_err(|_|Error::Database)?];
        pin_sidecars(&dir,&mut pins)?;
        // capy-db accepts drive-letter paths and rejects other namespaces.
        let ordinary: PathBuf=file.to_str().and_then(|s|s.strip_prefix(r"\\?\")).map_or(file.clone(),PathBuf::from);
        let db=Connection::open(&ordinary,!writable)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY")?;
        if !writable {
            db.execute_batch("PRAGMA query_only=ON; BEGIN; SELECT 1 FROM main.sqlite_schema LIMIT 1")?;
        }
        pin_sidecars(&dir,&mut pins)?;
        Ok(Self{db,_pins:pins})
    }
}

enum Content { Json(Value), Png(Vec<u8>) }
enum Failure { Locked, Busy, Changed, Query(Error) }
impl From<Error> for Failure { fn from(e:Error)->Self{Self::Query(e)} }
fn checked(valid:&impl Fn()->bool)->Result<(),Failure>{ if valid(){Ok(())}else{Err(Failure::Locked)} }

fn read(root:&Path, route:Route, valid:impl Fn()->bool) -> Result<Content,Failure> {
    checked(&valid)?;
    let store=Store::open(root,false)?;
    checked(&valid)?;
    let result=match route {
        Route::Manager(args)=>Content::Json(query::page(&store.db,&args)?),
        Route::List(q)=>Content::Json(query::list(&store.db,&q)?),
        Route::Image(id)=>{
            let protected=query::protected_image(&store.db,id)?;
            checked(&valid)?;
            let b=capy_storage::dpapi::unprotect(&protected).map_err(|_|Error::InvalidRow)?;
            query::check_png(&b)?;
            Content::Png(b)
        }
    };
    checked(&valid)?;
    Ok(result)
}

fn problem(error:Failure) -> Response {
    let (status,message)=match error {
        Failure::Locked=>return json(StatusCode::LOCKED,json!({"locked":true,"error":"Capy Space is locked"})),
        Failure::Changed=>(StatusCode::CONFLICT,"The foreground or clipboard changed. Try again."),
        Failure::Busy=>(StatusCode::TOO_MANY_REQUESTS,"Another clipboard operation is in progress."),
        Failure::Query(Error::Arguments)=>(StatusCode::BAD_REQUEST,"Invalid clipboard request."),
        Failure::Query(Error::Missing)=>(StatusCode::NOT_FOUND,"Clipboard item not found."),
        Failure::Query(Error::TooLarge)=>(StatusCode::PAYLOAD_TOO_LARGE,"Clipboard data exceeds the read limit."),
        Failure::Query(_)=>(StatusCode::SERVICE_UNAVAILABLE,"Clipboard data is unavailable.")
    };
    json(status,json!({"error":message}))
}

impl From<manager::Error> for Failure {
    fn from(error:manager::Error) -> Self {
        match error {
            manager::Error::Locked => Failure::Locked,
            manager::Error::Missing => Error::Missing.into(),
            manager::Error::Storage => Error::Database.into(),
            manager::Error::Invalid => Error::Arguments.into(),
        }
    }
}

async fn mutate(installed:Arc<Installed>, request:Request) -> Response {
    mutate_with(installed,request,runtime::Windows).await
}

async fn mutate_with<D:runtime::Desktop>(installed:Arc<Installed>, request:Request, desktop:D) -> Response {
    if super::header_text(request.headers(),"x-myrecall") != Some("1") {return super::forbidden();}
    let authority = installed.clone();
    let Some(original) = tokio::task::spawn_blocking(move || authority.capture()).await.ok().flatten() else {
        return problem(Failure::Locked);
    };
    let path = request.uri().path().to_owned();
    if request.uri().query().is_some() || !matches_write(&path) {return problem(Error::Arguments.into());}
    let length = super::header_text(request.headers(),"content-length").and_then(|v| v.parse::<usize>().ok());
    let limit=if path.ends_with("/copy-result"){128*1024}else{4096};
    if request.headers().contains_key(header::TRANSFER_ENCODING) || length.is_none_or(|n| n>limit) {
        return problem(Error::TooLarge.into());
    }
    let focus=if path.ends_with("/copy")||path.ends_with("/copy-result"){
        let auth=installed.clone();let observation=desktop.clone();
        match tokio::task::spawn_blocking(move||if auth.valid(&original){observation.foreground(false).ok()}else{None}).await {
            Ok(Some(f))=>Some(f),_=>return problem(Failure::Changed)
        }
    }else{None};
    let Ok(Ok(bytes)) = tokio::time::timeout(std::time::Duration::from_secs(3),
        axum::body::to_bytes(request.into_body(),limit)).await else {return problem(Error::Arguments.into());};
    if Some(bytes.len()) != length {return problem(Error::Arguments.into());}
    if capy_clipboard::transfer::route(&path){
        let Ok(command)=capy_clipboard::transfer::parse(&path,&bytes) else{return problem(Error::Arguments.into());};
        let cancelled=Arc::new(std::sync::atomic::AtomicBool::new(false));
        let _cancel=runtime::Cancellation(cancelled.clone());
        return match tokio::task::spawn_blocking(move||{
            let _slot=if matches!(command,capy_clipboard::transfer::Request::Skip){None}else{Some(WRITER.try_acquire().map_err(|_|Failure::Busy)?)};
            runtime::explicit(&installed,command,focus,&original,&cancelled,&desktop)
        }).await{Ok(Ok(v))=>json(StatusCode::OK,v),Ok(Err(e))=>problem(e),Err(_)=>problem(Error::Database.into())};
    }
    let Ok(command) = manager::parse(&path,&bytes) else {return problem(Error::Arguments.into());};
    let finished = tokio::task::spawn_blocking(move || {
        let current = || installed.capture().as_ref()==Some(&original);
        checked(&current)?;
        let _admitted = WRITER.try_acquire().map_err(|_| Failure::Busy)?;
        let mut store = Store::open(installed.root(),true)?;
        let result = manager::apply(&mut store.db,command,current);
        let reply = match result {
            Ok(value) => value,
            Err(e) => {checked(&current)?; return Err(e.into());}
        };
        let truncated = manager::checkpoint(&store.db);
        checked(&current)?;
        Ok((reply,truncated))
    }).await;
    match finished {
        Ok(Ok((value,clean))) => {
            let mut reply = json(StatusCode::OK,value);
            if !clean {reply.headers_mut().insert("x-capy-clipboard-cleanup", HeaderValue::from_static("deferred"));}
            reply
        }
        Ok(Err(e)) => problem(e),
        Err(_) => problem(Error::Database.into()),
    }
}

pub(super) async fn handle(installed:Arc<Installed>, request:Request) -> Response {
    if request.method()==Method::POST {return mutate(installed,request).await;}
    if request.method()!=Method::GET {return json(StatusCode::METHOD_NOT_ALLOWED,json!({"error":"Read-only clipboard route."}));}
    let uri=request.uri().clone();
    drop(request);
    let holder=installed.clone();
    let prepared=tokio::task::spawn_blocking(move || {
        let grant=holder.capture().ok_or(Failure::Locked)?;
        let valid=||holder.valid(&grant);
        let parsed=Route::parse(uri.path(),uri.query().unwrap_or(""))?;
        let readers = READERS.try_acquire().map_err(|_| Failure::Busy)?;
        let image = if matches!(parsed, Route::Image(_)) {
            Some(IMAGE.try_acquire().map_err(|_| Failure::Busy)?)
        } else {
            None
        };
        let result=read(holder.root(),parsed,valid);
        checked(&valid)?;
        let (mime,bytes)=match result? {
            Content::Png(b)=>("image/png",Bytes::from(b)),
            Content::Json(v)=>("application/json",Bytes::from(serde_json::to_vec(&v).map_err(|_|Error::InvalidRow)?))
        };
        checked(&valid)?;
        Ok((grant,mime,bytes,readers,image))
    }).await;
    let (grant,mime,bytes,readers,image)=match prepared {
        Ok(Ok(value))=>value,
        Ok(Err(e))=>return problem(e),
        Err(_)=>return problem(Error::Database.into())
    };
    let mut reply=response(StatusCode::OK,mime,Bytes::new());
    reply.headers_mut().insert("cross-origin-resource-policy",HeaderValue::from_static("same-origin"));
    reply.headers_mut().insert(header::CONTENT_LENGTH,HeaderValue::from(bytes.len() as u64));
    // Hold admission across a slow response. A new lock fences even a later body poll.
    *reply.body_mut()=Body::from_stream(futures_util::stream::try_unfold(
        (bytes,installed,readers,image),move |(mut bytes,installed,readers,image)| async move {
            if bytes.is_empty() {return Ok(None);}
            let holder=installed.clone();
            if !tokio::task::spawn_blocking(move||holder.valid(&grant)).await.unwrap_or(false) {
                return Err(io::Error::new(io::ErrorKind::PermissionDenied,"Clipboard locked"));
            }
            let chunk=bytes.split_to(bytes.len().min(64*1024));
            Ok(Some((chunk,(bytes,installed,readers,image))))
        }));
    reply
}
