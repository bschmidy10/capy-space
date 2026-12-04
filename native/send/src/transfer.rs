use crate::offer::MAX_FILE;
use sha2::{Digest, Sha256};
use std::fs;
use std::path::Path;

#[derive(Copy,Clone,Debug,PartialEq,Eq)]
#[repr(u32)]
pub enum TransferError { Invalid=400, Denied=403, Conflict=409, Digest=422, Io=500 }

/// One-use verification of an already-framed stream. A failed update poisons this instance.
pub struct Stream {
    remaining:u64, expected:Option<[u8;32]>, hash:Sha256, ended:bool,
}
impl Stream {
    pub fn new(size:u64, expected:Option<[u8;32]>) -> Result<Self,TransferError> {
        if size>MAX_FILE {return Err(TransferError::Invalid);}
        Ok(Self{remaining:size,expected,hash:Sha256::new(),ended:false})
    }
    pub fn update(&mut self, bytes:&[u8]) -> Result<(),TransferError> {
        if self.ended || bytes.len() as u64>self.remaining {
            self.ended=true;
            return Err(TransferError::Invalid);
        }
        self.remaining-=bytes.len() as u64;
        self.hash.update(bytes);
        Ok(())
    }
    pub(crate) fn invalidate(&mut self) { self.ended = true; }

    pub fn finish(&mut self) -> Result<(),TransferError> {
        if std::mem::replace(&mut self.ended,true) || self.remaining!=0 {return Err(TransferError::Invalid);}
        let digest:[u8;32]=std::mem::take(&mut self.hash).finalize().into();
        if self.expected.is_some_and(|e| e!=digest) {return Err(TransferError::Digest);}
        Ok(())
    }
}

/// Publish a closed, verified temporary file created by the host in its private inbox.
/// The caller owns temporary file cleanup on every path. No existence-check/replace race.
pub(crate) fn publish_new(temp:&Path, dest:&Path) -> Result<(),TransferError> {
    if temp.parent()!=dest.parent() {return Err(TransferError::Invalid);}
    #[cfg(windows)]
    let result={
        use std::os::windows::ffi::OsStrExt;
        #[link(name="kernel32")]
        extern "system" {fn MoveFileW(src:*const u16, dst:*const u16)->i32;}
        fn wide(path:&Path)->Result<Vec<u16>,TransferError> {
            let mut v:Vec<_>=path.as_os_str().encode_wide().collect();
            if v.contains(&0) {return Err(TransferError::Invalid);}
            v.push(0);
            Ok(v)
        }
        let (src,dst)=(wide(temp)?,wide(dest)?);
        // SAFETY: nul-terminated slices remain live through this call. MoveFileW refuses overwrite.
        if unsafe {MoveFileW(src.as_ptr(),dst.as_ptr())}==0 {Err(std::io::Error::last_os_error())} else {Ok(())}
    };
    #[cfg(not(windows))]
    let result=fs::hard_link(temp,dest);
    result.map_err(|e| if e.kind()==std::io::ErrorKind::AlreadyExists {TransferError::Conflict} else {TransferError::Io})
}

pub(crate) fn cleanup(temp:&Path) {let _=fs::remove_file(temp);}
