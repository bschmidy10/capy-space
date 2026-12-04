//! Authenticate the server side of this TCP connection, before opening the credential.
use std::{
    ffi::{OsStr, OsString, c_void},
    fs::File, io::{self, Read}, mem::{size_of, zeroed},
    net::TcpStream, os::windows::{ffi::OsStringExt, io::{AsRawHandle, FromRawHandle, OwnedHandle}},
    path::{Component, Path, PathBuf, Prefix},
    sync::{Arc, RwLock, RwLockReadGuard},
};
use windows_sys::Win32::{
    Foundation::{LocalFree, WAIT_TIMEOUT},
    System::{JobObjects::IsProcessInJob, Threading::*}, UI::Shell::CommandLineToArgvW,
};
use crate::job::ChildJob;

pub(crate) fn refused() -> io::Error {
    io::Error::new(io::ErrorKind::PermissionDenied, "Could not verify the local Capy service")
}

fn local_path(path: &Path) -> Option<String> {
    let text = path.to_str()?;
    let mut components = path.components();
    let Some(Component::Prefix(prefix)) = components.next() else { return None };
    if !matches!(prefix.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_))
        || components.next() != Some(Component::RootDir)
        || !components.all(|c| matches!(c, Component::Normal(_))) { return None; }
    Some(text.strip_prefix(r"\\?\").unwrap_or(text).replace('/', "\\"))
}

fn same_path(a: &Path, b: &Path) -> bool {
    local_path(a).zip(local_path(b)).is_some_and(|(a,b)| a.eq_ignore_ascii_case(&b))
}

fn live(process: &OwnedHandle) -> io::Result<()> {
    if unsafe { WaitForSingleObject(process.as_raw_handle(), 0) } == WAIT_TIMEOUT {
        Ok(())
    } else { Err(refused()) }
}

fn open_pid(pid: u32) -> io::Result<OwnedHandle> {
    let h = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE, 0, pid) };
    if h.is_null() { Err(refused()) } else { Ok(unsafe { OwnedHandle::from_raw_handle(h) }) }
}

#[link(name="ntdll", kind="raw-dylib")]
extern "system" {
    fn NtQueryInformationProcess(process: *mut c_void, class: u32, buffer: *mut c_void,
                                 capacity: u32, used: *mut u32) -> i32;
}
#[repr(C)]
struct ProcessBasic {
    exit_status: i32, peb: *mut c_void, affinity: usize, priority: i32, pid: usize, parent: usize,
}
fn parent_pid(handle: &OwnedHandle) -> io::Result<u32> {
    let mut basic: ProcessBasic = unsafe { zeroed() };
    let mut used = 0;
    let len = size_of::<ProcessBasic>() as u32;
    let rc = unsafe { NtQueryInformationProcess(handle.as_raw_handle(), 0,
        (&mut basic as *mut ProcessBasic).cast(), len, &mut used) };
    if rc < 0 || used != len { return Err(refused()); }
    u32::try_from(basic.parent).map_err(|_| refused())
}

#[repr(C)]
struct UnicodeString { len: u16, capacity: u16, data: *const u16 }

fn arguments(handle: &OwnedHandle) -> io::Result<Vec<OsString>> {
    // ProcessCommandLineInformation returns a UNICODE_STRING pointing into the
    // caller's buffer. Validate its extent before passing a local copy to Shell32.
    const BYTES: usize = 128 * 1024;
    let mut buf = vec![0usize; BYTES / size_of::<usize>()];
    let mut used = 0;
    let rc = unsafe { NtQueryInformationProcess(handle.as_raw_handle(), 60,
        buf.as_mut_ptr().cast(), BYTES as u32, &mut used) };
    if rc < 0 || !(size_of::<UnicodeString>()..=BYTES).contains(&(used as usize)) {
        return Err(refused());
    }
    let descriptor = unsafe { &*buf.as_ptr().cast::<UnicodeString>() };
    let start = descriptor.data as usize;
    let base = buf.as_ptr() as usize;
    let len = descriptor.len as usize;
    if len == 0 || len % 2 != 0 || descriptor.len > descriptor.capacity || start % 2 != 0
        || start < base + size_of::<UnicodeString>() || start > base + used as usize
        || len > base + used as usize - start { return Err(refused()); }
    let mut line = unsafe { std::slice::from_raw_parts(descriptor.data, len / 2) }.to_vec();
    if line.contains(&0) { return Err(refused()); }
    line.push(0);
    let mut argc = 0;
    let argv = unsafe { CommandLineToArgvW(line.as_ptr(), &mut argc) };
    if argv.is_null() { return Err(refused()); }
    let args = if argc == 2 {
        let mut args = Vec::with_capacity(2);
        for &p in unsafe { std::slice::from_raw_parts(argv, 2) } {
            let mut n = 0;
            while unsafe { *p.add(n) } != 0 { n += 1; }
            args.push(OsString::from_wide(unsafe { std::slice::from_raw_parts(p, n) }));
        }
        Ok(args)
    } else { Err(refused()) };
    unsafe { LocalFree(argv.cast()); }
    args
}

struct SocketPeer { pid: u32, image: PathBuf, handle: OwnedHandle }
impl SocketPeer {
    fn identify(socket: &TcpStream) -> io::Result<Self> {
        let (pid, image) = capy_runtime::peer_identity(socket).map_err(|_| refused())?;
        let handle = open_pid(pid)?;
        let peer = Self { pid, image, handle };
        peer.recheck(socket)?;
        Ok(peer)
    }
    fn recheck(&self, socket: &TcpStream) -> io::Result<()> {
        live(&self.handle)?;
        let (pid, image) = capy_runtime::peer_identity(socket).map_err(|_| refused())?;
        if pid != self.pid || !same_path(&image, &self.image) { return Err(refused()); }
        live(&self.handle)
    }
}

fn base_interpreter(exe: &Path) -> Option<PathBuf> {
    if !["python.exe", "pythonw.exe"].iter().any(|s| exe.file_name() == Some(OsStr::new(s))) { return None; }
    let scripts = exe.parent()?;
    if !scripts.ends_with("Scripts") { return None; }
    let mut text = String::new();
    File::open(scripts.parent()?.join("pyvenv.cfg")).ok()?.take(16385).read_to_string(&mut text).ok()?;
    if text.len() > 16384 { return None; }
    let home = text.lines().filter_map(|l| l.split_once('=')).find(|(k,_)| k.trim() == "home")?.1.trim();
    let base = Path::new(home).join(exe.file_name()?);
    local_path(&base)?;
    Some(base)
}

struct Pin {
    process: OwnedHandle, job: Option<OwnedHandle>, exe: PathBuf, script: PathBuf, base: Option<PathBuf>,
}
impl Pin {
    fn accepts(&self, peer: &SocketPeer) -> io::Result<()> {
        live(&self.process)?;
        let root_pid = unsafe { GetProcessId(self.process.as_raw_handle()) };
        if root_pid == 0 { return Err(refused()); }
        if root_pid == peer.pid && same_path(&peer.image, &self.exe) { return Ok(()); }
        // A Windows venv launcher waits on a direct child running the fixed
        // base interpreter. Helpers in the job cannot stand in for that child.
        let base = self.base.as_ref().ok_or_else(refused)?;
        let job = self.job.as_ref().ok_or_else(refused)?;
        if !same_path(&peer.image, base) || parent_pid(&peer.handle)? != root_pid { return Err(refused()); }
        let mut member = 0;
        if unsafe { IsProcessInJob(peer.handle.as_raw_handle(), job.as_raw_handle(), &mut member) } == 0
            || member == 0 { return Err(refused()); }
        let args = arguments(&peer.handle)?;
        if !(same_path(Path::new(&args[0]), base) || same_path(Path::new(&args[0]), &self.exe))
            || !same_path(Path::new(&args[1]), &self.script) { return Err(refused()); }
        Ok(())
    }
}

#[derive(Clone, Default)]
pub struct Authority(Arc<RwLock<Option<Arc<Pin>>>>);
pub struct Registration { authority: Authority, pin: Arc<Pin> }
impl Drop for Registration {
    fn drop(&mut self) {
        let mut active = self.authority.0.write().unwrap_or_else(|e| e.into_inner());
        if active.as_ref().is_some_and(|p| Arc::ptr_eq(p, &self.pin)) { *active = None; }
    }
}
pub struct Verified<'a> {
    generation: RwLockReadGuard<'a, Option<Arc<Pin>>>,
    peer: SocketPeer,
    socket: &'a TcpStream,
}
impl Verified<'_> {
    pub fn recheck(&self) -> io::Result<()> {
        live(&self.generation.as_ref().ok_or_else(refused)?.process)?;
        self.peer.recheck(self.socket)
    }
}

impl Authority {
    fn install(&self, pin: Pin) -> io::Result<Registration> {
        let pin = Arc::new(pin);
        let mut active = self.0.write().map_err(|_| refused())?;
        if active.is_some() { return Err(refused()); }
        *active = Some(pin.clone());
        Ok(Registration { authority: self.clone(), pin })
    }
    pub fn register(&self, child: &ChildJob, exe: &Path, script: &Path) -> io::Result<Registration> {
        let (process, job) = child.pin_handles()?;
        self.install(Pin { process, job: Some(job), exe: exe.into(), script: script.into(), base: base_interpreter(exe) })
    }
    pub fn verify<'a>(&'a self, socket: &'a TcpStream) -> io::Result<Verified<'a>> {
        let generation = self.0.read().map_err(|_| refused())?;
        let pin = generation.as_ref().ok_or_else(refused)?;
        let peer = SocketPeer::identify(socket)?;
        pin.accepts(&peer)?;
        Ok(Verified { generation, peer, socket })
    }
    #[cfg(test)]
    pub fn register_test_server(&self) -> io::Result<Registration> {
        self.install(Pin { process: open_pid(std::process::id())?, job: None,
            exe: std::env::current_exe()?, script: PathBuf::new(), base: None })
    }
}

// Independently launched installed native hub. No credential or HTTP request is
// needed to yield the port. A generic Python interpreter has no such image identity.
pub fn incumbent(socket: &TcpStream, exe: &Path) -> io::Result<()> {
    let peer = SocketPeer::identify(socket)?;
    if !same_path(&peer.image, exe) { return Err(refused()); }
    let args = arguments(&peer.handle)?;
    if !same_path(Path::new(&args[0]), exe) || args[1] != "--installed" { return Err(refused()); }
    peer.recheck(socket)
}
