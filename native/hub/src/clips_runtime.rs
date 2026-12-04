//! Explicit clipboard operations and the production capture owner's opt-in worker.
use super::*;
use capy_clipboard::{selected, transfer::{self, Fault}, watch::{Foreground,Policy,SkipNext}, win32};
use std::sync::{Mutex, Weak, atomic::{AtomicBool,Ordering}};
use std::time::{SystemTime,UNIX_EPOCH};

fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()}
impl From<Fault> for Failure{
    fn from(e:Fault)->Self{match e{
        Fault::Busy=>Failure::Busy,Fault::Invalid=>Error::Arguments.into(),
        Fault::Denied|Fault::Changed=>Failure::Changed,Fault::Unavailable=>Error::Database.into()
    }}
}
fn copy_failure(e:selected::CopyError)->Failure{
    match e{selected::CopyError::Store(e)=>e.into(),selected::CopyError::Transfer(e)=>e.into()}
}

pub(super) struct Cancellation(pub Arc<AtomicBool>);
impl Drop for Cancellation{fn drop(&mut self){self.0.store(true,Ordering::Release);}}

pub(super) trait Desktop:Clone+Send+Sync+'static {
    type Output:transfer::Publisher;
    fn publisher(&self)->transfer::Result<Self::Output>;
    fn foreground(&self,capture:bool)->transfer::Result<Foreground>;
    fn owner(&self,foreground:&Foreground)->Option<(usize,u32)>;
    fn sequence(&self)->u32;
}
#[derive(Clone,Copy)] pub(super) struct Windows;
impl Desktop for Windows {
    type Output=win32::Port;
    fn publisher(&self)->transfer::Result<Self::Output>{win32::Port::new()}
    fn foreground(&self,capture:bool)->transfer::Result<Foreground>{if capture{win32::foreground()}else{win32::destination()}}
    fn sequence(&self)->u32{win32::sequence()}
    fn owner(&self,foreground:&Foreground)->Option<(usize,u32)>{win32::verified_owner(foreground)}
}

pub(super) fn explicit(installed:&Arc<Installed>,command:transfer::Request,focus:Option<Foreground>,grant:&[u8;16],cancel:&AtomicBool,desktop:&impl Desktop)->Result<Value,Failure>{
    let live=||!cancel.load(Ordering::Acquire)&&installed.valid(grant);
    checked(&live)?;
    if matches!(command,transfer::Request::Skip){
        let mut entry=LISTENER.lock().map_err(|_|Failure::Busy)?;
        let state=entry.as_mut().filter(|e|e.host.ptr_eq(&Arc::downgrade(installed))).ok_or(Error::Database)?;
        let seq=desktop.sequence();
        checked(&live)?;
        state.skip.arm(seq)?;
        state.generation=state.generation.wrapping_add(1);
        return Ok(json!({"ok":true}));
    }
    let focus=focus.ok_or(Failure::Changed)?;
    let current=||live() && desktop.foreground(false).as_ref()==Ok(&focus);
    if !current(){return Err(Failure::Changed);}
    let mut store=Store::open(installed.root(),true)?;
    let result=selected::copy(&mut store.db,command,&mut desktop.publisher()?,now(),current,
        |b|capy_storage::dpapi::unprotect(b).map_err(|_|Error::InvalidRow));
    checked(&live)?;
    Ok(json!({"ok":true,"sequence":result.map_err(copy_failure)?}))
}

struct Listener {host:Weak<Installed>,skip:SkipNext,generation:u64}
static LISTENER:Mutex<Option<Listener>>=Mutex::new(None);

fn policy(root:&Path)->Result<Policy,Fault>{
    let parse=|b:&[u8]|serde_json::from_slice(b.strip_prefix(&[0xef,0xbb,0xbf]).unwrap_or(b)).map_err(|_|Fault::Denied);
    let cfg=super::super::installed::read_bounded(&root.join("config.json"),1024*1024).map_err(|_|Fault::Denied)?;
    let state=match super::super::installed::read_bounded(&root.join("data/state.json"),1024*1024){
        Ok(b)=>parse(&b)?,Err(e) if e.kind()==io::ErrorKind::NotFound=>json!({}),Err(_)=>return Err(Fault::Denied)
    };
    Policy::parse(&parse(&cfg)?,&state)
}

fn collect(installed:&Arc<Installed>,stop:&tokio::sync::watch::Receiver<bool>,port:&mut impl capy_clipboard::watch::Reader,sequence:u32,desktop:&impl Desktop,grant:[u8;16])->Result<(),Failure>{
    let generation={
        let mut entry=LISTENER.lock().map_err(|_|Failure::Busy)?;
        let s=entry.as_mut().filter(|s|s.host.ptr_eq(&Arc::downgrade(installed))).ok_or(Error::Database)?;
        if s.skip.consume(sequence){return Ok(());}s.generation
    };
    let active=||stop.has_changed().is_ok() && !*stop.borrow();
    let live=||active()&&installed.valid(&grant);
    checked(&live)?;
    let rules=policy(installed.root())?;
    if rules.paused || !rules.history{return Ok(());}
    let fg=desktop.foreground(true)?;
    let owner=desktop.owner(&fg).ok_or(Fault::Changed)?;
    if !rules.admits(&fg)||!capy_clipboard::watch::owner_is_source(&fg,owner){return Ok(());}
    let current=||live() && LISTENER.lock().ok().is_some_and(|s|s.as_ref().is_some_and(|e|e.generation==generation)) &&
        desktop.sequence()==sequence && desktop.owner(&fg)==Some(owner) && policy(installed.root()).as_ref()==Ok(&rules) &&
        desktop.foreground(true).as_ref()==Ok(&fg);
    let item=capy_clipboard::watch::snapshot(port,rules.consent(),current)?;
    if !current(){return Err(Failure::Changed);}
    let _slot=WRITER.try_acquire().map_err(|_|Failure::Busy)?;
    let mut store=Store::open(installed.root(),true)?;
    selected::retain(&mut store.db,&item,fg.app(),&fg.title,now(),current,|b|capy_storage::dpapi::protect(b)
        .map_err(|_|capy_clipboard::writer::Error::Protection)).map_err(copy_failure)?;
    Ok(())
}

/// Only the designated production capture owner should start this. A read-only hub or test HTTP fixture never starts it.
pub(in crate) fn start_watcher(installed:Arc<Installed>,stop:tokio::sync::watch::Receiver<bool>)->io::Result<std::thread::JoinHandle<()>>{
    std::thread::Builder::new().name("capy-clipboard".into()).spawn(move||{
        if stop.has_changed().is_err()||*stop.borrow(){return;}
        let Ok(mut port)=win32::Port::new()else{return;};
        let Ok(mut slot)=LISTENER.lock()else{return;};
        if slot.is_some()||port.listen().is_err(){return;}
        let mut observed_grant=installed.capture();
        let mut last=win32::sequence(); // Existing bytes, including queued startup notifications, are out of scope.
        *slot=Some(Listener{host:Arc::downgrade(&installed),skip:SkipNext::default(),generation:0});
        drop(slot);
        while stop.has_changed().is_ok() && !*stop.borrow(){
            match port.next_notification(){
                Ok(notification)=>{
                    let grant=installed.capture();
                    if grant!=observed_grant {observed_grant=grant;last=win32::sequence();continue;}
                    if notification && grant.is_some(){
                        let seq=win32::sequence();
                        if seq!=0 && seq!=last{last=seq;if let Some(original)=grant{let _=collect(&installed,&stop,&mut port,seq,&Windows,original);}}
                    }
                }
                Err(_)=>break
            }
        }
        if let Ok(mut slot)=LISTENER.lock(){*slot=None;}
    })
}

pub(in crate) struct ClipAttachment {
    pub(in crate) source:selected::Source,
    installed:Arc<Installed>,grant:[u8;16],requested:i64,identity:selected::Identity,
}
impl ClipAttachment{
    pub(in crate) fn current(&self)->bool{
        self.installed.valid(&self.grant) && Store::open(self.installed.root(),false).ok()
            .and_then(|s|selected::identify(&s.db,self.requested).ok()).as_ref()==Some(&self.identity) && self.installed.valid(&self.grant)
    }
}

pub(in crate) fn attachment(installed:Arc<Installed>,grant:[u8;16],id:i64)->Result<ClipAttachment,StatusCode>{
    let errors=|e:Error| match e{
        Error::Missing=>StatusCode::NOT_FOUND,Error::TooLarge=>StatusCode::PAYLOAD_TOO_LARGE,Error::InvalidRow=>StatusCode::UNSUPPORTED_MEDIA_TYPE,
        Error::Arguments=>StatusCode::BAD_REQUEST,Error::Database=>StatusCode::SERVICE_UNAVAILABLE
    };
    if !installed.valid(&grant){return Err(StatusCode::LOCKED);}
    let store=Store::open(installed.root(),false).map_err(errors)?;
    let identity=selected::identify(&store.db,id).map_err(errors)?;
    if !installed.valid(&grant){return Err(StatusCode::LOCKED);}
    let source=selected::source(&store.db,&identity,|b|{
        if !installed.valid(&grant){return Err(Error::Missing);}
        capy_storage::dpapi::unprotect(b).map_err(|_|Error::InvalidRow)
    }).map_err(errors)?;
    drop(store);
    let selected=ClipAttachment{installed,grant,requested:id,identity,source};
    if !selected.installed.valid(&grant){return Err(StatusCode::LOCKED);}
    if !selected.current(){return Err(StatusCode::CONFLICT);}
    Ok(selected)
}
