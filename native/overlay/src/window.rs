use std::{cell::RefCell, ffi::{c_void, OsString}, os::windows::ffi::OsStringExt, path::{Path, PathBuf}, rc::Rc};
use windows::{core::{w, GUID, HSTRING, PCWSTR}, Win32::{
    Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM},
    Graphics::{Dwm::{DwmSetWindowAttribute, DWMWA_CLOAK}, Gdi::*}, UI::WindowsAndMessaging::*}};
use crate::{commands::{Command, CopyData}, host::Host};

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const CLASS: PCWSTR = w!("CapySpace.RustOverlay.1");
const TITLE: PCWSTR = w!("Capy Space");
pub const DISPATCH: u32 = WM_APP + 13;
pub const REVEAL: usize = 1;
const DEACTIVATE: usize = 2;
thread_local! { static HOST: RefCell<Option<Rc<Host>>> = const { RefCell::new(None) }; }

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> *mut c_void;
    fn GetCurrentThreadId() -> u32;
    fn CreateMutexW(attr: *const c_void, owner: i32, name: *const u16) -> isize;
    fn GetLastError() -> u32;
    fn CloseHandle(h: isize) -> i32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
    fn QueryFullProcessImageNameW(h: isize, flags: u32, path: *mut u16, size: *mut u32) -> i32;
    fn WaitForSingleObject(h: isize, ms: u32) -> u32;
}
#[link(name = "user32")]
extern "system" {
    fn SetProcessDpiAwarenessContext(ctx: isize) -> i32;
    fn GetThreadDesktop(thread: u32) -> isize;
    fn GetUserObjectInformationW(h: isize, index: i32, data: *mut c_void, size: u32, needed: *mut u32) -> i32;
    fn AttachThreadInput(from: u32, to: u32, attach: i32) -> i32;
}

#[link(name = "shell32", kind = "raw-dylib")]
extern "system" {
    fn SHGetKnownFolderPath(id: *const GUID, flags: u32, token: isize, out: *mut *mut u16) -> i32;
}

pub fn root(fixture: bool) -> Result<PathBuf> {
    use std::path::{Component, Prefix};
    let base = if fixture {
        PathBuf::from(std::env::var_os("LOCALAPPDATA").ok_or("isolated profile unavailable")?)
    } else {
        let mut raw = std::ptr::null_mut();
        let local = GUID::from_u128(0xf1b32785_6fba_4fcf_9d55_7b8e7f157091);
        unsafe {
            let hr = SHGetKnownFolderPath(&local, 0x4000, 0, &mut raw);
            let owned = webview2_com::CoTaskMemPWSTR::from(windows::core::PWSTR(raw));
            if hr < 0 || raw.is_null() { return Err("local profile unavailable".into()); }
            let mut len = 0;
            while *raw.add(len) != 0 { len += 1; }
            let path = PathBuf::from(OsString::from_wide(std::slice::from_raw_parts(raw, len)));
            drop(owned);
            path
        }
    };
    if !base.is_absolute() || !matches!(base.components().next(), Some(Component::Prefix(p))
        if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_))) {
        return Err("invalid local profile".into());
    }
    Ok(base.join("MyRecall"))
}

pub fn desktop_name() -> Result<String> {
    let mut buf = [0u16; 256];
    let mut n = 0;
    unsafe {
        let desk = GetThreadDesktop(GetCurrentThreadId());
        if desk == 0 || GetUserObjectInformationW(desk, 2, buf.as_mut_ptr().cast(), 512, &mut n) == 0 {
            return Err("desktop unavailable".into());
        }
    }
    let end = buf.iter().position(|&x| x == 0).ok_or("invalid desktop")?;
    Ok(String::from_utf16(&buf[..end])?)
}

pub struct Instance(isize);
impl Drop for Instance { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }
impl Instance {
    pub fn acquire(kind: &str, suffix: &str) -> Result<Option<Self>> {
        let name = HSTRING::from(format!(r"Local\MyRecall.{kind}{suffix}"));
        let h = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
        let exists = unsafe { GetLastError() } == 183;
        if h == 0 { return Err("cannot acquire instance".into()); }
        let mutex = Self(h);
        Ok(if exists { None } else { Some(mutex) })
    }
}

struct Process(isize);
impl Drop for Process { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }
fn process_image(pid: u32) -> Option<(Process, PathBuf)> {
    let h = unsafe { OpenProcess(0x101000, 0, pid) };
    if h == 0 { return None; }
    let proc = Process(h);
    let mut image = vec![0u16; 32768];
    let mut n = image.len() as u32;
    if unsafe { QueryFullProcessImageNameW(h, 0, image.as_mut_ptr(), &mut n) } == 0 { return None; }
    Some((proc, OsString::from_wide(&image[..n as usize]).into()))
}

pub fn forward(cmd: &Command) -> Result<()> {
    if cmd == &Command::Warm { return Ok(()); }
    unsafe {
        let desktop = Some(GetDesktopWindow());
        // Another process can own the mutex before its window is ready for IPC.
        // Only repeat discovery/readiness. The command itself is delivered once.
        let until = std::time::Instant::now() + std::time::Duration::from_secs(3);
        let hwnd = loop {
            if let Ok(h) = FindWindowExW(desktop, None, CLASS, TITLE) { break h; }
            if std::time::Instant::now() >= until { return Err("receiver unavailable".into()); }
            std::thread::sleep(std::time::Duration::from_millis(10));
        };
        if FindWindowExW(desktop, Some(hwnd), CLASS, TITLE).is_ok() { return Err("ambiguous candidate".into()); }
        let mut pid = 0;
        let thread = GetWindowThreadProcessId(hwnd, Some(&mut pid));
        let (process, path) = process_image(pid).ok_or("unverified receiver")?;
        if path != std::env::current_exe()? { return Err("wrong receiver image".into()); }
        let mut class = [0u16; 128];
        let mut title = [0u16; 128];
        let nc = GetClassNameW(hwnd, &mut class);
        let nt = GetWindowTextW(hwnd, &mut title);
        let mut check_pid = 0;
        if String::from_utf16_lossy(&class[..nc as usize]) != "CapySpace.RustOverlay.1"
            || String::from_utf16_lossy(&title[..nt as usize]) != "Capy Space"
            || thread == 0 || GetWindowThreadProcessId(hwnd, Some(&mut check_pid)) != thread || check_pid != pid
            || WaitForSingleObject(process.0, 0) != 258 { return Err("receiver changed".into()); }
        loop {
            let mut attached = 0;
            let ok = SendMessageTimeoutW(hwnd, DISPATCH + 1, WPARAM(0), LPARAM(0),
                SMTO_ABORTIFHUNG | SMTO_BLOCK | SMTO_ERRORONEXIT, 200, Some(&mut attached));
            if ok.0 != 0 && attached == 1 { break; }
            if std::time::Instant::now() >= until { return Err("receiver not ready".into()); }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        if GetWindowThreadProcessId(hwnd, Some(&mut check_pid)) != thread || check_pid != pid
            || WaitForSingleObject(process.0, 0) != 258 { return Err("receiver changed".into()); }
        let data: Vec<u16> = cmd.wire().encode_utf16().chain(Some(0)).collect();
        let p = CopyData { tag: 0, len: (data.len()*2) as u32, data: data.as_ptr() };
        if matches!(cmd, Command::Show(_) | Command::Toggle(_)) { let _ = AllowSetForegroundWindow(pid); }
        let mut result = 0;
        let ok = SendMessageTimeoutW(hwnd, WM_COPYDATA, WPARAM(0), LPARAM(&p as *const _ as isize),
            SMTO_ABORTIFHUNG | SMTO_BLOCK | SMTO_ERRORONEXIT, 3000, Some(&mut result));
        if ok.0 == 0 || result != 1 { return Err("command unconfirmed".into()); }
        Ok(())
    }
}

pub fn attach(host: Option<Rc<Host>>) { HOST.with(|s| *s.borrow_mut() = host); }

pub struct Window { pub hwnd: HWND, module: HINSTANCE }
impl Window {
    pub fn create(fixture: bool, root: &Path) -> Result<Self> {
        unsafe {
            SetProcessDpiAwarenessContext(-4);
            let module = HINSTANCE(GetModuleHandleW(std::ptr::null()));
            let class = WNDCLASSW { lpfnWndProc: Some(wndproc), hInstance: module, lpszClassName: CLASS,
                hCursor: LoadCursorW(None, IDC_ARROW)?, hbrBackground: CreateSolidBrush(COLORREF(0x090606)),
                ..Default::default() };
            if RegisterClassW(&class) == 0 { return Err("window registration failed".into()); }
            let r = screen(fixture, false);
            let hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_TOPMOST, CLASS, TITLE, WS_POPUP,
                r.left, r.top, r.right-r.left, r.bottom-r.top, None, None, Some(module), None)?;
            let window = Window { hwnd, module };
            cloak(hwnd, true)?;
            SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)?;
            let mut affinity = 0;
            GetWindowDisplayAffinity(hwnd, &mut affinity)?;
            if affinity != WDA_EXCLUDEFROMCAPTURE.0 { return Err("capture exclusion unavailable".into()); }
            let icon = HSTRING::from(root.join("app/assets/myrecall.ico").as_os_str());
            if let Ok(icon) = LoadImageW(None, &icon, IMAGE_ICON, 32, 32, LR_LOADFROMFILE | LR_SHARED) {
                SendMessageW(hwnd, WM_SETICON, Some(WPARAM(1)), Some(LPARAM(icon.0 as isize)));
            }
            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
            Ok(window)
        }
    }
}
impl Drop for Window {
    fn drop(&mut self) { unsafe { let _ = DestroyWindow(self.hwnd); let _ = UnregisterClassW(CLASS, Some(self.module)); } }
}

pub fn screen(fixture: bool, cursor: bool) -> RECT {
    if fixture { return RECT { left: 0, top: 0, right: 800, bottom: 600 }; }
    unsafe {
        let mut pt = POINT::default();
        if cursor { let _ = GetCursorPos(&mut pt); }
        let monitor = MonitorFromPoint(pt, MONITOR_DEFAULTTOPRIMARY);
        let mut info = MONITORINFO { cbSize: std::mem::size_of::<MONITORINFO>() as u32, ..Default::default() };
        if GetMonitorInfoW(monitor, &mut info).as_bool() { info.rcMonitor }
        else { RECT { left: 0, top: 0, right: GetSystemMetrics(SM_CXSCREEN), bottom: GetSystemMetrics(SM_CYSCREEN) } }
    }
}
pub fn fit(hwnd: HWND, r: RECT) {
    unsafe { let _ = SetWindowPos(hwnd, Some(HWND_TOPMOST), r.left, r.top, r.right-r.left, r.bottom-r.top, SWP_NOACTIVATE); }
}
pub fn cloak(hwnd: HWND, on: bool) -> windows::core::Result<()> {
    let value = i32::from(on);
    unsafe { DwmSetWindowAttribute(hwnd, DWMWA_CLOAK, (&value as *const i32).cast(), 4) }
}
pub fn force_focus(hwnd: HWND) {
    unsafe {
        if hwnd.0.is_null() { return; }
        let fg = GetWindowThreadProcessId(GetForegroundWindow(), None);
        let me = GetCurrentThreadId();
        let attached = fg != 0 && fg != me && AttachThreadInput(fg, me, 1) != 0;
        let _ = BringWindowToTop(hwnd);
        let _ = SetForegroundWindow(hwnd);
        if attached { AttachThreadInput(fg, me, 0); }
    }
}
#[derive(Clone, Copy)]
pub struct FocusTarget { hwnd: HWND, pid: u32, thread: u32 }
impl FocusTarget {
    pub fn remember(hwnd: HWND) -> Option<Self> {
        let mut pid = 0;
        let thread = unsafe { GetWindowThreadProcessId(hwnd, Some(&mut pid)) };
        (thread != 0 && pid != 0).then_some(Self { hwnd, pid, thread })
    }
    pub fn restore(self) -> Option<HWND> {
        let now = Self::remember(self.hwnd)?;
        (now.pid == self.pid && now.thread == self.thread && unsafe { IsWindowVisible(self.hwnd) }.as_bool())
            .then_some(self.hwnd)
    }
}
pub fn keep_foreground() -> bool {
    unsafe {
        let hwnd = GetForegroundWindow();
        let mut pid = 0;
        if hwnd.0.is_null() || GetWindowThreadProcessId(hwnd, Some(&mut pid)) == 0 || pid == std::process::id() { return true; }
        process_image(pid).and_then(|(_, p)| p.file_name().map(|s| s.to_string_lossy().to_ascii_lowercase()))
            .map_or(true, |n| matches!(n.as_str(), "msedgewebview2.exe" | "credentialuibroker.exe" | "consent.exe"))
    }
}
pub fn timer(hwnd: HWND, id: usize, ms: u32) -> bool { unsafe { SetTimer(Some(hwnd), id, ms, None) != 0 } }
pub fn cancel_timer(hwnd: HWND, id: usize) { unsafe { let _ = KillTimer(Some(hwnd), id); } }
pub fn stop() { unsafe { PostQuitMessage(0); } }

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    // Cloning ends the borrow before WebView2 or USER32 can reenter the window.
    let host = HOST.with(|h| h.borrow().clone());
    if let Some(h) = host {
        match msg {
            WM_COPYDATA => return LRESULT((wp.0 == 0 && crate::commands::decode(lp.0 as *const CopyData)
                .is_some_and(|cmd| h.enqueue(cmd))) as isize),
            m if m == DISPATCH + 1 => return LRESULT(1),
            DISPATCH => { h.drain(); return LRESULT(0); }
            WM_SIZE => h.resize(),
            WM_ACTIVATE if wp.0 & 0xffff == 0 && !h.fixture => { timer(hwnd, DEACTIVATE, 60); }
            WM_TIMER if wp.0 == REVEAL => { cancel_timer(hwnd, REVEAL); h.reveal(); return LRESULT(0); }
            WM_TIMER if wp.0 == DEACTIVATE => {
                cancel_timer(hwnd, DEACTIVATE);
                if h.showing() && !h.fixture && !keep_foreground() { h.hide(false); }
                return LRESULT(0);
            }
            WM_CLOSE => { stop(); return LRESULT(0); }
            _ => {}
        }
    }
    DefWindowProcW(hwnd, msg, wp, lp)
}
pub fn pump() -> Result<()> {
    let mut msg = MSG::default();
    unsafe { loop {
        match GetMessageW(&mut msg, None, 0, 0).0 {
            0 => return Ok(()),
            -1 => return Err("message loop failed".into()),
            _ => { let _ = TranslateMessage(&msg); DispatchMessageW(&msg); }
        }
    } }
}
