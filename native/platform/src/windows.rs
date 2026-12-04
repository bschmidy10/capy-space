use super::{Command, Error, Status};
use std::collections::HashSet;
use std::ffi::{c_void, OsString};
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::path::{Component, Path, PathBuf, Prefix};
use std::ptr::{null, null_mut};

type Handle = isize;
const TITLES: &[&str] = &["Capy Space", "Capy Here", "MyRecall"];
const DISCOVERY_BUDGET: std::time::Duration = std::time::Duration::from_secs(3);
const TIMEOUT_MS: u32 = 3000;
const WM_COPYDATA: u32 = 0x004a;
const SMTO_BLOCK: u32 = 1;
const SMTO_ABORTIFHUNG: u32 = 2;
const SMTO_ERRORONEXIT: u32 = 0x20;

#[repr(C)]
struct CopyData {
    tag: usize,
    bytes: u32,
    data: *const u16,
}

#[repr(C)]
struct Guid(u32, u16, u16, [u8; 8]);

#[link(name = "user32")]
extern "system" {
    fn GetDesktopWindow() -> Handle;
    fn FindWindowExW(parent: Handle, after: Handle, class: *const u16, title: *const u16) -> Handle;
    fn GetWindowTextW(hwnd: Handle, buf: *mut u16, len: i32) -> i32;
    fn GetClassNameW(hwnd: Handle, buf: *mut u16, len: i32) -> i32;
    fn GetWindowThreadProcessId(hwnd: Handle, pid: *mut u32) -> u32;
    fn IsWindowVisible(hwnd: Handle) -> i32;
    fn AllowSetForegroundWindow(pid: u32) -> i32;
    fn SendMessageTimeoutW(hwnd: Handle, msg: u32, wp: usize, lp: isize, flags: u32,
                           timeout: u32, result: *mut usize) -> isize;
}

#[link(name = "kernel32")]
extern "system" {
    fn SetLastError(code: u32);
    fn GetLastError() -> u32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Handle;
    fn CloseHandle(handle: Handle) -> i32;
    fn QueryFullProcessImageNameW(process: Handle, flags: u32, buf: *mut u16, len: *mut u32) -> i32;
    fn WaitForSingleObject(handle: Handle, timeout: u32) -> u32;
    fn CompareStringOrdinal(a: *const u16, na: i32, b: *const u16, nb: i32, ignore_case: i32) -> i32;
}

#[link(name = "dwmapi", kind = "raw-dylib")]
extern "system" {
    fn DwmGetWindowAttribute(hwnd: Handle, attribute: u32, data: *mut c_void, len: u32) -> i32;
}

#[link(name = "shell32", kind = "raw-dylib")]
extern "system" {
    fn SHGetKnownFolderPath(id: *const Guid, flags: u32, token: Handle, path: *mut *mut u16) -> i32;
}

#[link(name = "ole32", kind = "raw-dylib")]
extern "system" {
    fn CoTaskMemFree(mem: *mut c_void);
}

fn installed_image() -> Result<PathBuf, Error> {
    // FOLDERID_LocalAppData, same per-user shell folder as Program.Root.
    const LOCAL: Guid = Guid(0xf1b32785, 0x6fba, 0x4fcf, [0x9d,0x55,0x7b,0x8e,0x7f,0x15,0x70,0x91]);
    let mut raw = null_mut();
    let hr = unsafe { SHGetKnownFolderPath(&LOCAL, 0x4000, 0, &mut raw) }; // KF_FLAG_DONT_VERIFY
    if raw.is_null() { return Err(Error::InstallPath); }
    let path = if hr >= 0 {
        // The shell returns an allocated, NUL-terminated UTF-16 path.
        let mut n = 0;
        unsafe {
            while *raw.add(n) != 0 { n += 1; }
            Some(PathBuf::from(OsString::from_wide(std::slice::from_raw_parts(raw, n))))
        }
    } else { None };
    unsafe { CoTaskMemFree(raw.cast()); }
    let path = path.ok_or(Error::InstallPath)?;
    if !path.is_absolute() || !matches!(path.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_))) {
        return Err(Error::InstallPath);
    }
    Ok(path.join(r"MyRecall\overlay\bin\MyRecallOverlay.exe"))
}

fn wide(s: &str) -> Vec<u16> { s.encode_utf16().chain(Some(0)).collect() }

fn matches_window(hwnd: Handle, title: &[u16]) -> Result<bool, Error> {
    // FindWindowExW's caption matching is case-insensitive. Both production clients
    // compare the full title case-sensitively, then the WinForms class prefix.
    let mut name = [0u16; 128];
    let n = unsafe { GetWindowTextW(hwnd, name.as_mut_ptr(), name.len() as i32) };
    if n <= 0 { return Err(Error::TargetChanged); }
    if &name[..n as usize] != title { return Ok(false); }
    let n = unsafe { GetClassNameW(hwnd, name.as_mut_ptr(), name.len() as i32) };
    if n <= 0 { return Err(Error::TargetChanged); }
    Ok(String::from_utf16_lossy(&name[..n as usize]).starts_with("WindowsForms"))
}

struct Process(Handle);
impl Drop for Process {
    fn drop(&mut self) { unsafe { CloseHandle(self.0); } }
}

impl Process {
    fn for_image(pid: u32, image: &[u16]) -> Option<Self> {
        if pid == 0 { return None; }
        let handle = unsafe { OpenProcess(0x1000 | 0x100000, 0, pid) }; // QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        if handle == 0 { return None; }
        let process = Process(handle);
        let mut buf = vec![0; 32768];
        let mut n = buf.len() as u32;
        if unsafe { QueryFullProcessImageNameW(handle, 0, buf.as_mut_ptr(), &mut n) } == 0 { return None; }
        // Compare the complete executable path without opening a file, resolving a network
        // path, or accepting a basename, prefix, or user-specified executable.
        if unsafe { CompareStringOrdinal(buf.as_ptr(), n as i32, image.as_ptr(), image.len() as i32, 1) } != 2 {
            return None;
        }
        Some(process)
    }
}

struct Host {
    hwnd: Handle,
    title: Vec<u16>,
    pid: u32,
    thread_id: u32,
    process: Process,
}

impl Host {
    fn check(&self) -> Result<(), Error> {
        let mut pid = 0;
        if unsafe { WaitForSingleObject(self.process.0, 0) } != 258 // WAIT_TIMEOUT = still running
            || unsafe { GetWindowThreadProcessId(self.hwnd, &mut pid) } != self.thread_id
            || pid != self.pid || !matches_window(self.hwnd, &self.title)? {
            return Err(Error::TargetChanged);
        }
        Ok(())
    }

    fn message(&self, msg: u32, param: isize) -> Result<usize, Error> {
        self.check()?;
        let mut result = 0;
        let ok = unsafe {
            SendMessageTimeoutW(self.hwnd, msg, 0, param, SMTO_BLOCK | SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT,
                                TIMEOUT_MS, &mut result)
        };
        if ok == 0 { Err(Error::DeliveryFailed) } else { Ok(result) }
    }

    fn status(&self) -> Result<Status, Error> {
        let responsive = match self.message(0, 0) { // WM_NULL has no overlay side effects
            Ok(_) => true,
            Err(Error::DeliveryFailed) => false,
            Err(err) => return Err(err),
        };
        self.check()?;
        let visible = if unsafe { IsWindowVisible(self.hwnd) } == 0 {
            Some(false)
        } else {
            let mut cloak: u32 = 0;
            let hr = unsafe { DwmGetWindowAttribute(self.hwnd, 14, (&mut cloak as *mut u32).cast(), 4) };
            (hr >= 0).then_some(cloak == 0)
        };
        Ok(Status::Host { responsive, visible })
    }

    fn send(&self, command: Command) -> Result<(), Error> {
        if matches!(command, Command::Show(_) | Command::ExplicitHome) {
            self.check()?;
            // Best effort, as in hubwin.overlay_cmd. The host performs activation.
            unsafe { AllowSetForegroundWindow(self.pid); }
        }
        let units = wide(command.wire());
        let packet = CopyData { tag: 0, bytes: (units.len() * 2) as u32, data: units.as_ptr() };
        match self.message(WM_COPYDATA, &packet as *const CopyData as isize)? {
            1 => Ok(()),
            _ => Err(Error::Rejected),
        }
    }
}

fn discover(image: &Path, titles: &[&str]) -> Result<Option<Host>, Error> {
    let image: Vec<_> = image.as_os_str().encode_wide().collect();
    let mut found: Option<Host> = None;
    let desktop = unsafe { GetDesktopWindow() };
    if desktop == 0 { return Err(Error::TargetChanged); }
    let started = std::time::Instant::now();
    for name in titles {
        let wide_title = wide(name);
        let title = &wide_title[..wide_title.len() - 1];
        let mut after = 0;
        let mut visited = HashSet::new();
        loop {
            // USER32 filters captions. Same-caption windows of other classes
            // do not count toward ambiguity. Bound discovery under desktop churn.
            if started.elapsed() >= DISCOVERY_BUDGET { return Err(Error::TargetChanged); }
            unsafe { SetLastError(0); }
            let hwnd = unsafe { FindWindowExW(desktop, after, null(), wide_title.as_ptr()) };
            if hwnd == 0 {
                if unsafe { GetLastError() } != 0 { return Err(Error::TargetChanged); }
                break;
            }
            if !visited.insert(hwnd) { return Err(Error::TargetChanged); }
            after = hwnd;
            if !matches_window(hwnd, title)? { continue; }
            let mut pid = 0;
            let thread_id = unsafe { GetWindowThreadProcessId(hwnd, &mut pid) };
            if thread_id == 0 { return Err(Error::TargetChanged); }
            // Launching on a false absence can forward via the C# single-instance host.
            let process = Process::for_image(pid, &image).ok_or(Error::Unverified)?;
            let host = Host { hwnd, title: title.to_vec(), pid, thread_id, process };
            host.check()?;
            if found.is_some() { return Err(Error::Ambiguous); }
            found = Some(host);
        }
    }
    Ok(found)
}

pub(super) fn status() -> Result<Status, Error> {
    match discover(&installed_image()?, TITLES)? {
        Some(host) => host.status(),
        None => Ok(Status::Absent),
    }
}

pub(super) fn send(command: Command) -> Result<(), Error> {
    discover(&installed_image()?, TITLES)?.ok_or(Error::Absent)?.send(command)
}

#[cfg(test)]
mod tests;
