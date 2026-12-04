//! Synchronous Windows C ABI for the Python private-chat host. See include/capy_model.h.
use crate::http::{request, Guard, Route};
use crate::private::{private_payload, ChatMessage, ChatPart, PrivateEngine, Role};
use serde_json::Value;
use std::ffi::c_void;
use std::io::{self, ErrorKind};
use std::os::windows::io::BorrowedHandle;
use std::path::PathBuf;
use std::time::{Duration, Instant};
use std::{ptr, slice, str};

const UNSUPPORTED: i32 = -1; // Pre-dispatch only.
const DENIED: i32 = -2;
const TIMEOUT: i32 = -3;
const FAILED: i32 = -4;
const MAX_REPLY: usize = 2_000_000;

#[repr(C)]
pub struct Part {
    kind: u32,
    data: *const u8,
    len: usize,
}

#[repr(C)]
pub struct Message {
    role: u32,
    multipart: u32,
    parts: *const Part,
    count: usize,
}

fn failure(e: io::Error) -> i32 {
    match e.kind() {
        ErrorKind::PermissionDenied => DENIED,
        ErrorKind::TimedOut => TIMEOUT,
        _ => FAILED,
    }
}

/// # Safety
/// The host owns the valid process handle and all input/output buffers for the
/// entire call. Buffers must be correctly aligned, disjoint, and valid for their
/// declared lengths. The synchronous callback must not unwind or release them.
/// Only -1 allows fallback: it is returned exclusively before socket dispatch.
#[no_mangle]
pub unsafe extern "C" fn capy_private_chat_v1(
    owner: *mut c_void, pid: u32, port: u16, paths: *const u8, paths_len: usize,
    messages: *const Message, count: usize, max_tokens: u32,
    grant: Option<extern "C" fn(*mut c_void) -> u8>, context: *mut c_void,
    output: *mut u8, capacity: usize,
) -> i32 {
    std::panic::catch_unwind(|| {
        let Some(grant) = grant else { return DENIED; };
        if owner.is_null() || owner as usize == usize::MAX || paths.is_null()
            || !(1..=524_288).contains(&paths_len) || pid == 0 || port == 0 { return DENIED; }
        if output.is_null() || capacity < MAX_REPLY || messages.is_null() { return FAILED; }
        if !(1..=12).contains(&count) || !(1..=4096).contains(&max_tokens) { return UNSUPPORTED; }

        let Ok(paths) = serde_json::from_slice::<Vec<PathBuf>>(unsafe { slice::from_raw_parts(paths, paths_len) })
            else { return DENIED; };
        let engine = PrivateEngine {
            owner: unsafe { BorrowedHandle::borrow_raw(owner) }, pid, port, installed_engines: &paths,
        };
        let authorize = || engine.authorize(grant(context) == 1);
        let guard = Guard { deadline: Instant::now() + Duration::from_secs(90), authorize: &authorize,
                            cancelled: &|| false };
        if let Err(e) = guard.check() { return failure(e); }

        let mut records = Vec::with_capacity(count);
        let mut multipart = Vec::with_capacity(count);
        for msg in unsafe { slice::from_raw_parts(messages, count) } {
            let role = match msg.role { 0 => Role::System, 1 => Role::User, 2 => Role::Assistant, _ => return UNSUPPORTED };
            if msg.parts.is_null() || !(1..=8).contains(&msg.count) || msg.multipart > 1 { return UNSUPPORTED; }
            let mut parts = Vec::with_capacity(msg.count);
            for part in unsafe { slice::from_raw_parts(msg.parts, msg.count) } {
                let limit = if part.kind == 0 { 65_536 } else { 2 * 1024 * 1024 };
                if part.data.is_null() || !(1..=limit).contains(&part.len) { return UNSUPPORTED; }
                let bytes = unsafe { slice::from_raw_parts(part.data, part.len) };
                parts.push(match part.kind {
                    0 => match str::from_utf8(bytes) { Ok(t) => ChatPart::Text(t), Err(_) => return UNSUPPORTED },
                    1 => ChatPart::Png(bytes),
                    2 => ChatPart::Jpeg(bytes),
                    _ => return UNSUPPORTED,
                });
            }
            if msg.multipart == 0 && !matches!(parts.as_slice(), [ChatPart::Text(_)]) { return UNSUPPORTED; }
            multipart.push(msg.multipart == 1);
            records.push((role, parts));
        }
        let chats: Vec<_> = records.iter().map(|(role, parts)| ChatMessage { role: *role, parts }).collect();
        let body = match private_payload(&chats, &guard, max_tokens, false, &multipart) {
            Ok(body) => body,
            Err(e) if e.kind() == ErrorKind::InvalidInput => return UNSUPPORTED,
            Err(e) => return failure(e),
        };

        // Once request() has been entered, every failure is terminal, including malformed replies.
        let mut response = Vec::new();
        if let Err(e) = request(port, Route::Completion(&body), &guard, |s| engine.verify(s), |part| {
            response.extend_from_slice(part);
            Ok(false)
        }) { return failure(e); }
        if let Err(e) = guard.check() { return failure(e); }
        let Ok(reply) = serde_json::from_slice::<Value>(&response) else { return FAILED; };
        if reply.get("model").is_some_and(|m| !m.as_str().is_some_and(crate::expected)) { return FAILED; }
        let Some(text) = reply["choices"][0]["message"]["content"].as_str() else { return FAILED; };
        if text.trim().is_empty() || text.len() > MAX_REPLY { return FAILED; }
        if let Err(e) = guard.check() { return failure(e); }
        unsafe { ptr::copy_nonoverlapping(text.as_ptr(), output, text.len()) };
        text.len() as i32
    }).unwrap_or(FAILED)
}
