use super::*;
use crate::watch::Watch;
use std::io::Read;
use std::time::{Duration, Instant};
use windows::core::{factory, HSTRING};
use windows::Security::Credentials::UI::{UserConsentVerificationResult as Consent, UserConsentVerifier, UserConsentVerifierAvailability as Available};
use windows::Win32::{Foundation::HWND, System::WinRT::*};
use windows_future::{AsyncStatus, IAsyncOperation};
use windows_sys::Win32::Foundation::{HANDLE, WAIT_TIMEOUT};

struct Apartment;
impl Apartment {
    fn enter() -> Result<Self> {
        unsafe { RoInitialize(RO_INIT_SINGLETHREADED) }.map_err(io::Error::other)?;
        Ok(Self)
    }
}
impl Drop for Apartment { fn drop(&mut self) { unsafe { RoUninitialize(); } } }

/// Queries OS capability without asking for verification. Run on a worker.
pub fn availability() -> Result<Availability> {
    // Own the apartment and perform the capability check in MTA. No window or gesture.
    std::thread::spawn(|| {
        unsafe { RoInitialize(RO_INIT_MULTITHREADED) }.map_err(io::Error::other)?;
        let _apt = Apartment;
        let op = UserConsentVerifier::CheckAvailabilityAsync().map_err(io::Error::other)?;
        let start = Instant::now();
        while op.Status().map_err(io::Error::other)? == AsyncStatus::Started {
            if start.elapsed() >= Duration::from_secs(30) { let _ = op.Cancel(); return Err(denied()); }
            std::thread::sleep(Duration::from_millis(25));
        }
        match op.GetResults().map_err(io::Error::other)? {
            Available::Available => Ok(Availability::Available),
            Available::DeviceNotPresent => Ok(Availability::DeviceNotPresent),
            Available::NotConfiguredForUser => Ok(Availability::NotConfiguredForUser),
            Available::DisabledByPolicy => Ok(Availability::DisabledByPolicy),
            Available::DeviceBusy => Ok(Availability::DeviceBusy),
            _ => Err(denied()),
        }
    }).join().map_err(|_| denied())?
}

fn verify(watch: &mut Watch, cancel: Option<&Handle>, message: &str) -> Result<()> {
    let _apt = Apartment::enter()?;
    watch.check(true)?;
    if cancel.is_some_and(|h| !h.pending()) { return Err(denied()); }
    let verifier: IUserConsentVerifierInterop = factory::<UserConsentVerifier, IUserConsentVerifierInterop>().map_err(io::Error::other)?;
    let op: IAsyncOperation<Consent> = unsafe { verifier.RequestVerificationForWindowAsync(HWND(watch.hwnd), &HSTRING::from(message)) }.map_err(io::Error::other)?;
    let start = Instant::now();
    let handles: Vec<_> = cancel.into_iter().map(|c| c.0).collect();
    let result = (|| {
        loop {
            watch.check(false)?;
            if start.elapsed() >= Duration::from_secs(150) || cancel.is_some_and(|h| !h.pending()) { return Err(denied()); }
            if op.Status().map_err(io::Error::other)? != AsyncStatus::Started { break; }
            Watch::wait(watch, &handles, 40)?;
        }
        let result = op.GetResults().map_err(io::Error::other)?;
        watch.check(true)?;
        if cancel.is_some_and(|h| !h.pending()) { return Err(denied()); }
        match result {
            Consent::Verified => Ok(()),
            Consent::DeviceNotPresent => Err(why("DeviceNotPresent")),
            Consent::NotConfiguredForUser => Err(why("NotConfiguredForUser")),
            Consent::DisabledByPolicy => Err(why("DisabledByPolicy")),
            Consent::DeviceBusy => Err(why("DeviceBusy")),
            Consent::RetriesExhausted => Err(why("RetriesExhausted")),
            Consent::Canceled => Err(why("Canceled")),
            _ => Err(denied()),
        }
    })();
    if result.is_err() { let _ = op.Cancel(); }
    result
}

pub(crate) fn confirm_fresh() -> Result<()> {
    std::thread::spawn(|| {
        let mut w = Watch::start()?;
        verify(&mut w, None, "Confirm with Windows Hello to turn off Capy Space protection")
    }).join().map_err(|_| denied())?
}

// The only production implementation starts the OS watcher, then requests Hello.
// Tests supply synthetic intervals; no test hook or issuer is exported.
pub(crate) trait Interval {
    fn verify(&mut self, cancel: &Handle) -> Result<()>;
    fn check(&mut self, force: bool) -> Result<()>;
    fn wait(&mut self, handles: &[HANDLE]) -> Result<u32>;
}
impl Interval for Watch {
    fn verify(&mut self, cancel: &Handle) -> Result<()> {
        verify(self, Some(cancel), "Unlock Capy Space to see your screen history, meeting notes and files")
    }
    fn check(&mut self, force: bool) -> Result<()> { Watch::check(self, force) }
    fn wait(&mut self, handles: &[HANDLE]) -> Result<u32> { Watch::wait(self, handles, 5000) }
}

pub(crate) fn serve<W: Interval>(name: &str, nonce: GrantId, start: impl FnOnce() -> Result<W>) -> Result<()> {
    let map = Mapping::open(name)?;
    let a = attempt(name, nonce);
    let cancel = {
        let _gate = Gate::enter(name)?;
        if nonce == ZERO || map.read(false) != nonce { return Err(denied()); }
        Handle::open(&format!("{a}.cancel"))?.ok_or_else(denied)?
    };
    let published = Handle::open(&format!("{a}.published"))?.ok_or_else(denied)?;
    if !cancel.pending() { return Err(denied()); }
    let mut watch = start()?;
    watch.check(true)?;
    watch.verify(&cancel)?;
    let probe = Handle::event(&format!("{a}.probe"), false)?;
    let valid = || if cancel.pending() && map.read(false) == nonce { Ok(()) } else { Err(denied()) };
    watch.check(true)?;
    valid()?;
    // On verification failure the client reads the process exit code. Signaling
    // cancel before that would mask the OS result for existing Python callers.
    let _retire = CancelOnDrop(Some(&cancel));
    published.signal()?;
    loop {
        let ready = watch.wait(&[cancel.0, probe.0])?;
        if ready == 0 { return Err(denied()); }
        watch.check(ready == 1)?;
        valid()?;
        match ready {
            1 => {
                let key = map.read(true);
                if let Some(reply) = Handle::open(&format!("{a}{}", hex(&key)))? {
                    // Drain pending WTS changes after opening the one-use answer event.
                    watch.check(false)?;
                    valid()?;
                    reply.signal()?;
                }
            }
            2 | WAIT_TIMEOUT => (),
            _ => return Err(denied()),
        }
    }
}

pub(crate) const FAILURES: [&str; 7] = ["Error","Canceled","DeviceBusy","RetriesExhausted","DeviceNotPresent","NotConfiguredForUser","DisabledByPolicy"];

/// Private executable protocol: recompute the namespace from the trusted binary
/// location and the installation token. Only the reserved 16-byte nonce is in stdin.
#[doc(hidden)]
pub fn broker_main() -> i32 {
    fn run() -> Result<()> {
        if std::env::args_os().skip(1).collect::<Vec<_>>() != ["--broker"] { return Err(denied()); }
        let mut bytes = Vec::new();
        std::io::stdin().take(17).read_to_end(&mut bytes)?;
        let nonce: GrantId = bytes.try_into().map_err(|_| denied())?;
        if nonce == ZERO { return Err(denied()); }
        let exe = std::env::current_exe()?;
        let bin = exe.parent().ok_or_else(denied)?;
        if bin.file_name() != Some(std::ffi::OsStr::new("bin")) { return Err(denied()); }
        let root = bin.parent().ok_or_else(denied)?;
        let key = std::fs::read(root.join("data/token.txt"))?;
        let session = Session::for_installation(root, &key)?;
        serve(&session.name, nonce, Watch::start)
    }
    let err = run().err().map(|e| e.to_string()).unwrap_or_default();
    FAILURES.iter().position(|&v| v == err).unwrap_or(0) as i32 + 1
}
