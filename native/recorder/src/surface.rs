//! Target-window client rendering into an owned DIB. Never samples a monitor or
//! falls back to a screen DC. Apps that do not implement client printing can skip.
use crate::{
    policy::{Page, Power, Subject},
    raster::Raster, Result, Skip, Source,
};
use std::{ffi::c_void, path::Path, ptr::null_mut};
use windows_sys::Win32::{
    Foundation::*, Graphics::Gdi::*,
    System::{
        Power::{GetSystemPowerStatus, SYSTEM_POWER_STATUS},
        StationsAndDesktops::*, SystemInformation::GetTickCount, Threading::*,
    },
    UI::{Input::KeyboardAndMouse::*, WindowsAndMessaging::*},
};

fn desktop_name(d: HDESK) -> Result<String> {
    let mut name = [0u16; 256];
    let mut used = 0;
    if d.is_null() ||
                unsafe {
                        GetUserObjectInformationW(d, UOI_NAME,
                            name.as_mut_ptr().cast(), (name.len() * 2) as u32,
                            &mut used)
                    } == 0 || !(2..=512).contains(&used) {
        return Err(Skip::Locked);
    }
    String::from_utf16(&name[..(used / 2 - 1) as
                            usize]).map_err(|_| Skip::Locked)
}
struct Input(HDESK);
impl Drop for Input {
    fn drop(&mut self) { unsafe { CloseDesktop(self.0); } }
}
fn input_default() -> Result<Input> {
    let h = unsafe { OpenInputDesktop(0, 0, DESKTOP_READOBJECTS) };
    if h.is_null() { return Err(Skip::Locked); }
    let d = Input(h);
    if !desktop_name(h)?.eq_ignore_ascii_case("default") {
        return Err(Skip::Locked);
    }
    Ok(d)
}

pub fn idle_seconds() -> Result<u64> {
    let mut info = LASTINPUTINFO {
            cbSize: std::mem::size_of::<LASTINPUTINFO>() as u32,
            dwTime: 0,
        };
    if unsafe { GetLastInputInfo(&mut info) } == 0 {
        return Err(Skip::Unknown);
    }
    Ok(u64::from(unsafe { GetTickCount() }.wrapping_sub(info.dwTime)) / 1000)
}
pub fn power(enabled: bool, low: u8, capy_saver: bool) -> Result<Power> {
    if !enabled { return Ok(Power::Full); }
    let mut s = SYSTEM_POWER_STATUS::default();
    if unsafe { GetSystemPowerStatus(&mut s) } == 0 {
        return Err(Skip::Unknown);
    }
    match (s.ACLineStatus, s.BatteryFlag) {
        (1, _) | (_, 128) => Ok(Power::Full),
        (0, _) if
            capy_saver || s.SystemStatusFlag & 1 != 0 ||
                s.BatteryLifePercent <= low => Ok(Power::Saver),
        (0, _) if s.BatteryLifePercent <= 100 => Ok(Power::Battery),
        _ => Err(Skip::Unknown),
    }
}

struct Process(HANDLE);
impl Drop for Process {
    fn drop(&mut self) { unsafe { CloseHandle(self.0); } }
}
fn owner(hwnd: HWND) -> Result<(Process, u32, u32, u64, String)> {
    let mut pid = 0;
    let tid = unsafe { GetWindowThreadProcessId(hwnd, &mut pid) };
    if tid == 0 || pid == 0 { return Err(Skip::Changed); }
    let handle =
        unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    if handle.is_null() { return Err(Skip::Unknown); }
    let proc = Process(handle);
    let mut birth = FILETIME::default();
    let mut exit = FILETIME::default();
    let mut kernel = FILETIME::default();
    let mut user = FILETIME::default();
    let mut path = [0u16; 32768];
    let mut len = path.len() as u32;
    unsafe {
        if GetProcessTimes(handle, &mut birth, &mut exit, &mut kernel,
                        &mut user) == 0 ||
                QueryFullProcessImageNameW(handle, 0, path.as_mut_ptr(),
                        &mut len) == 0 {
            return Err(Skip::Unknown);
        }
    }
    let path =
        String::from_utf16(&path[..len as usize]).map_err(|_| Skip::Unknown)?;
    let name =
        Path::new(&path).file_name().and_then(|p|
                            p.to_str()).ok_or(Skip::Unknown)?.to_owned();
    Ok((proc, pid, tid,
            u64::from(birth.dwLowDateTime) |
                (u64::from(birth.dwHighDateTime) << 32), name))
}
fn title(hwnd: HWND) -> Result<String> {
    let mut s = [0u16; 2048];
    let n = unsafe { GetWindowTextW(hwnd, s.as_mut_ptr(), s.len() as i32) };
    if n <= 0 || n as usize >= s.len() - 1 { return Err(Skip::Unknown); }
    String::from_utf16(&s[..n as usize]).map_err(|_| Skip::Unknown)
}
fn eligible(hwnd: HWND, tid: u32) -> Result<()> {
    let _desktop = input_default()?;
    if hwnd.is_null() || unsafe { GetForegroundWindow() } != hwnd ||
                        unsafe { GetAncestor(hwnd, GA_ROOT) } != hwnd ||
                    unsafe { IsWindowVisible(hwnd) } == 0 ||
                unsafe { IsIconic(hwnd) } != 0 ||
            !desktop_name(unsafe {
                                GetThreadDesktop(tid)
                            })?.eq_ignore_ascii_case("default") {
        return Err(Skip::Changed);
    }
    display_permitted(hwnd)
}
fn display_permitted(hwnd: HWND) -> Result<()> {
    let mut affinity = 0;
    if unsafe { GetWindowDisplayAffinity(hwnd, &mut affinity) } == 0 ||
            affinity != 0 {
        return Err(Skip::Excluded);
    }
    Ok(())
}

/// Call from Authority::subject only after state admission. Classify the exact
/// window from trusted ownership and browser evidence; ambiguous surfaces use Unknown.
pub fn foreground(policy: &crate::policy::Policy,
    assistant: impl FnOnce(usize, u32) -> Result<bool>,
    page: impl FnOnce(usize, u32, &str, &str) -> Result<Page>)
    -> Result<Subject> {
    let _desktop = input_default()?;
    let hwnd = unsafe { GetForegroundWindow() };
    if hwnd.is_null() { return Err(Skip::Unknown); }
    let (_guard, pid, tid, process_birth, app) = owner(hwnd)?;
    eligible(hwnd, tid)?;
    let assistant = assistant(hwnd as usize, pid)?;
    policy.admit_process(&app, assistant)?;
    let name = title(hwnd)?;
    policy.admit_title(&name)?;
    let page = page(hwnd as usize, pid, &app, &name)?;
    eligible(hwnd, tid)?;
    if title(hwnd)? != name { return Err(Skip::Changed); }
    Ok(Subject {
            hwnd: hwnd as usize,
            pid,
            tid,
            process_birth,
            app,
            title: name,
            page,
            assistant,
        })
}

pub struct WindowSource;
impl Source for WindowSource {
    fn capture(&self, permit: &crate::CapturePermit<'_>) -> Result<Raster> {
        let s = permit.subject()?;
        let hwnd = s.hwnd as HWND;
        let (_guard, pid, tid, birth, app) = owner(hwnd)?;
        if (pid, tid, birth) != (s.pid, s.tid, s.process_birth) ||
                app != s.app {
            return Err(Skip::Changed);
        }
        let check =
            ||
                {
                    eligible(hwnd, tid)?;
                    let mut live_pid = 0;
                    if unsafe { GetWindowThreadProcessId(hwnd, &mut live_pid) }
                                    != tid || live_pid != pid || title(hwnd)? != s.title {
                        return Err(Skip::Changed);
                    }
                    Ok(())
                };
        check()?;
        permit.subject()?;
        let pixels = render(hwnd, || { permit.subject()?; check() })?;
        permit.subject()?;
        check()?;
        Ok(pixels)
    }
}

struct Canvas {
    dc: HDC,
    bmp: HBITMAP,
    previous: HGDIOBJ,
}
impl Drop for Canvas {
    fn drop(&mut self) {
        unsafe {
            if !self.previous.is_null() {
                SelectObject(self.dc, self.previous);
            }
            if !self.bmp.is_null() { DeleteObject(self.bmp); }
            if !self.dc.is_null() { DeleteDC(self.dc); }
        }
    }
}
fn render(hwnd: HWND, authorize: impl Fn() -> Result<()>) -> Result<Raster> {
    let mut r = RECT::default();
    if unsafe { GetClientRect(hwnd, &mut r) } == 0 {
        return Err(Skip::Capture);
    }
    let (w, h) = (r.right as u32, r.bottom as u32);
    let len = Raster::length(w, h)?;
    let mut info = BITMAPINFO::default();
    info.bmiHeader =
        BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: w as i32,
            biHeight: -(h as i32),
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB,
            ..Default::default()
        };
    unsafe {
        let mut canvas = Canvas {
                dc: CreateCompatibleDC(null_mut()),
                bmp: null_mut(),
                previous: null_mut(),
            };
        if canvas.dc.is_null() { return Err(Skip::Capture); }
        let mut addr: *mut c_void = null_mut();
        canvas.bmp =
            CreateDIBSection(canvas.dc, &info, DIB_RGB_COLORS, &mut addr,
                null_mut(), 0);
        if canvas.bmp.is_null() || addr.is_null() {
            return Err(Skip::Capture);
        }
        canvas.previous = SelectObject(canvas.dc, canvas.bmp);
        if canvas.previous.is_null() { return Err(Skip::Capture); }
        // Alpha 0x63 distinguishes untouched pixels from normal GDI output (alpha 0).
        let pattern = [0x3a, 0x85, 0xe9, 0x63];
        let dib = std::slice::from_raw_parts_mut(addr.cast::<u8>(), len);
        for p in dib.chunks_exact_mut(4) { p.copy_from_slice(&pattern); }
        // WM_PRINTCLIENT's HDC must remain alive until the owner finishes drawing.
        // Use on the worker only. Do not use a timeout and free an in-flight HDC.
        authorize()?;
        if IsHungAppWindow(hwnd) != 0 { return Err(Skip::Capture); }
        SendMessageW(hwnd, WM_PRINTCLIENT, canvas.dc as usize,
            (PRF_CLIENT | PRF_ERASEBKGND) as isize);
        GdiFlush();
        if dib.chunks_exact(4).any(|p| p == pattern) {
            return Err(Skip::Capture);
        }
        let mut pixels = dib.to_vec();
        for p in pixels.chunks_exact_mut(4) { p[3] = 255; }
        Raster::new(w, h, pixels)
    }
}

#[cfg(test)]
mod private_test;
