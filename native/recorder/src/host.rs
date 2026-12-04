//! Host integration. The server owns the settings/revocation fence and supplies
//! authoritative window classification. The adapter probes no content while locked.
use crate::{
    policy::{Page, Policy, Power, State, Subject},
    raster::DesktopWebp, storage::Writer, surface::{self, WindowSource},
    Authority, Recorder, Result, WindowsOcr,
};
use std::time::Duration;

pub struct Controls {
    pub grant: Option<[u8; 16]>,
    /// Bump on lock, unlock, pause/resume and privacy configuration changes.
    pub epoch: u64,
    pub paused: bool,
    pub policy: Policy,
    pub power_save: bool,
    pub low_percent: u8,
    pub capy_saver: bool,
}
pub trait HostControls {
    fn controls(&self) -> Result<Controls>;
    /// May return Page::Native only with trustworthy native-window ownership.
    /// Embedded browser content, unknown private mode or unverified navigation
    /// must return Page::Unknown. assistant includes server-owned helper HWNDs.
    fn page(&self, hwnd: usize, pid: u32, exe: &str, title: &str) -> Result<Page>;
    /// Identify owned windows from the server's launch/registration records before reading their titles.
    fn assistant(&self, hwnd: usize, pid: u32) -> Result<bool>;
    fn with_commit_fence<T>(&self, commit: impl FnOnce() -> Result<T>) -> Result<T>;
}
pub struct WindowsAuthority<C>(pub C);
impl<C: HostControls> Authority for WindowsAuthority<C> {
    fn state(&self) -> Result<State> {
        let c = self.0.controls()?;
        let mut s = State {
                grant: c.grant,
                epoch: c.epoch,
                paused: c.paused,
                idle_seconds: 0,
                power: Power::Full,
                policy: c.policy,
            };
        s.admit()?;
        s.power = surface::power(c.power_save, c.low_percent, c.capy_saver)?;
        s.idle_seconds = surface::idle_seconds()?;
        Ok(s)
    }
    fn subject(&self) -> Result<Subject> {
        let state = self.state()?;
        state.admit()?;
        surface::foreground(&state.policy, |h, p| self.0.assistant(h, p),
            |h, p, exe, title| self.0.page(h, p, exe, title))
    }
    fn with_commit_fence<T>(&self, commit: impl FnOnce() -> Result<T>)
        -> Result<T> {
        self.0.with_commit_fence(commit)
    }
}
impl Recorder {
    /// Run on a dedicated MTA-compatible worker. wait returns true to terminate;
    /// the host must also invalidate its lease at stop to cancel an in-flight tick.
    /// report receives fixed reasons/IDs, never titles, URLs or OCR content.
    pub fn run(&mut self, host: &impl Authority, writer: &Writer,
        mut wait: impl FnMut(Duration) -> bool,
        mut report: impl FnMut(Result<i64>)) {
        loop {
            let delay =
                match host.state().and_then(|s| Self::interval(&s.policy, &s))
                    {
                    Ok(delay) => delay,
                    Err(reason) => {
                        self.clear();
                        report(Err(reason));
                        Duration::from_secs(3)
                    }
                };
            if wait(delay) { self.clear(); break; }
            report(self.tick(host, &WindowSource, &WindowsOcr, &DesktopWebp,
                    writer));
        }
    }
}
