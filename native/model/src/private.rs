use crate::{chat, http::Guard, MODEL};
use serde_json::{json, Value};
use std::ffi::c_void;
use std::io::{self, ErrorKind};
use std::net::TcpStream;
use std::os::windows::io::{AsRawHandle, BorrowedHandle};
use std::path::{Component, Components, Path, PathBuf, Prefix};
use std::time::{Duration, Instant};

#[link(name = "kernel32")]
extern "system" {
    fn GetProcessId(process: *mut c_void) -> u32;
    fn WaitForSingleObject(handle: *mut c_void, milliseconds: u32) -> u32;
}

/// Construct only in the trusted host, using the original spawned process handle
/// and absolute executable paths from the installation, never request parameters.
/// The handle needs process-query and synchronize access.
pub struct PrivateEngine<'a> {
    pub owner: BorrowedHandle<'a>,
    pub pid: u32,
    pub port: u16,
    pub installed_engines: &'a [PathBuf],
}

fn refused() -> io::Error {
    io::Error::new(ErrorKind::PermissionDenied, "private model authorization failed")
}

fn invalid_input() -> io::Error {
    io::Error::new(ErrorKind::InvalidInput, "unsupported or oversized private input")
}

fn local_components(path: &Path) -> Option<(u8, Components<'_>)> {
    let mut parts = path.components();
    let Some(Component::Prefix(prefix)) = parts.next() else { return None; };
    let drive = match prefix.kind() {
        Prefix::Disk(drive) | Prefix::VerbatimDisk(drive) => drive.to_ascii_uppercase(),
        _ => return None,
    };
    if parts.next() != Some(Component::RootDir) || parts.as_path().as_os_str().is_empty()
        || !parts.clone().all(|part| matches!(part, Component::Normal(_))) {
        return None;
    }
    Some((drive, parts))
}

impl PrivateEngine<'_> {
    fn live(&self) -> io::Result<()> {
        let handle = self.owner.as_raw_handle();
        // SAFETY: BorrowedHandle keeps the host-owned OS handle alive throughout the call.
        if self.pid == 0 || unsafe { GetProcessId(handle) } != self.pid
            || unsafe { WaitForSingleObject(handle, 0) } != 258 { // WAIT_TIMEOUT = process is still running
            return Err(refused());
        }
        Ok(())
    }

    pub(super) fn authorize(&self, grant_current: bool) -> io::Result<()> {
        if !grant_current || self.port == 0 || !(1..=16).contains(&self.installed_engines.len()) {
            return Err(refused());
        }
        self.live()
    }

    pub(super) fn verify(&self, socket: &TcpStream) -> io::Result<()> {
        self.live()?;
        let (pid, exe) = capy_runtime::peer_identity(socket).map_err(|_| refused())?;
        let installed = local_components(&exe).ok_or_else(refused)?;
        if pid != self.pid || !self.installed_engines.iter().any(|path| {
            local_components(path).is_some_and(|entry| entry == installed)
        }) {
            return Err(refused());
        }
        self.live()
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Role { System, User, Assistant }

/// Images are already-normalized, decoded/re-encoded attachment pixels from
/// the trusted host. Only inline bytes are representable: no path or URL fetch.
pub enum ChatPart<'a> {
    Text(&'a str),
    Png(&'a [u8]),
    Jpeg(&'a [u8]),
}

pub struct ChatMessage<'a> {
    pub role: Role,
    pub parts: &'a [ChatPart<'a>],
}

fn inline(mime: &str, bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut encoded = String::with_capacity(32 + bytes.len().div_ceil(3) * 4);
    encoded.push_str("data:image/");
    encoded.push_str(mime);
    encoded.push_str(";base64,");
    for group in bytes.chunks(3) {
        let bits = u32::from(group[0]) << 16 | u32::from(*group.get(1).unwrap_or(&0)) << 8
                 | u32::from(*group.get(2).unwrap_or(&0));
        for (i, shift) in [18, 12, 6, 0].into_iter().enumerate() {
            encoded.push(if i > group.len() { '=' } else { ALPHABET[((bits >> shift) & 63) as usize] as char });
        }
    }
    encoded
}

pub(super) fn png_size(bytes: &[u8]) -> Option<(u32, u32)> {
    if bytes.len() < 45 || bytes.get(..16)? != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        || !bytes.ends_with(b"\x00\x00\x00\x00IEND\xaeB\x60\x82") { return None; }
    Some((u32::from_be_bytes(bytes[16..20].try_into().ok()?),
          u32::from_be_bytes(bytes[20..24].try_into().ok()?)))
}

pub(super) fn jpeg_size(bytes: &[u8]) -> Option<(u32, u32)> {
    if !bytes.starts_with(b"\xff\xd8") || !bytes.ends_with(b"\xff\xd9") { return None; }
    let mut pos = 2;
    for _ in 0..256 {
        if *bytes.get(pos)? != 0xff { return None; }
        while *bytes.get(pos)? == 0xff { pos += 1; }
        let marker = bytes[pos];
        pos += 1;
        if matches!(marker, 0x00 | 0xd0..=0xda) { return None; }
        let len = u16::from_be_bytes(bytes.get(pos..pos + 2)?.try_into().ok()?) as usize;
        if len < 2 || pos + len > bytes.len() { return None; }
        if matches!(marker, 0xc0 | 0xc2) && len >= 8 {
            let height = u16::from_be_bytes([bytes[pos + 3], bytes[pos + 4]]);
            let width = u16::from_be_bytes([bytes[pos + 5], bytes[pos + 6]]);
            return Some((u32::from(width), u32::from(height)));
        }
        pos += len;
    }
    None
}

pub(super) fn private_payload(messages: &[ChatMessage<'_>], guard: &Guard<'_>, max_tokens: u32,
                              stream: bool, multipart: &[bool]) -> io::Result<Vec<u8>> {
    payload_with_temperature(messages, guard, max_tokens, stream, multipart, 0.2)
}

fn payload_with_temperature(messages:&[ChatMessage<'_>], guard:&Guard<'_>, max_tokens:u32, stream:bool,
                            multipart:&[bool], temperature:f64) -> io::Result<Vec<u8>> {
    if messages.is_empty() || messages.len() > 12 || !messages.iter().any(|m| m.role == Role::User) {
        return Err(invalid_input());
    }
    let mut records = Vec::with_capacity(messages.len());
    let (mut text_bytes, mut image_bytes, mut images) = (0, 0, 0);
    for (index, msg) in messages.iter().enumerate() {
        if msg.parts.is_empty() || msg.parts.len() > 8 { return Err(invalid_input()); }
        let role = match msg.role { Role::System => "system", Role::User => "user", Role::Assistant => "assistant" };
        let mut parts = Vec::with_capacity(msg.parts.len());
        for part in msg.parts {
            guard.check()?;
            if let ChatPart::Text(text) = part {
                if text.is_empty() || text.len() > 64 * 1024 || text.len() > 128 * 1024 - text_bytes {
                    return Err(invalid_input());
                }
                text_bytes += text.len();
                parts.push(json!({"type":"text", "text":text}));
                continue;
            }
            let (bytes, mime, size): (&[u8], _, fn(&[u8]) -> Option<(u32, u32)>) = match part {
                ChatPart::Png(b) => (b, "png", png_size),
                ChatPart::Jpeg(b) => (b, "jpeg", jpeg_size),
                ChatPart::Text(_) => unreachable!(),
            };
            if msg.role != Role::User || images >= 4 || bytes.len() > 2 * 1024 * 1024
                || bytes.len() > 4 * 1024 * 1024 - image_bytes { return Err(invalid_input()); }
            let (w, h) = size(bytes).ok_or_else(invalid_input)?;
            if w == 0 || h == 0 || w > 4096 || h > 4096 || w * h > 8_388_608 { return Err(invalid_input()); }
            images += 1;
            image_bytes += bytes.len();
            parts.push(json!({"type":"image_url", "image_url":{"url":inline(mime, bytes)}}));
        }
        let content = if !multipart.get(index).copied().unwrap_or(false) && matches!(msg.parts, [ChatPart::Text(_)]) {
            parts.pop().unwrap()["text"].take()
        } else { Value::Array(parts) };
        records.push(json!({"role":role, "content":content}));
    }
    let body = serde_json::to_vec(&json!({
        "model":MODEL, "stream":stream, "max_tokens":max_tokens, "temperature":temperature, "messages":records
    }))?;
    if body.len() > 6 * 1024 * 1024 { return Err(invalid_input()); }
    Ok(body)
}

/// Wait for a just-spawned engine using only bounded, attested metadata requests.
/// No chat body is written during warmup. A different peer is terminal.
pub fn wait_private_ready(engine: &PrivateEngine<'_>, grant_current: impl Fn() -> bool,
                          cancelled: impl Fn() -> bool) -> io::Result<()> {
    let authorize = || engine.authorize(grant_current());
    let guard = Guard { deadline: Instant::now() + Duration::from_secs(90), authorize: &authorize,
                        cancelled: &cancelled };
    loop {
        let mut body = Vec::new();
        let result = crate::http::request(engine.port, crate::http::Route::Models, &guard,
            |s| engine.verify(s), |part| { body.extend_from_slice(part); Ok(false) });
        guard.check()?;
        match result {
            Ok(()) => {
                let models: Value = serde_json::from_slice(&body).map_err(|_| crate::http::invalid("invalid model list"))?;
                if models["data"].as_array().is_some_and(|entries| entries.iter().any(|entry|
                    entry["id"].as_str().is_some_and(crate::expected))) { return Ok(()); }
                return Err(crate::http::invalid("unexpected local model"));
            }
            Err(e) if matches!(e.kind(), ErrorKind::ConnectionRefused | ErrorKind::ConnectionReset | ErrorKind::InvalidData) => {
                std::thread::sleep(Duration::from_millis(100));
            }
            Err(e) => return Err(e),
        }
    }
}

/// Stream private chat over one attested connection. grant_current must compare
/// the original request's grant against its current identity, including lock /
/// unlock transitions. The host owns clearing any already-displayed partial answer
/// when the grant changes. Callbacks should be prompt and must not log content.
pub fn stream_private(
    engine: &PrivateEngine<'_>, messages: &[ChatMessage<'_>], grant_current: impl Fn() -> bool,
    cancelled: impl Fn() -> bool, emit: impl FnMut(&str) -> io::Result<()>,
) -> io::Result<()> {
    let authorize = || engine.authorize(grant_current());
    let guard = Guard { deadline: Instant::now() + Duration::from_secs(90), cancelled: &cancelled,
                        authorize: &authorize };
    guard.check()?;
    let body = private_payload(messages, &guard, 650, true, &[])?;
    chat(engine.port, &body, &guard, |connected| engine.verify(connected), emit)
}

/// Match myrecall.stream_chat's interactive profile without changing the private FFI defaults.
pub fn stream_hub_chat(engine:&PrivateEngine<'_>, messages:&[ChatMessage<'_>], grant:impl Fn()->bool,
                       cancel:impl Fn()->bool, emit:impl FnMut(&str)->io::Result<()>) -> io::Result<()> {
    let authorize=||engine.authorize(grant());
    let guard=Guard {deadline:Instant::now()+Duration::from_secs(90),cancelled:&cancel,authorize:&authorize};
    guard.check()?;
    let body=payload_with_temperature(messages,&guard,900,true,&[],0.6)?;
    chat(engine.port,&body,&guard,|connected|engine.verify(connected),emit)
}

#[cfg(test)]
mod tests {
    use super::*;

    // A generated 1x1 PNG. Use committed fixture bytes rather than touching a desktop or clipboard.
    const PNG: &[u8] = &[137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,0,0,0,1,0,0,0,1,8,2,0,0,0,144,119,83,222,0,0,0,12,73,68,65,84,120,156,99,144,49,93,5,0,1,108,0,252,93,96,46,234,0,0,0,0,73,69,78,68,174,66,96,130];

    #[test]
    fn typed_parts_generate_only_inline_image_and_role_fields() {
        let guard = Guard {deadline: Instant::now() + Duration::from_secs(1),
                           cancelled: &|| false, authorize: &|| Ok(())};
        let parts = [ChatPart::Text("Describe this fixture."), ChatPart::Png(PNG)];
        let request = private_payload(&[ChatMessage {role: Role::User, parts: &parts}], &guard, 650, true, &[]).unwrap();
        let value: Value = serde_json::from_slice(&request).unwrap();
        assert_eq!(value["messages"][0]["role"], "user");
        assert_eq!(value["messages"][0]["content"][0]["text"], "Describe this fixture.");
        let url = value["messages"][0]["content"][1]["image_url"]["url"].as_str().unwrap();
        assert_eq!(url, "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQMV0FAAFsAPxdYC7qAAAAAElFTkSuQmCC");
        assert_eq!(inline("png", &[1]), "data:image/png;base64,AQ==");
        assert_eq!(inline("png", &[1, 2]), "data:image/png;base64,AQI=");
        assert_eq!(inline("png", &[1, 2, 3]), "data:image/png;base64,AQID");

        let mut huge = PNG.to_vec();
        huge[16..20].copy_from_slice(&u32::MAX.to_be_bytes());
        let parts = [ChatPart::Png(&huge)];
        assert_eq!(private_payload(&[ChatMessage {role: Role::User, parts: &parts}], &guard, 650, true, &[])
                   .unwrap_err().kind(), ErrorKind::InvalidInput);
    }
}

