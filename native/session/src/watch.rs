//! One WTS registration interval per verification attempt. Any boundary is terminal.
use crate::ipc::{check, hex, random};
use crate::denied;
use std::cell::Cell;
use std::io::{self, Result};
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};
use windows_sys::Win32::{Foundation::*, System::{LibraryLoader::GetModuleHandleW, RemoteDesktop::*}, UI::WindowsAndMessaging::*};

type Fingerprint = (i64, i64, i64);
thread_local! {
    // A dedicated broker thread owns both HWNDs. Sent messages can arrive
    // synchronously inside PeekMessage, CreateWindow or a WinRT call.
    static SESSION: Cell<u32> = const { Cell::new(0) };
    static RETIRED: Cell<bool> = const { Cell::new(false) };
}

pub(crate) fn boundary(session: u32, msg: u32, wp: usize, lp: isize) -> bool {
    match msg {
        WM_WTSSESSION_CHANGE => lp == session as isize && matches!(wp, 1..=8 | 11),
        WM_QUERYENDSESSION | WM_ENDSESSION | WM_CLOSE | WM_DESTROY | WM_NCDESTROY | WM_QUIT => true,
        _ => false,
    }
}

fn observe(msg: u32, wp: WPARAM, lp: LPARAM) -> bool {
    let crossed = boundary(SESSION.get(), msg, wp, lp);
    if crossed { RETIRED.set(true); }
    crossed
}

unsafe extern "system" fn window_proc(h: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    if observe(msg, wp, lp) {
        if msg == WM_QUERYENDSESSION { return 1; }
        if msg == WM_CLOSE { return 0; }
    }
    unsafe { DefWindowProcW(h, msg, wp, lp) }
}

fn fingerprint(id: u32, level: u32, data: &WTSINFOEX_LEVEL1_W) -> Result<Fingerprint> {
    if id == 0 || level != 1 || data.SessionId != id || data.SessionState != WTSActive ||
        data.SessionFlags != 1 || data.LogonTime <= 0 { return Err(denied()); }
    Ok((data.LogonTime, data.ConnectTime, data.DisconnectTime))
}
fn sample(id: u32) -> Result<Fingerprint> {
    let mut raw = null_mut();
    let mut len = 0;
    check(unsafe { WTSQuerySessionInformationW(null_mut(), id, WTSSessionInfoEx, &mut raw, &mut len) })?;
    let result = if !raw.is_null() && len as usize >= size_of::<WTSINFOEXW>() {
        let info = unsafe { &*raw.cast::<WTSINFOEXW>() };
        if info.Level == 1 {
            fingerprint(id, info.Level, unsafe { &info.Data.WTSInfoExLevel1 })
        } else { Err(denied()) }
    } else { Err(denied()) };
    if !raw.is_null() { unsafe { WTSFreeMemory(raw.cast()); } }
    result
}

fn audit(mut subscribe: impl FnMut(usize, bool) -> Result<()>) -> Result<()> {
    subscribe(1, true)?;
    subscribe(0, false)?;
    subscribe(0, true)?;
    subscribe(1, false)
}

pub(crate) struct Watch {
    class: Vec<u16>, instance: HINSTANCE, pub hwnd: HWND, standby: HWND,
    subscribed: [bool; 2], session: u32, original: Option<Fingerprint>,
    last_sample: Instant, last_audit: Instant,
}
impl Watch {
    pub fn start() -> Result<Self> {
        let mut session = 0;
        check(unsafe { ProcessIdToSessionId(std::process::id(), &mut session) })?;
        if session == 0 || SESSION.get() != 0 { return Err(denied()); }
        let class: Vec<u16> = format!("CapySession_{}", hex(&random()?)).encode_utf16().chain([0]).collect();
        let instance = unsafe { GetModuleHandleW(null()) };
        if instance.is_null() { return Err(io::Error::last_os_error()); }
        let wc = WNDCLASSW { lpfnWndProc: Some(window_proc), hInstance: instance, lpszClassName: class.as_ptr(), ..Default::default() };
        if unsafe { RegisterClassW(&wc) } == 0 { return Err(io::Error::last_os_error()); }
        SESSION.set(session);
        RETIRED.set(false);
        let now = Instant::now();
        let mut s = Self { class, instance, hwnd: null_mut(), standby: null_mut(), subscribed: [false; 2],
            session, original: None, last_sample: now, last_audit: now };
        s.hwnd = s.window(null_mut())?;
        s.standby = s.window(HWND_MESSAGE)?;
        s.subscription(0, true)?;
        s.check(true)?;
        Ok(s)
    }
    fn window(&self, parent: HWND) -> Result<HWND> {
        let hwnd = unsafe { CreateWindowExW(0, self.class.as_ptr(), null(), 0, 0, 0, 0, 0,
            parent, null_mut(), self.instance, null()) };
        if hwnd.is_null() { Err(io::Error::last_os_error()) } else { Ok(hwnd) }
    }
    fn subscription(&mut self, index: usize, subscribe: bool) -> Result<()> {
        let h = [self.hwnd, self.standby][index];
        check(unsafe { if subscribe { WTSRegisterSessionNotification(h, 0) } else { WTSUnRegisterSessionNotification(h) } })?;
        self.subscribed[index] = subscribe;
        Ok(())
    }
    fn drain(&self) -> Result<()> {
        let mut msg = MSG::default();
        for _ in 0..64 {
            let got = unsafe { PeekMessageW(&mut msg, null_mut(), 0, 0, PM_REMOVE) };
            if RETIRED.get() || (got != 0 && msg.message == WM_QUIT) { return Err(denied()); }
            if got == 0 { return Ok(()); }
            unsafe { DispatchMessageW(&msg); }
        }
        // Cannot attest that no queued session boundary remains.
        Err(denied())
    }
    pub fn check(&mut self, force_sample: bool) -> Result<()> {
        self.drain()?;
        if self.last_sample.elapsed() >= Duration::from_secs(90) { return Err(denied()); }
        if self.last_audit.elapsed() >= Duration::from_secs(30) {
            audit(|i, on| self.subscription(i, on))?;
            if self.last_sample.elapsed() >= Duration::from_secs(90) { return Err(denied()); }
            self.last_audit = Instant::now();
        }
        if force_sample || self.last_sample.elapsed() >= Duration::from_secs(5) {
            let began = Instant::now();
            let state = sample(self.session)?;
            self.drain()?;
            if self.original.is_some_and(|s| s != state) || self.last_audit.elapsed() >= Duration::from_secs(30) {
                return Err(denied());
            }
            self.original = Some(state);
            self.last_sample = began;
        }
        Ok(())
    }
    pub fn wait(&self, handles: &[HANDLE], millis: u32) -> Result<u32> {
        let n = handles.len() as u32;
        let result = unsafe { MsgWaitForMultipleObjectsEx(n, handles.as_ptr(), millis, QS_ALLINPUT, MWMO_INPUTAVAILABLE) };
        if result <= n || result == WAIT_TIMEOUT { Ok(result) } else { Err(io::Error::last_os_error()) }
    }
}
impl Drop for Watch {
    fn drop(&mut self) {
        for (i, hwnd) in [self.hwnd, self.standby].into_iter().enumerate() {
            if self.subscribed[i] { unsafe { WTSUnRegisterSessionNotification(hwnd); } }
            if !hwnd.is_null() { unsafe { DestroyWindow(hwnd); } }
        }
        unsafe { UnregisterClassW(self.class.as_ptr(), self.instance); }
        SESSION.set(0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wts_sample_requires_numeric_evidence_for_this_unlocked_session() {
        let mut d = WTSINFOEX_LEVEL1_W { SessionId: 42, SessionState: WTSActive, SessionFlags: 1,
            LogonTime: 100, ConnectTime: 200, DisconnectTime: 300, ..Default::default() };
        assert_eq!(fingerprint(42, 1, &d).unwrap(), (100, 200, 300));
        for (id, level) in [(0,1), (43,1), (42,2)] { assert!(fingerprint(id, level, &d).is_err()); }
        for flags in [0, -1, 2] { d.SessionFlags = flags; assert!(fingerprint(42,1,&d).is_err()); }
        d.SessionFlags = 1;
        d.SessionState = WTSDisconnected;
        assert!(fingerprint(42,1,&d).is_err());
        d.SessionState = WTSActive;
        d.LogonTime = 0;
        assert!(fingerprint(42,1,&d).is_err());
    }
    #[test]
    fn registration_audit_overlaps_subscriptions_and_aborts_on_any_failure() {
        let expected = [(1,true),(0,false),(0,true),(1,false)];
        for fail in 0..=4 {
            let mut calls = Vec::new();
            let mut subscribed = [true,false];
            let result = audit(|i, on| {
                calls.push((i,on));
                if calls.len() == fail + 1 { return Err(denied()); }
                subscribed[i] = on;
                assert!(subscribed.iter().any(|&s| s));
                Ok(())
            });
            assert_eq!(result.is_ok(), fail == 4);
            assert_eq!(calls, expected[..(fail+1).min(4)]);
        }
    }
    #[test]
    fn queued_boundaries_permanently_retire_even_after_immediate_unlock_or_reconnect() {
        for code in [1,2,3,4,5,6,7,8,11] {
            assert!(boundary(42, WM_WTSSESSION_CHANGE, code, 42));
            assert!(!boundary(42, WM_WTSSESSION_CHANGE, code, 43));
        }
        SESSION.set(42);
        for (first, second) in [(7,8), (2,1), (4,3)] {
            RETIRED.set(false);
            assert!(!observe(WM_WTSSESSION_CHANGE, first, 43));
            assert!(!RETIRED.get());
            observe(WM_WTSSESSION_CHANGE, first, 42);
            observe(WM_WTSSESSION_CHANGE, second, 42);
            assert!(RETIRED.get());
        }
        for msg in [WM_QUERYENDSESSION, WM_ENDSESSION, WM_CLOSE, WM_NCDESTROY, WM_QUIT] {
            RETIRED.set(false);
            observe(msg, 0, 0);
            assert!(RETIRED.get());
        }
        SESSION.set(0);
    }
}
