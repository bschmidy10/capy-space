//! Windows Hello grants for the interactive Capy logon session.
//! All public checks are blocking. Use a worker thread in an async hub.
//! Copy a GrantId before starting protected work; validate it again at use.
//! A grant identifies one OS verification. It is never a bearer credential.
#[cfg(windows)]
mod broker;
#[cfg(windows)]
mod ipc;
#[cfg(windows)]
mod policy;
#[cfg(windows)]
mod watch;
#[cfg(any(not(windows), test))]
mod unavailable;

#[cfg(windows)]
use {
    ipc::*,
    std::io::{self, Result, Write},
    std::os::windows::{io::AsRawHandle, process::CommandExt},
    std::path::{Path, PathBuf},
    std::process::{Command, Stdio},
    windows_sys::Win32::{Foundation::*, System::Threading::*},
};

#[cfg(windows)]
pub use {broker::{availability, broker_main}, policy::HelloLock};
#[cfg(not(windows))]
pub use unavailable::{availability, broker_main, HelloLock, Session};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Availability {
    Available,
    DeviceNotPresent,
    NotConfiguredForUser,
    DisabledByPolicy,
    DeviceBusy,
}

impl Availability {
    pub fn protection_required(enabled: bool, status: Option<Self>) -> bool {
        // Only a Windows host can attest to these Windows Hello capability states.
        enabled && !(cfg!(windows) && matches!(status, Some(
            Self::NotConfiguredForUser | Self::DeviceNotPresent | Self::DisabledByPolicy
        )))
    }
}

pub type GrantId = [u8; 16];

#[cfg(windows)]
fn why(reason: &'static str) -> io::Error { io::Error::new(io::ErrorKind::PermissionDenied, reason) }
#[cfg(windows)]
fn denied() -> io::Error { why("Canceled") }

#[cfg(windows)]
struct CancelOnDrop<'a>(Option<&'a Handle>);
#[cfg(windows)]
impl Drop for CancelOnDrop<'_> {
    fn drop(&mut self) { if let Some(h) = self.0 { let _ = h.signal(); } }
}

#[cfg(windows)]
#[derive(Clone)]
pub struct Session { name: String, broker: PathBuf }

#[cfg(windows)]
impl Session {
    /// Supply the resolved installation directory and existing installation
    /// token (not an API request parameter). No preference or history reads.
    pub fn for_installation(root: &Path, installation_token: &[u8]) -> Result<Self> {
        let value = root.to_str().ok_or_else(denied)?;
        let normalized;
        let path = if let Some(unc) = value.strip_prefix(r"\\?\UNC\") {
            normalized = format!(r"\\{unc}");
            Path::new(&normalized)
        } else { Path::new(value.strip_prefix(r"\\?\").unwrap_or(value)) };
        Ok(Self { name: namespace(path, installation_token, logon_id()?)?, broker: path.join("bin/capy-session-broker.exe") })
    }
    pub fn current_grant(&self) -> Option<GrantId> {
        let map = Mapping::open(&self.name).ok()?;
        challenge(&self.name, &map, None).ok()
    }
    pub fn locked(&self) -> bool { self.current_grant().is_none() }
    pub fn validate_grant(&self, expected: &GrantId) -> bool {
        Mapping::open(&self.name).and_then(|m| challenge(&self.name, &m, Some(*expected))).is_ok()
    }
    pub fn revoke(&self) -> Result<()> {
        let _gate = Gate::enter(&self.name)?;
        let map = Mapping::open(&self.name)?;
        let id = map.read(false);
        if id != ZERO {
            if let Some(h) = Handle::open(&format!("{}.cancel", attempt(&self.name, id)))? { h.signal()?; }
            map.write(false, ZERO);
        }
        Ok(())
    }

    /// Explicit unlock only. Reuses a still-live grant or launches the fixed
    /// bundled broker. Startup, locked status and grant validation never call it.
    pub fn verify_user_initiated(&self) -> Result<GrantId> {
        self.request(false, || true)
    }

    /// A separate, fresh OS gesture to weaken protection. Issues no grant.
    pub fn confirm_user_initiated(&self, expected: &GrantId) -> Result<()> {
        if !self.validate_grant(expected) { return Err(denied()); }
        broker::confirm_fresh()?;
        if !self.validate_grant(expected) { return Err(denied()); }
        Ok(())
    }

    fn request(&self, fresh: bool, still_requested: impl Fn() -> bool) -> Result<GrantId> {
        let map = Mapping::open(&self.name)?;
        let nonce = random()?;
        let a = attempt(&self.name, nonce);
        let cancel = Handle::event(&format!("{a}.cancel"), true)?;
        let mut fence = CancelOnDrop(Some(&cancel));
        let reuse = {
            let _gate = Gate::enter(&self.name)?;
            if !still_requested() { return Err(denied()); }
            let previous = map.read(false);
            let pending = if previous == ZERO { None } else { Handle::open(&format!("{}.cancel", attempt(&self.name, previous)))? };
            if !fresh && pending.as_ref().is_some_and(Handle::pending) {
                Some(previous)
            } else {
                if let Some(old) = pending { old.signal()?; }
                map.write(false, nonce);
                None
            }
        };
        if let Some(previous) = reuse { return challenge(&self.name, &map, Some(previous)); }
        let published = Handle::event(&format!("{a}.published"), true)?;
        let mut child = Command::new(&self.broker).arg("--broker")
            .stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW).spawn()?;
        child.stdin.take().ok_or_else(denied)?.write_all(&nonce)?;
        let process = child.as_raw_handle();
        let handles = [cancel.0, process, published.0];
        let mut outcome = unsafe { WaitForMultipleObjects(3, handles.as_ptr(), 0, 165_000) };
        // A failed verifier signals cancel during teardown. Preserve its OS
        // result if available; cancellation can never yield a successful grant.
        if outcome == 0 && unsafe { WaitForSingleObject(process, 500) } == WAIT_OBJECT_0 { outcome = 1; }
        if outcome == 1 {
            let code = child.wait()?.code().unwrap_or(0);
            return Err(why(code.checked_sub(1).and_then(|i| broker::FAILURES.get(i as usize)).copied().unwrap_or("Error")));
        }
        if outcome != 2 || !still_requested() { return Err(denied()); }
        let verified = challenge(&self.name, &map, Some(nonce))?;
        fence.0 = None;
        // Windows closes our process handle on drop. The dedicated broker owns
        // its mapping and cancel event and survives a hub process restart.
        Ok(verified)
    }
}

#[cfg(all(windows, test))]
mod tests;
