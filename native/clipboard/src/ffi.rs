//! Fixed ABI for the clipboard storage owner. Borrowed buffers only. The database and encryption
//! callback remain with their host; no SQLite handles from other engine builds cross this ABI.
use crate::{storage_digest, writer::{self, Op, Reply}, Kind};
use std::{ptr, slice, str};

fn kind(id:u32) -> Option<Kind> {
    match id {1=>Some(Kind::Text),2=>Some(Kind::Rich),3=>Some(Kind::Files),4=>Some(Kind::Image),_=>None}
}

unsafe fn bytes<'a>(p:*const u8,n:usize) -> Option<&'a [u8]> {
    if n == 0 {return Some(&[]);}
    if p.is_null() || n>isize::MAX as usize {return None;}
    Some(unsafe {slice::from_raw_parts(p,n)})
}

#[no_mangle]
pub extern "C" fn capy_clip_abi_v1() -> u32 { 1 }

#[no_mangle]
pub unsafe extern "C" fn capy_clip_sql_v1(id:u32, len:*mut usize) -> *const u8 {
    let Some(op) = Op::from_id(id) else {return ptr::null();};
    if len.is_null() {return ptr::null();}
    let sql=op.sql();
    unsafe {len.write(sql.len());}
    sql.as_ptr()
}

/// Capy storage (unlike native clipboard capture) historically accepted non-absolute file-list
/// entries. For indexing, only their last nonempty-separated component is significant.
fn file_label(raw:&[u8]) -> Option<String> {
    let paths: Vec<String> = serde_json::from_slice(raw).ok()?;
    if paths.is_empty() || paths.iter().any(|s| s.is_empty() || s.contains('\0')) {return None;}
    Some(paths.iter().map(|p| p.trim_end_matches(['\\','/']).rsplit(['\\','/']).next().unwrap_or(""))
        .collect::<Vec<_>>().join("\n"))
}

/// Native record input has passed clipstore's envelope limits; this ABI never serializes media.
/// derive_label=0 is also used for migration and direct digest of previously stored records.
/// Returns 2 for a file JSON value requiring Python's legacy decoder (including its errors).
#[no_mangle]
pub unsafe extern "C" fn capy_clip_prepare_v1(
    k:u32, derive_label:u32, txt:*const u8, nt:usize, raw:*const u8, nr:usize,
    label:*mut u8, capacity:usize, written:*mut usize, digest:*mut u8
) -> u32 {
    let Some(k)=kind(k) else {return 1;};
    if written.is_null() || digest.is_null() || derive_label>1 {return 1;}
    let Some(text)=(unsafe {bytes(txt,nt)}).and_then(|s|str::from_utf8(s).ok()) else {return 1;};
    let Some(payload)=(unsafe {bytes(raw,nr)}) else {return 1;};
    let stored;
    let display = if derive_label==1 && k==Kind::Files {
        if nr>crate::MAX_PAYLOAD {return 2;}
        let Some(s)=file_label(payload) else {return 2;};
        if s.len()>capacity || (label.is_null() && !s.is_empty()) {return 1;}
        if !s.is_empty() {unsafe {ptr::copy_nonoverlapping(s.as_ptr(),label,s.len());}}
        unsafe {written.write(s.len());}
        stored=s;
        &stored
    } else {
        unsafe {written.write(0);}
        text
    };
    let Some(hash)=storage_digest(k,display,payload) else {return 1;};
    unsafe {ptr::copy_nonoverlapping(hash.as_ptr(),digest,hash.len());}
    0
}

type Execute = unsafe extern "C" fn(*mut std::ffi::c_void,u32,i64,*mut Reply) -> u32;

#[no_mangle]
pub unsafe extern "C" fn capy_clip_record_v1(media:u32, exec:Option<Execute>, context:*mut std::ffi::c_void, out:*mut Reply) -> u32 {
    let Some(exec)=exec else {return 1;};
    if out.is_null() || media>1 {return 1;}
    let result = writer::record(media==1, |op,id| {
        let mut r=Reply::default();
        if unsafe {exec(context,op as u32,id,&mut r)} != 0 {return Err(());}
        Ok(r)
    });
    match result {
        Ok(v) => {
            unsafe {out.write(Reply{number:v.id,found:1,changed:u32::from(v.checkpoint)});}
            0
        }
        Err(()) => 1,
    }
}
