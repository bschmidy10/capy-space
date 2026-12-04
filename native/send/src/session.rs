use crate::offer::{address, digest_hex, fits_inbox, Files, InboxUsage};
use crate::transfer::{cleanup, publish_new, Stream, TransferError as E};
use sha2::{Digest,Sha256};
use std::collections::{BTreeMap,BTreeSet};
use std::fs::{symlink_metadata as fs_metadata, File, OpenOptions};
use std::io::Write;
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::sync::{Arc,Weak,atomic::{AtomicU64,Ordering}};
use std::time::{Duration,Instant};

const OFFER:Duration=Duration::from_secs(90);
const IDLE:Duration=Duration::from_secs(120);

#[derive(Clone,PartialEq,Eq)]
pub struct Peer {ip:Ipv4Addr, fingerprint:[u8;32]}
impl Peer {
    /// Use the certificate bytes obtained from this connected TLS peer.
    pub fn from_tls_der(ip:&str, der:&[u8]) -> Result<Self,E> {
        if der.is_empty() {return Err(E::Denied);}
        Ok(Self{ip:address(ip).map_err(|_|E::Denied)?,fingerprint:Sha256::digest(der).into()})
    }
    /// For TLS adapters that already return the SHA-256 digest of the negotiated X509 leaf.
    pub fn from_tls_fingerprint(ip:&str, actual:&str) -> Result<Self,E> {
        Ok(Self{ip:address(ip).map_err(|_|E::Denied)?,fingerprint:digest_hex(actual).map_err(|_|E::Denied)?})
    }
}

struct Staged {path:Option<PathBuf>, file:Option<File>}
impl Staged {
    fn create(inbox:&Path)->Result<Self,E> {
        static NEXT:AtomicU64=AtomicU64::new(0);
        for _ in 0..32 {
            let id=NEXT.fetch_add(1,Ordering::Relaxed);
            let path=inbox.join(format!(".capysend-{}-{id}.part",std::process::id()));
            let mut options=OpenOptions::new();
            options.write(true).create_new(true);
            #[cfg(unix)]
            {use std::os::unix::fs::OpenOptionsExt; options.mode(0o600);}
            match options.open(&path) {
                Ok(file)=>return Ok(Self{path:Some(path),file:Some(file)}),
                Err(e) if e.kind()==std::io::ErrorKind::AlreadyExists => continue,
                Err(_)=>return Err(E::Io)
            }
        }
        Err(E::Conflict)
    }
    fn publish(&mut self,dest:&Path)->Result<(),E> {
        let mut file=self.file.take().ok_or(E::Conflict)?;
        file.flush().map_err(|_|E::Io)?;
        drop(file);
        publish_new(self.path.as_deref().ok_or(E::Conflict)?,dest)?;
        #[cfg(windows)]
        {self.path.take();} // MoveFileW consumed the staged name.
        Ok(())
    }
}
impl Drop for Staged {
    fn drop(&mut self) {
        self.file.take();
        if let Some(path)=self.path.take() {cleanup(&path);}
    }
}

pub struct Upload {fid:String, lease:Arc<()>, stream:Stream, staged:Staged}
enum State {Pending,Accepted,Closed}
pub struct Session {
    peer:Peer, sid:String, files:Files, inbox:PathBuf, state:State, expires:Instant,
    tokens:BTreeMap<String,[u8;32]>, active:BTreeMap<String,Weak<()>>, done:BTreeSet<String>,
}
fn secret_eq(a:&[u8;32],b:&[u8;32])->bool {
    let mut diff=0;
    for (a,b) in a.iter().zip(b) {diff |= std::hint::black_box(*a ^ *b);}
    diff==0
}
impl Session {
    /// Supply a trusted private inbox and a freshly generated, unpredictable session ID.
    pub fn new(peer:Peer, sid:String, files:Files, inbox:PathBuf, now:Instant)->Result<Self,E> {
        if files.is_empty() || files.len()>crate::offer::MAX_BATCH || !inbox.is_absolute()
            || sid.is_empty() || sid.len()>1024 {return Err(E::Invalid);}
        // A Files map may also have been assembled from several individually valid offers.
        let mut names=BTreeSet::new();
        let mut total=0;
        for (id,file) in &files {
            if id.is_empty() || id.chars().count()>256 {return Err(E::Invalid);}
            total+=file.size();
            if total>crate::offer::MAX_FILE || !names.insert(crate::names::name_key(file.name()).ok_or(E::Invalid)?) {
                return Err(E::Invalid);
            }
        }
        Ok(Self{peer,sid,files,inbox,state:State::Pending,expires:now+OFFER,tokens:BTreeMap::new(),
            active:BTreeMap::new(),done:BTreeSet::new()})
    }
    fn check_deadline(&mut self, now: Instant) -> Result<(), E> {
        if now >= self.expires {
            self.withdraw();
            return Err(E::Conflict);
        }
        Ok(())
    }

    /// Only the local approval action calls this method. Tokens come from the host CSPRNG.
    pub fn accept(&mut self,sid:&str,tokens:&BTreeMap<String,String>,now:Instant,usage:InboxUsage)->Result<(),E> {
        self.check_deadline(now)?;
        if !matches!(self.state,State::Pending) || sid!=self.sid {return Err(E::Conflict);}
        if tokens.keys().ne(self.files.keys()) {return Err(E::Invalid);}
        if !fits_inbox(&self.files, usage) {return Err(E::Conflict);}
        for spec in self.files.values() {
            match fs_metadata(&self.inbox.join(spec.name())) {
                Ok(_) => return Err(E::Conflict),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(_) => return Err(E::Io),
            }
        }
        let mut seen=BTreeSet::new();
        let mut hashes=BTreeMap::new();
        for (id,token) in tokens {
            if token.is_empty() || token.len()>1024 || !seen.insert(token) {return Err(E::Invalid);}
            hashes.insert(id.clone(),Sha256::digest(token.as_bytes()).into());
        }
        self.tokens=hashes;
        self.state=State::Accepted;
        self.expires=now+IDLE;
        Ok(())
    }
    fn bind(&mut self,peer:&Peer,sid:&str,now:Instant)->Result<(),E> {
        self.check_deadline(now)?;
        if sid!=self.sid {return Err(E::Conflict);}
        if peer!=&self.peer || !matches!(self.state,State::Accepted) {return Err(E::Denied);}
        Ok(())
    }
    pub fn withdraw(&mut self) {
        self.state=State::Closed;
        self.tokens.clear();
        self.active.clear();
    }
    pub fn cancel(&mut self,peer:&Peer,sid:&str,now:Instant)->Result<(),E> {
        self.bind(peer,sid,now)?;
        self.withdraw();
        Ok(())
    }
    pub fn begin(&mut self,peer:&Peer,sid:&str,fid:&str,token:&str,now:Instant)->Result<Upload,E> {
        self.bind(peer,sid,now)?;
        let expected=self.tokens.get(fid).ok_or(E::Denied)?;
        if token.len()>1024 || !secret_eq(expected,&Sha256::digest(token.as_bytes()).into()) {return Err(E::Denied);}
        if self.done.contains(fid) || self.active.get(fid).and_then(Weak::upgrade).is_some() {return Err(E::Conflict);}
        let file=self.files.get(fid).ok_or(E::Denied)?;
        let stream=Stream::new(file.size(),file.sha256())?;
        let staged=Staged::create(&self.inbox)?;
        let lease=Arc::new(());
        self.active.insert(fid.into(),Arc::downgrade(&lease));
        Ok(Upload{fid:fid.into(),lease,staged,stream})
    }
    fn current(&mut self,u:&Upload,now:Instant)->Result<(),E> {
        self.check_deadline(now)?;
        if !matches!(self.state,State::Accepted) ||
            !self.active.get(&u.fid).is_some_and(|lease|lease.ptr_eq(&Arc::downgrade(&u.lease))) {return Err(E::Conflict);}
        Ok(())
    }
    /// Call under the host's current unlock/Shield grant. Drop the upload on failure.
    pub fn chunk(&mut self,u:&mut Upload,data:&[u8],now:Instant)->Result<(),E> {
        self.current(u,now)?;
        u.stream.update(data)?;
        if u.staged.file.as_mut().ok_or(E::Conflict)?.write_all(data).is_err() {
            self.active.remove(&u.fid);
            return Err(E::Io);
        }
        if !data.is_empty() {self.expires=now+IDLE;}
        Ok(())
    }
    pub fn finish(&mut self,mut u:Upload,now:Instant)->Result<(),E> {
        self.current(&u,now)?;
        u.stream.finish()?;
        let dest=self.inbox.join(self.files[&u.fid].name());
        u.staged.publish(&dest)?;
        self.active.remove(&u.fid);
        self.done.insert(u.fid.clone());
        self.expires=now+IDLE;
        if self.done.len()==self.files.len() {self.withdraw();}
        Ok(())
    }
}
