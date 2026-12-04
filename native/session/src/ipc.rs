//! Local per-logon kernel objects, byte-compatible with app/hello_session.py.
use crate::{denied, GrantId};
use sha2::{Digest, Sha256};
use std::io::{self, Result};
use std::os::windows::ffi::OsStrExt;
use std::path::Path;
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicU8, Ordering};
use windows_sys::Win32::{
    Foundation::*, Globalization::*, Security::Cryptography::*, Security::*,
    System::Memory::*, System::Threading::*,
};

pub(crate) const PREFIX: &str = "Local\\MyRecall.Hello.";
pub(crate) const ZERO: GrantId = [0; 16];
pub(crate) fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub(crate) fn namespace(root: &Path, token: &[u8], luid: [u8; 8]) -> Result<String> {
    // Python's bytes.strip(), ntpath.normcase(), then os.fsencode (Windows UTF-8).
    let whitespace = |b: &u8| b" \t\n\r\x0b\x0c".contains(b);
    let start = token.iter().position(|b| !whitespace(b)).unwrap_or(token.len());
    let end = token.iter().rposition(|b| !whitespace(b)).map_or(start, |i| i + 1);
    let token = &token[start..end];
    if token.len() < 16 || !root.is_absolute() { return Err(denied()); }
    let wide: Vec<u16> = root.as_os_str().encode_wide().map(|c| if c == 47 { 92 } else { c }).collect();
    let len = i32::try_from(wide.len()).map_err(|_| denied())?;
    let map = |dst, n| unsafe {
        LCMapStringEx([0u16].as_ptr(), LCMAP_LOWERCASE, wide.as_ptr(), len, dst, n, null(), null(), 0)
    };
    let size = map(null_mut(), 0);
    if size <= 0 { return Err(io::Error::last_os_error()); }
    let mut folded = vec![0u16; size as usize];
    if map(folded.as_mut_ptr(), size) != size { return Err(io::Error::last_os_error()); }
    let path = String::from_utf16(&folded).map_err(|_| denied())?;
    let digest;
    let key = if token.len() > 64 { digest = Sha256::digest(token); digest.as_slice() } else { token };
    let mut inner = [0x36; 64];
    let mut outer = [0x5c; 64];
    for (i, &b) in key.iter().enumerate() { inner[i] ^= b; outer[i] ^= b; }
    let body = Sha256::new().chain_update(inner).chain_update(path.as_bytes())
        .chain_update([0]).chain_update(luid).finalize();
    Ok(format!("{PREFIX}{}", hex(&Sha256::new().chain_update(outer).chain_update(body).finalize())))
}

pub(crate) fn logon_id() -> Result<[u8; 8]> {
    let mut stats: TOKEN_STATISTICS = unsafe { std::mem::zeroed() };
    let mut returned = 0;
    let size = size_of::<TOKEN_STATISTICS>() as u32;
    // GetCurrentProcessToken pseudo-handle.
    check(unsafe { GetTokenInformation(-4isize as HANDLE, TokenStatistics, (&mut stats as *mut TOKEN_STATISTICS).cast(), size, &mut returned) })?;
    if returned < size { return Err(denied()); }
    let id = stats.AuthenticationId;
    Ok(((i64::from(id.HighPart) << 32) | i64::from(id.LowPart)).to_le_bytes())
}

pub(crate) fn random() -> Result<GrantId> {
    let mut bytes = ZERO;
    if unsafe { BCryptGenRandom(null_mut(), bytes.as_mut_ptr(), 16, BCRYPT_USE_SYSTEM_PREFERRED_RNG) } != 0 || bytes == ZERO {
        return Err(denied());
    }
    Ok(bytes)
}
pub(crate) fn check(ok: i32) -> Result<()> {
    if ok == 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
}
fn wide(name: &str) -> Vec<u16> { name.encode_utf16().chain([0]).collect() }

pub(crate) struct Handle(pub HANDLE);
impl Handle {
    fn new(raw: HANDLE) -> Result<Self> {
        if raw.is_null() { Err(io::Error::last_os_error()) } else { Ok(Self(raw)) }
    }
    pub fn event(name: &str, manual: bool) -> Result<Self> {
        let name = wide(name);
        unsafe {
            SetLastError(0);
            let h = Self::new(CreateEventW(null(), manual as i32, 0, name.as_ptr()))?;
            if GetLastError() == ERROR_ALREADY_EXISTS { return Err(denied()); }
            Ok(h)
        }
    }
    pub fn open(name: &str) -> Result<Option<Self>> {
        match Self::new(unsafe { OpenEventW(0x100002, 0, wide(name).as_ptr()) }) {
            Err(e) if e.raw_os_error() == Some(ERROR_FILE_NOT_FOUND as i32) => Ok(None),
            other => other.map(Some),
        }
    }
    pub fn signal(&self) -> Result<()> { check(unsafe { SetEvent(self.0) }) }
    pub fn pending(&self) -> bool { unsafe { WaitForSingleObject(self.0, 0) == WAIT_TIMEOUT } }
}
impl Drop for Handle { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }

pub(crate) struct Gate(Handle);
impl Gate {
    pub fn enter(name: &str) -> Result<Self> {
        let h = Handle::new(unsafe { CreateMutexW(null(), 0, wide(&format!("{name}.gate")).as_ptr()) })?;
        match unsafe { WaitForSingleObject(h.0, 5000) } {
            WAIT_OBJECT_0 | WAIT_ABANDONED => Ok(Self(h)),
            _ => Err(denied()),
        }
    }
}
impl Drop for Gate { fn drop(&mut self) { unsafe { ReleaseMutex(self.0.0); } } }

pub(crate) struct Mapping { view: MEMORY_MAPPED_VIEW_ADDRESS, _handle: Handle }
impl Mapping {
    pub fn open(name: &str) -> Result<Self> {
        let h = Handle::new(unsafe { CreateFileMappingW(INVALID_HANDLE_VALUE, null(), PAGE_READWRITE, 0, 32, wide(&format!("{name}.current")).as_ptr()) })?;
        let view = unsafe { MapViewOfFile(h.0, FILE_MAP_WRITE, 0, 0, 32) };
        if view.Value.is_null() { return Err(io::Error::last_os_error()); }
        Ok(Self { view, _handle: h })
    }
    fn slot(&self, challenge: bool) -> &[AtomicU8; 16] {
        // Page-aligned 32-byte shared view stays mapped for this borrow. Each
        // slot has a single writer under its protocol mutex. Never lend &mut.
        unsafe { &*self.view.Value.cast::<[AtomicU8; 16]>().add(challenge as usize) }
    }
    pub fn read(&self, challenge: bool) -> GrantId {
        std::array::from_fn(|i| self.slot(challenge)[i].load(Ordering::SeqCst))
    }
    pub fn write(&self, challenge: bool, bytes: GrantId) {
        for (a, b) in self.slot(challenge).iter().zip(bytes) { a.store(b, Ordering::SeqCst); }
    }
}
impl Drop for Mapping { fn drop(&mut self) { unsafe { UnmapViewOfFile(self.view); } } }

pub(crate) fn attempt(name: &str, nonce: GrantId) -> String { format!("{name}.{}", hex(&nonce)) }
pub(crate) fn challenge(name: &str, map: &Mapping, expected: Option<GrantId>) -> Result<GrantId> {
    let _checks = Gate::enter(&format!("{name}.checks"))?;
    let (nonce, cancel, probe) = {
        let _gate = Gate::enter(name)?;
        let nonce = map.read(false);
        if nonce == ZERO || expected.is_some_and(|id| id != nonce) { return Err(denied()); }
        let a = attempt(name, nonce);
        let cancel = Handle::open(&format!("{a}.cancel"))?.ok_or_else(denied)?;
        if !cancel.pending() { return Err(denied()); }
        let probe = Handle::open(&format!("{a}.probe"))?.ok_or_else(|| crate::why("DeviceBusy"))?;
        (nonce, cancel, probe)
    };
    let fresh = random()?;
    let reply = Handle::event(&format!("{}{}", attempt(name, nonce), hex(&fresh)), true)?;
    map.write(true, fresh);
    probe.signal()?;
    let handles = [cancel.0, reply.0];
    let outcome = unsafe { WaitForMultipleObjects(2, handles.as_ptr(), 0, 750) };
    let _gate = Gate::enter(name)?;
    if !cancel.pending() || map.read(false) != nonce { return Err(denied()); }
    if outcome != WAIT_OBJECT_0 + 1 {
        return Err(if outcome == WAIT_TIMEOUT { crate::why("DeviceBusy") } else { denied() });
    }
    Ok(nonce)
}
