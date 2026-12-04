use crate::{
    model::{self, Action},
    runtime::{Shared, UiAction},
};
use std::{
    cell::RefCell, io, mem::{size_of, zeroed},
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::*, System::LibraryLoader::GetModuleHandleW,
    UI::{Shell::*, WindowsAndMessaging::*},
};

const CALLBACK: u32 = WM_APP + 51;
const SELECT: u32 = WM_USER;
const KEYSELECT: u32 = WM_USER + 1;
fn wide(s: &str) -> Vec<u16> { s.encode_utf16().chain(Some(0)).collect() }
fn label<const N : usize>(dest: &mut [u16; N], text: &str) {
    let mut pos = 0;
    for ch in text.chars() {
        if pos + ch.len_utf16() >= N { break; }
        pos += ch.encode_utf16(&mut dest[pos..]).len();
    }
    dest[pos] = 0;
}

pub(crate) struct Icon(HICON);
impl Drop for Icon {
    fn drop(&mut self) { unsafe { DestroyIcon(self.0); } }
}
impl Icon {
    pub(crate) fn load(state: &str) -> io::Result<Self> {
        let data: &[u8] =
            match state {
                "starting" =>
                    include_bytes!("../../../app/assets/tray-starting.png"),
                "paused" =>
                    include_bytes!("../../../app/assets/tray-paused.png"),
                "meeting" =>
                    include_bytes!("../../../app/assets/tray-meeting.png"),
                "error" =>
                    include_bytes!("../../../app/assets/tray-error.png"),
                _ => include_bytes!("../../../app/assets/tray-normal.png"),
            };
        let h =
            unsafe {
                CreateIconFromResourceEx(data.as_ptr(), data.len() as u32, 1,
                    0x30000, 32, 32, LR_DEFAULTCOLOR)
            };
        if h.is_null() {
            Err(io::Error::last_os_error())
        } else { Ok(Self(h)) }
    }
}
pub(crate) struct Menu(pub HMENU);
impl Drop for Menu {
    fn drop(&mut self) { unsafe { DestroyMenu(self.0); } }
}
impl Menu {
    pub(crate) fn make(items: &[model::Item]) -> io::Result<Self> {
        unsafe {
            let handle = CreatePopupMenu();
            if handle.is_null() { return Err(io::Error::last_os_error()); }
            let menu = Self(handle);
            for (i, item) in items.iter().enumerate() {
                let flags =
                    if item.action.is_none() { MF_SEPARATOR } else { MF_STRING }
                            | if item.checked { MF_CHECKED } else { MF_UNCHECKED } |
                        if item.enabled { MF_ENABLED } else { MF_GRAYED };
                if AppendMenuW(handle, flags, i + 1,
                            wide(item.label).as_ptr()) == 0 {
                    return Err(io::Error::last_os_error());
                }
            }
            SetMenuDefaultItem(handle, 1, 0);
            Ok(menu)
        }
    }
}

type Notify = unsafe extern "system" fn(u32, *const NOTIFYICONDATAW) -> i32;
struct Tray {
    notify: Notify,
    state: Shared,
    tx: UiAction,
    kind: &'static str,
    title: String,
    icon: Option<Icon>,
    registered: bool,
    explorer: u32,
}
thread_local! { static TRAY:RefCell<Option<Tray>>=const{RefCell::new(None)}; }
fn data(hwnd: HWND) -> NOTIFYICONDATAW {
    let mut d: NOTIFYICONDATAW = unsafe { zeroed() };
    d.cbSize = size_of::<NOTIFYICONDATAW>() as u32;
    d.hWnd = hwnd;
    d.uID = 1;
    d
}
impl Tray {
    fn refresh(&mut self, hwnd: HWND) {
        unsafe {
            let mut state = self.state.lock().unwrap();
            if state.exit { PostQuitMessage(0); return; }
            let (kind, title) =
                model::presentation(&state.status, state.stopped);
            if !self.registered || kind != self.kind || title != self.title {
                let new_icon =
                    if self.icon.is_none() || kind != self.kind {
                        Icon::load(kind).ok()
                    } else { None };
                let mut d = data(hwnd);
                d.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP;
                d.uCallbackMessage = CALLBACK;
                d.hIcon =
                    new_icon.as_ref().or(self.icon.as_ref()).map(|i|
                                i.0).unwrap_or_else(||
                            LoadIconW(null_mut(), IDI_APPLICATION));
                label(&mut d.szTip, &title);
                if (self.notify)(if self.registered {
                                NIM_MODIFY
                            } else { NIM_ADD }, &d) != 0 {
                    if !self.registered {
                        d.Anonymous.uVersion = NOTIFYICON_VERSION_4;
                        (self.notify)(NIM_SETVERSION, &d);
                    }
                    self.registered = true;
                    self.title = title;
                    self.kind = kind;
                    if new_icon.is_some() { self.icon = new_icon; }
                }
            }
            if self.registered {
                if let Some((title, body)) = state.notices.pop_front() {
                    let mut d = data(hwnd);
                    d.uFlags = NIF_INFO;
                    d.dwInfoFlags = NIIF_INFO | NIIF_RESPECT_QUIET_TIME;
                    label(&mut d.szInfoTitle, &title);
                    label(&mut d.szInfo, &body);
                    (self.notify)(NIM_MODIFY, &d);
                }
            }
        }
    }
}

unsafe extern "system" fn proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM)
    -> LRESULT {
    if msg == CALLBACK {
        let event = (lp as u32) & 0xffff;
        if event == WM_CONTEXTMENU {
            // Copy the menu snapshot and drop the borrow before TrackPopupMenu
            // pumps more window messages. Selection keeps the action displayed.
            let snapshot =
                TRAY.with(|t|
                        t.try_borrow().ok()?.as_ref().map(|t|
                                (model::menu(&t.state.lock().unwrap().status),
                                    t.tx.clone())));
            if let Some((items, tx)) = snapshot {
                if let Ok(menu) = Menu::make(&items) {
                    let mut p =
                        POINT {
                            x: wp as u16 as i16 as i32,
                            y: (wp >> 16) as u16 as i16 as i32,
                        };
                    if p.x == -1 && p.y == -1 { GetCursorPos(&mut p); }
                    SetForegroundWindow(hwnd);
                    let id =
                        TrackPopupMenu(menu.0,
                            TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY, p.x, p.y, 0,
                            hwnd, null());
                    if let Some(item) =
                            id.checked_sub(1).and_then(|i| items.get(i as usize)) {
                        if item.enabled {
                            if let Some(a) = item.action { tx.send(a); }
                        }
                    }
                    PostMessageW(hwnd, WM_NULL, 0, 0);
                    Shell_NotifyIconW(NIM_SETFOCUS, &data(hwnd));
                }
            }
        } else if event == SELECT || event == KEYSELECT {
            TRAY.with(|t|
                    {
                        if let Ok(slot) = t.try_borrow() {
                            if let Some(t) = slot.as_ref() { t.tx.send(Action::Open); }
                        }
                    });
        }
        return 0;
    }
    if msg == WM_CLOSE || msg == WM_ENDSESSION && wp != 0 {
        TRAY.with(|t|
                {
                    if let Ok(slot) = t.try_borrow() {
                        if let Some(t) = slot.as_ref() { t.tx.send(Action::Quit); }
                    }
                });
        return 0;
    }
    let serviced =
        TRAY.with(|t|
                {
                    let Ok(mut tray) =
                        t.try_borrow_mut() else { return false; };
                    let Some(t) = tray.as_mut() else { return false; };
                    if msg == t.explorer { t.registered = false; }
                    if msg == t.explorer || msg == WM_TIMER && wp == 1 {
                        t.refresh(hwnd);
                        true
                    } else { false }
                });
    if serviced { 0 } else { DefWindowProcW(hwnd, msg, wp, lp) }
}

pub fn run(state: Shared, tx: UiAction) -> io::Result<()> {
    run_with(state, tx, Shell_NotifyIconW)
}
pub(crate) fn run_with(state: Shared, tx: UiAction, notify: Notify)
    -> io::Result<()> {
    unsafe {
        let class = wide("Capy.TraySupervisor.1");
        let wc =
            WNDCLASSW {
                lpfnWndProc: Some(proc),
                hInstance: GetModuleHandleW(null()),
                lpszClassName: class.as_ptr(),
                ..zeroed()
            };
        if RegisterClassW(&wc) == 0 {
            return Err(io::Error::last_os_error());
        }
        let hwnd =
            CreateWindowExW(WS_EX_TOOLWINDOW, class.as_ptr(),
                wide("Capy tray supervisor").as_ptr(), WS_POPUP, 0, 0, 0, 0,
                null_mut(), null_mut(), wc.hInstance, null());
        if hwnd.is_null() { return Err(io::Error::last_os_error()); }
        let explorer =
            RegisterWindowMessageW(wide("TaskbarCreated").as_ptr());
        if explorer == 0 || SetTimer(hwnd, 1, 250, None) == 0 {
            let e = io::Error::last_os_error();
            DestroyWindow(hwnd);
            return Err(e);
        }
        TRAY.with(|t|
                *t.borrow_mut() =
                    Some(Tray {
                            notify,
                            state,
                            tx,
                            kind: "",
                            title: String::new(),
                            icon: None,
                            registered: false,
                            explorer,
                        }));
        let mut msg = zeroed();
        let result =
            loop {
                match GetMessageW(&mut msg, null_mut(), 0, 0) {
                    0 => break Ok(()),
                    -1 => break Err(io::Error::last_os_error()),
                    _ => { TranslateMessage(&msg); DispatchMessageW(&msg); }
                }
            };
        KillTimer(hwnd, 1);
        notify(NIM_DELETE, &data(hwnd));
        TRAY.with(|t| t.borrow_mut().take());
        DestroyWindow(hwnd);
        UnregisterClassW(class.as_ptr(), wc.hInstance);
        result
    }
}
