//! Publish encrypted memory documents without ever writing a plaintext staging file.
use capy_storage::dpapi::Profile;
use serde_json::Value;
use std::{ffi::OsStr,fs::{self,OpenOptions},io::{self,Write},os::windows::ffi::OsStrExt,path::{Path,PathBuf},ptr};

#[link(name="crypt32",kind="raw-dylib")]
extern "system" {
    fn CryptBinaryToStringA(data:*const u8,len:u32,flags:u32,out:*mut u8,capacity:*mut u32)->i32;
}
#[link(name="kernel32")]
extern "system" {fn MoveFileExW(old:*const u16,new:*const u16,flags:u32)->i32;}

fn encode(ciphertext:&[u8])->io::Result<Vec<u8>> {
    let len=u32::try_from(ciphertext.len()).map_err(io::Error::other)?;
    let mut size=0;
    let flags=0x40000001; // BASE64 | NOCRLF, as produced by Python b64encode.
    if unsafe{CryptBinaryToStringA(ciphertext.as_ptr(),len,flags,ptr::null_mut(),&mut size)}==0 {
        return Err(io::Error::last_os_error());
    }
    let mut bytes=vec![0;size as usize];
    if unsafe{CryptBinaryToStringA(ciphertext.as_ptr(),len,flags,bytes.as_mut_ptr(),&mut size)}==0 {
        return Err(io::Error::last_os_error());
    }
    bytes.truncate(size as usize);
    if bytes.last()==Some(&0){bytes.pop();}
    Ok(bytes)
}

struct Temporary {path:PathBuf, published:bool}
impl Drop for Temporary {fn drop(&mut self){if !self.published {let _=fs::remove_file(&self.path);}}}
fn wide(s:&OsStr)->Vec<u16>{s.encode_wide().chain(Some(0)).collect()}

pub(super) fn save(path:&Path,value:&Value,valid:&impl Fn()->bool)->io::Result<()> {
    if !valid(){return Err(super::locked());}
    match super::super::installed::plain(path,false) {
        Ok(_)=>(),Err(e) if e.kind()==io::ErrorKind::NotFound=>(),Err(e)=>return Err(e),
    }
    let cipher=Profile::MemoryAndSim.protect(&serde_json::to_vec(value)?)?;
    let encoded=encode(&cipher)?;
    let dir=path.parent().ok_or_else(super::invalid)?;
    let id=super::super::installed::random_id()?;
    let name=id.iter().map(|b|format!("{b:02x}")).collect::<String>();
    let scratch=dir.join(format!("capy-memory-{name}.tmp"));
    let mut file=OpenOptions::new().write(true).create_new(true).open(&scratch)?;
    let mut tmp=Temporary{path:scratch,published:false};
    file.write_all(&encoded)?;
    file.sync_all()?;
    drop(file);
    let old=wide(tmp.path.as_os_str());
    let new=wide(path.as_os_str());
    if !valid(){return Err(super::locked());}
    if unsafe{MoveFileExW(old.as_ptr(),new.as_ptr(),1|8)}==0 {return Err(io::Error::last_os_error());}
    tmp.published=true;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn revoked_writer_leaves_original_file_and_no_staging_copy(){
        let name=super::super::super::installed::random_id().unwrap();
        let dir=std::env::temp_dir().join(format!("capy-memory-{:x?}",name));
        fs::create_dir(&dir).unwrap();
        let path=dir.join("capy_memory.dat");
        fs::write(&path,b"existing synthetic record").unwrap();
        let calls=std::cell::Cell::new(0);
        let valid=||{let n=calls.get();calls.set(n+1);n==0};
        let err=save(&path,&serde_json::json!({"items":[],"profile":{}}),&valid).unwrap_err();
        assert_eq!(err.kind(),io::ErrorKind::PermissionDenied);
        assert_eq!(fs::read(&path).unwrap(),b"existing synthetic record");
        assert_eq!(fs::read_dir(&dir).unwrap().count(),1);
        fs::remove_file(path).unwrap();fs::remove_dir(dir).unwrap();
    }
}
