use super::*;
use crate::{
    Authority, CapturePermit, Recorder, WindowsOcr, policy::{Policy, State},
    raster::DesktopWebp, storage::Writer,
};
use capy_db::Connection;
use capy_history::store::HistoryStore;
use std::{fs, path::PathBuf};
use std::{ptr::null, time::{SystemTime, UNIX_EPOCH}};
#[link(name="kernel32",kind="raw-dylib")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> HINSTANCE;
}

unsafe extern "system" fn fixture_proc(hwnd: HWND, msg: u32, wp: usize,
    lp: isize) -> isize {
    if msg != WM_PRINTCLIENT { return DefWindowProcW(hwnd, msg, wp, lp); }
    let mut rect = RECT::default();
    GetClientRect(hwnd, &mut rect);
    let dc = wp as HDC;
    FillRect(dc, &rect, GetStockObject(WHITE_BRUSH) as HBRUSH);
    SetTextColor(dc, 0);
    SetBkColor(dc, 0xffffff);
    let face: Vec<u16> = "Arial\0".encode_utf16().collect();
    let font =
        CreateFontW(46, 0, 0, 0, FW_NORMAL as i32, 0, 0, 0,
            DEFAULT_CHARSET as u32, OUT_DEFAULT_PRECIS as u32,
            CLIP_DEFAULT_PRECIS as u32, DEFAULT_QUALITY as u32,
            DEFAULT_PITCH as u32, face.as_ptr());
    let old = SelectObject(dc, font);
    let label: Vec<u16> = "SYNTHETIC ORCHARD".encode_utf16().collect();
    TextOutW(dc, 18, 16, label.as_ptr(), label.len() as i32);
    SelectObject(dc, old);
    DeleteObject(font);
    1
}

#[test]
fn native_client_print_and_inbox_ocr_on_isolated_desktop() {
    let name =
        format!("CapyRecorderFixture{}-{}",std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos());
    let wide: Vec<_> = name.encode_utf16().chain(Some(0)).collect();
    // Creation/attachment must succeed before constructing any windows. No
    // SwitchDesktop, input API, foreground query, or default-desktop fallback.
    let desktop = unsafe {
            CreateDesktopW(wide.as_ptr(), null(), null(), 0,
                DESKTOP_READOBJECTS | DESKTOP_WRITEOBJECTS |
                    DESKTOP_CREATEWINDOW, null())
        };
    assert!(!desktop.is_null(),"could not create private desktop: {}",std::io::Error::last_os_error());
    let desk = Input(desktop);
    assert_eq!(desktop_name(desk.0).unwrap(),name);
    let address = desktop as usize;
    std::thread::spawn(move ||
                    unsafe {
                        assert_ne!(SetThreadDesktop(address as HDESK),0);
                        let tid = GetCurrentThreadId();
                        assert_eq!(desktop_name(GetThreadDesktop(tid)).unwrap(),name);
                        let module = GetModuleHandleW(null());
                        let class: Vec<u16> =
                            format!("{name}Class\0").encode_utf16().collect();
                        let wc = WNDCLASSW {
                                lpfnWndProc: Some(fixture_proc),
                                hInstance: module,
                                lpszClassName: class.as_ptr(),
                                ..Default::default()
                            };
                        assert_ne!(RegisterClassW(&wc),0);
                        let hwnd =
                            CreateWindowExW(0, class.as_ptr(), class.as_ptr(), WS_POPUP,
                                0, 0, 600, 110, null_mut(), null_mut(), module, null());
                        assert!(!hwnd.is_null());
                        let mut pid = 0;
                        assert_eq!(GetWindowThreadProcessId(hwnd,&mut pid),tid);
                        assert_eq!(pid,std::process::id());
                        assert_eq!(desktop_name(GetThreadDesktop(tid)).unwrap(),name);
                        assert_eq!(display_permitted(hwnd),Ok(()));
                        let host = PrivateWindow { hwnd, desktop: name, tid };
                        qualify_history(&host);
                        if SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE) !=
                                0 {
                            assert_eq!(display_permitted(hwnd),Err(Skip::Excluded));
                        }
                        DestroyWindow(hwnd);
                        UnregisterClassW(class.as_ptr(), module);
                    }).join().unwrap();
    drop(desk);
}
struct PrivateWindow {
    hwnd: HWND,
    desktop: String,
    tid: u32,
}
impl PrivateWindow {
    fn verified(&self) -> Result<()> {
        let mut pid = 0;
        if unsafe { GetWindowThreadProcessId(self.hwnd, &mut pid) } !=
                            self.tid || pid != std::process::id() ||
                    unsafe { GetCurrentThreadId() } != self.tid ||
                desktop_name(unsafe { GetThreadDesktop(self.tid) })? !=
                    self.desktop {
            return Err(Skip::Changed);
        }
        display_permitted(self.hwnd)
    }
}
impl Authority for PrivateWindow {
    fn state(&self) -> Result<State> {
        self.verified()?;
        Ok(State {
                grant: Some([13; 16]),
                epoch: 1,
                paused: false,
                idle_seconds: 0,
                power: Power::Full,
                policy: Policy {
                    interval_seconds: 3,
                    idle_seconds: 300,
                    pause_on_saver: true,
                    min_change: 2.5,
                    min_text_change: 0.08,
                    max_width: 800,
                    quality: 90,
                    redact_secrets: true,
                    exclude_processes: vec![],
                    exclude_titles: vec![],
                    exclude_sites: vec![],
                    exclude_private: true,
                },
            })
    }
    fn subject(&self) -> Result<Subject> {
        self.verified()?;
        let (_process, pid, tid, process_birth, app) = owner(self.hwnd)?;
        // The executable running this regression may contain the word "recorder".
        // The generated fixture subject always identifies its own verified HWND.
        Ok(Subject {
                hwnd: self.hwnd as usize,
                pid,
                tid,
                process_birth,
                app,
                title: "Orchard fixture".into(),
                assistant: false,
                page: Page::Native,
            })
    }
    fn with_commit_fence<T>(&self, commit: impl FnOnce() -> Result<T>)
        -> Result<T> {
        self.verified()?;
        commit()
    }
}
impl Source for PrivateWindow {
    fn capture(&self, permit: &CapturePermit<'_>) -> Result<Raster> {
        if permit.subject()?.hwnd != self.hwnd as usize {
            return Err(Skip::Changed);
        }
        render(self.hwnd, || { permit.subject()?; self.verified() })
    }
}
struct Disposable(PathBuf);
impl Drop for Disposable {
    fn drop(&mut self) { fs::remove_dir_all(&self.0).unwrap(); }
}
fn qualify_history(host: &PrivateWindow) {
    let folder = std::env::temp_dir().join(&host.desktop);
    fs::create_dir(&folder).unwrap();
    let temp = Disposable(folder);
    Connection::open(&temp.0.join("myrecall.db"),
                    false).unwrap().execute_batch("PRAGMA journal_mode=WAL;
         CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL NOT NULL,app TEXT,title TEXT,path TEXT,
                             width INTEGER,height INTEGER,text TEXT,emb BLOB);
         CREATE VIRTUAL TABLE frames_fts USING fts5(text,title,app,content='frames',content_rowid='id');
         CREATE TRIGGER ai AFTER INSERT ON frames BEGIN INSERT INTO frames_fts(rowid,text,title,app)
             VALUES(new.id,new.text,new.title,new.app); END;").unwrap();
    let id =
        Recorder::default().tick(host, host, &WindowsOcr, &DesktopWebp,
                &Writer::new(temp.0.clone())).unwrap();
    let store = HistoryStore::new(temp.0.clone());
    let text = store.detail(id, &|| true).unwrap();
    assert!(text["text"].as_str().unwrap().to_uppercase().contains("ORCHARD"));
    assert_eq!(store.search("orchard",None,None,&||true).unwrap()[0]["id"],id);
    for thumb in [false, true] {
        let image = store.image(id, thumb, None, &|| true).unwrap();
        assert_eq!(&image[8..12],b"WEBP");
    }
}
