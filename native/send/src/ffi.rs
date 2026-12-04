//! Versioned ABI for the Python host. Errors are content-free.
use crate::offer::{address,port,Invalid,MAX_FILE};
use crate::transfer::{Stream,TransferError};
use std::{ptr,slice,str};

unsafe fn bytes<'a>(p:*const u8,n:usize,max:usize)->Option<&'a [u8]> {
    if n==0 {return Some(&[]);}
    if p.is_null() || n>max {return None;}
    // Caller owns a readable buffer of at least n bytes for this call.
    Some(unsafe {slice::from_raw_parts(p,n)})
}

#[no_mangle]
pub unsafe extern "C" fn capy_send_address_v1(p:*const u8,n:usize)->u32 {
    let Some(s)=unsafe {bytes(p,n,15)}.and_then(|b|str::from_utf8(b).ok()) else {return 1;};
    match address(s) {Ok(_)=>0,Err(Invalid::Scope)=>2,Err(_)=>1}
}
#[no_mangle]
pub unsafe extern "C" fn capy_send_port_v1(p:*const u8,n:usize)->u32 {
    unsafe {bytes(p,n,5)}.and_then(|b|str::from_utf8(b).ok()).and_then(|s|port(s).ok()).unwrap_or(0).into()
}

/// Two transport observations: numeric IPv4, NUL, SHA-256 hex of the actual TLS leaf.
#[no_mangle]
pub unsafe extern "C" fn capy_send_same_peer_v1(a:*const u8,an:usize,b:*const u8,bn:usize)->u32 {
    fn peer(raw:&[u8])->Option<crate::session::Peer> {
        let (ip,pin)=str::from_utf8(raw).ok()?.split_once('\0')?;
        crate::session::Peer::from_tls_fingerprint(ip,pin).ok()
    }
    let expected=unsafe {bytes(a,an,80)}.and_then(peer);
    let actual=unsafe {bytes(b,bn,80)}.and_then(peer);
    u32::from(matches!((expected,actual),(Some(x),Some(y)) if x==y))
}

/// Return the byte length of a validated filename's comparison key. Both buffers belong to the caller.
#[no_mangle]
pub unsafe extern "C" fn capy_send_name_key_v1(p:*const u8,n:usize,dst:*mut u8,cap:usize)->i32 {
    let Some(name) = (unsafe {bytes(p,n,200)}).and_then(|b|str::from_utf8(b).ok()) else {return -1;};
    let Some(key) = crate::names::name_key(name) else {return -1;};
    if dst.is_null() || cap<key.len() {return -2;}
    unsafe {ptr::copy_nonoverlapping(key.as_ptr(),dst,key.len())};
    key.len() as i32
}

/// out must be writable. The returned handle is exclusive and must be freed exactly once.
#[no_mangle]
pub unsafe extern "C" fn capy_send_stream_new_v1(size:u64,p:*const u8,n:usize,out:*mut *mut Stream)->u32 {
    if out.is_null() {return 400;}
    unsafe {out.write(ptr::null_mut())};
    let expected=match n {
        0=>None,
        32=>match unsafe {bytes(p,n,32)}.and_then(|b|b.try_into().ok()) {Some(hash)=>Some(hash),None=>return 400},
        _=>return 400,
    };
    match Stream::new(size,expected) {
        Ok(s)=>{unsafe {out.write(Box::into_raw(Box::new(s)))};0},Err(e)=>e as u32,
    }
}
#[no_mangle]
pub unsafe extern "C" fn capy_send_stream_update_v1(h:*mut Stream,p:*const u8,n:usize)->u32 {
    let Some(s)=(unsafe {h.as_mut()}) else {return 400;};
    let Some(data)=(unsafe {bytes(p,n,MAX_FILE as usize)}) else {
        s.invalidate();
        return 400;
    };
    status(s.update(data))
}
#[no_mangle]
pub unsafe extern "C" fn capy_send_stream_finish_v1(h:*mut Stream)->u32 {
    let Some(s)=(unsafe {h.as_mut()}) else {return 400;};
    status(s.finish())
}
fn status(r:Result<(),TransferError>)->u32 {r.err().map_or(0,|e|e as u32)}
#[no_mangle]
pub unsafe extern "C" fn capy_send_stream_free_v1(h:*mut Stream) {
    if !h.is_null() {drop(unsafe {Box::from_raw(h)});}
}
