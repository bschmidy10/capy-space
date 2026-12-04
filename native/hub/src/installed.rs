//! An installed hub has a fixed profile and one Windows Hello policy for every route.
use capy_session::{Availability, GrantId, HelloLock};
use serde_json::{json, Value};
use std::{
    ffi::OsStr, fs::{File, OpenOptions}, io::{self, Read},
    os::windows::{ffi::OsStrExt, fs::{MetadataExt, OpenOptionsExt}, io::AsRawHandle},
    path::{Component, Path, PathBuf, Prefix}, sync::{Arc, OnceLock, atomic::{AtomicBool, Ordering}}, time::Duration,
};

#[link(name = "kernel32")]
extern "system" { fn GetDriveTypeW(root: *const u16) -> u32; }
#[link(name = "bcrypt", kind = "raw-dylib")]
extern "system" { fn BCryptGenRandom(handle: *mut std::ffi::c_void, buffer: *mut u8, len: u32, flags: u32) -> i32; }

fn invalid() -> io::Error { io::Error::new(io::ErrorKind::InvalidData, "Invalid Capy installation or protection settings.") }

pub(super) fn random_id()->io::Result<[u8;16]> {
    let mut id=[0;16];
    if unsafe { BCryptGenRandom(std::ptr::null_mut(), id.as_mut_ptr(), 16, 2) } != 0 { return Err(invalid()); }
    Ok(id)
}

pub(super) fn plain(path: &Path, directory: bool) -> io::Result<File> {
    // Open the entry itself and pin it against renames while inspecting its attributes.
    let mut options = OpenOptions::new();
    options.read(true).share_mode(if directory {1 | 2} else {1}).custom_flags(0x00200000 | 0x02000000);
    if directory { options.access_mode(0x80); } // FILE_READ_ATTRIBUTES
    let file = options.open(path)?;
    let info = file.metadata()?;
    if info.file_attributes() & (0x0400 | 0x1000 | 0x40000 | 0x400000) != 0 || info.is_dir() != directory {
        return Err(invalid());
    }
    if !directory {
        use windows_sys::Win32::Storage::FileSystem::{GetFileInformationByHandle,BY_HANDLE_FILE_INFORMATION};
        let mut identity: BY_HANDLE_FILE_INFORMATION=unsafe { std::mem::zeroed() };
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(),&mut identity) }==0 {
            return Err(io::Error::last_os_error());
        }
        if !info.is_file() || identity.nNumberOfLinks!=1 {return Err(invalid());}
    }
    Ok(file)
}

pub(super) fn read_bounded(path: &Path, limit: u64) -> io::Result<Vec<u8>> {
    let file = plain(path, false)?;
    let size=file.metadata()?.len();
    if size>limit {return Err(invalid());}
    let mut buf = Vec::with_capacity(size as usize);
    file.take(limit + 1).read_to_end(&mut buf)?;
    if buf.len() as u64 > limit { return Err(invalid()); }
    Ok(buf)
}

struct Settings { port: u16, enabled: bool, minutes: u64, presentation: Value }

impl Settings {
    fn parse(bytes: &[u8]) -> io::Result<Self> {
        let value: Value = serde_json::from_slice(bytes.strip_prefix(&[0xef,0xbb,0xbf]).unwrap_or(bytes))?;
        let object = value.as_object().ok_or_else(invalid)?;
        let number = |name: &str, default: u64| -> io::Result<u64> {
            object.get(name).map_or(Ok(default), |v| v.as_u64().ok_or_else(invalid))
        };
        let port = u16::try_from(number("web_port", 18200)?).map_err(|_| invalid())?;
        let minutes = number("lock_minutes", 0)?;
        let enabled = object.get("lock_with_hello").map_or(Ok(true), |v| v.as_bool().ok_or_else(invalid))?;
        if port == 0 || minutes > 240 { return Err(invalid()); }
        let option = |key:&str, allowed:&[&str], fallback:&str| {
            object.get(key).and_then(Value::as_str).filter(|v|allowed.contains(v)).unwrap_or(fallback).to_owned()
        };
        let presentation=json!({"theme":option("theme",&["dark","light","auto"],"auto"),
            "hub_style":option("hub_style",&["overlay","active","window"],"overlay"),
            "retention_days":object.get("retention_days").and_then(Value::as_u64).filter(|v|(1..=3650).contains(v)).unwrap_or(30)});
        Ok(Self { port, enabled, minutes,presentation })
    }
}

pub struct BootProfile {
    root: PathBuf, token: String, settings: Settings, directories: Vec<File>,
}

impl BootProfile {
    pub fn from_executable(executable: &Path) -> io::Result<Self> {
        let bin = executable.parent().ok_or_else(invalid)?;
        if bin.file_name() != Some(OsStr::new("bin")) || executable.file_name() != Some(OsStr::new("capy-hub.exe")) {
            return Err(invalid());
        }
        let root = bin.parent().ok_or_else(invalid)?;
        let mut parts = root.components();
        if !matches!(parts.next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_)))
            || parts.next() != Some(Component::RootDir) || parts.as_path().as_os_str().is_empty()
            || !parts.all(|part| matches!(part, Component::Normal(_))) { return Err(invalid()); }
        let data = root.join("data");
        let mut parents: Vec<_> = data.ancestors().collect();
        parents.reverse();
        let base: Vec<u16> = parents[0].as_os_str().encode_wide().chain(Some(0)).collect();
        if !matches!(unsafe { GetDriveTypeW(base.as_ptr()) }, 2 | 3 | 6) { return Err(invalid()); }
        let mut directories = Vec::new();
        for dir in parents.into_iter().skip(1) { directories.push(plain(dir, true)?); }
        directories.push(plain(bin, true)?);
        let settings = Settings::parse(&read_bounded(&root.join("config.json"), 1024*1024)?)?;
        let token = String::from_utf8(read_bounded(&data.join("token.txt"), 256)?).map_err(|_|invalid())?;
        let token = token.trim_end_matches(['\r','\n']).to_owned();
        if !super::valid_token_format(&token) { return Err(invalid()); }
        Ok(Self { root: root.to_owned(), token, settings, directories })
    }
    pub fn port(&self) -> u16 { self.settings.port }
    pub fn activate(self) -> io::Result<(String, Arc<Installed>)> {
        let session = capy_session::Session::for_installation(&self.root, self.token.as_bytes())?;
        let duration = (self.settings.minutes > 0).then(|| Duration::from_secs(self.settings.minutes * 60));
        let unprotected_grant = random_id()?;
        let installed = Arc::new(Installed {root:self.root, _directories:self.directories,
            hello:HelloLock::new(session,duration), timed:duration.is_some(), presentation:self.settings.presentation, enabled:self.settings.enabled, availability:OnceLock::new(),
            closed:AtomicBool::new(false), unprotected_grant});
        if installed.enabled {
            let weak = Arc::downgrade(&installed);
            std::thread::Builder::new().name("capy-hello-availability".into()).spawn(move || {
                let result = capy_session::availability().ok();
                if let Some(installed) = weak.upgrade() { let _ = installed.availability.set(result); }
            })?;
        }
        Ok((self.token, installed))
    }
}

pub struct Installed {
    root: PathBuf, _directories: Vec<File>, hello: HelloLock, enabled: bool,
    timed: bool, presentation: Value,
    availability: OnceLock<Option<Availability>>, closed: AtomicBool, unprotected_grant: GrantId,
}
impl Installed {
    pub(crate) fn root(&self) -> &Path { &self.root }
    fn required(&self) -> bool {
        Availability::protection_required(self.enabled, self.availability.get().copied().flatten())
    }
    pub(crate) fn capture(&self) -> Option<GrantId> {
        if self.closed.load(Ordering::Acquire) { None }
        else if self.required() { self.hello.current_grant() } else { Some(self.unprotected_grant) }
    }
    pub(crate) fn valid(&self, expected: &GrantId) -> bool {
        !self.closed.load(Ordering::Acquire) && if self.required() { self.hello.validate_grant(expected) }
        else { *expected == self.unprotected_grant }
    }
    pub(crate) fn close(&self) { self.closed.store(true,Ordering::Release); }
    pub(super) fn presentation(&self)->&Value { &self.presentation }
    pub(super) fn lock_details(&self,grant:Option<&GrantId>)->Value {
        let available=self.availability.get().copied().flatten().map(|v|match v {
            Availability::Available=>"Available",Availability::DeviceNotPresent=>"DeviceNotPresent",
            Availability::NotConfiguredForUser=>"NotConfiguredForUser",Availability::DisabledByPolicy=>"DisabledByPolicy",
            Availability::DeviceBusy=>"DeviceBusy"
        });
        json!({"locked":grant.is_none(),"required":self.required(),"hello":available,
            "duration":if self.timed {"timed"} else {"windows_session"},
            "minutes_left":grant.and_then(|g|self.hello.minutes_left(g))})
    }
    pub(crate) fn status(&self) -> Value { json!({"locked": self.capture().is_none()}) }
    pub(crate) fn lock(&self) -> Value {
        let required = self.required();
        // The broker may already be absent. The local manual fence closes first.
        let _ = self.hello.revoke();
        json!({"locked":required})
    }
    pub(crate) fn unlock(&self) -> Value {
        if self.closed.load(Ordering::Acquire) { return json!({"unlocked":false,"result":"Locked"}); }
        if !self.required() { return json!({"unlocked":true}); }
        match self.hello.verify_user_initiated() {
            Ok(id) if self.valid(&id) => json!({"unlocked":true,"result":"Verified"}),
            Ok(_) => json!({"unlocked":false,"result":"Locked"}),
            Err(error) => {
                let reason = error.to_string();
                let result = match reason.as_str() {
                    "Canceled" | "DeviceNotPresent" | "DeviceBusy" | "DisabledByPolicy" |
                    "NotConfiguredForUser" | "RetriesExhausted" => reason.as_str(),
                    _ => "Verification unavailable",
                };
                json!({"unlocked":false,"result":result})
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_bad_protection_settings() {
        for document in [r#"{"lock_with_hello":"false"}"#, r#"{"lock_minutes":241}"#, r#"{"lock_minutes":-1}"#,
                         r#"{"web_port":65536}"#, r#"{"web_port":0}"#, "true", "[]", "{"] {
            assert!(Settings::parse(document.as_bytes()).is_err(), "{document}");
        }
        let defaults = Settings::parse(b"{}").unwrap();
        assert!(defaults.enabled);
        assert_eq!(defaults.minutes,0);
        assert_eq!(defaults.port,18200);
    }
}
