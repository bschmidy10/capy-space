//! Cross-process fixture. Neither process switches the input desktop. The only
//! receiver is our own hidden test window, which consumes bytes without showing UI.
use super::*;
use crate::View;
use std::os::windows::process::CommandExt;
use std::process::{Child, Command as Spawn, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::{Duration, Instant};

const DESKTOP_ENV: &str = "CAPY_PLATFORM_FIXTURE_DESKTOP";
const PREFIX: &str = "CapyIpcFixture";
const PAUSE_NEXT_PING: u32 = 0x8001;

const ADD_DUPLICATE: u32 = 0x8003;
const DELAY_PREP_REPLY: u32 = 0x8004;
const PREP_COUNT: u32 = 0x8005;
static PREPS: AtomicUsize = AtomicUsize::new(0);
static DELAY_PREP: AtomicBool = AtomicBool::new(false);
static PAUSE: AtomicBool = AtomicBool::new(false);
static SHOWN: AtomicBool = AtomicBool::new(false);

#[repr(C)]
struct WindowClass {
    style: u32,
    procedure: unsafe extern "system" fn(Handle, u32, usize, isize) -> isize,
    class_extra: i32,
    window_extra: i32,
    instance: Handle,
    icon: Handle,
    cursor: Handle,
    background: Handle,
    menu: *const u16,
    class: *const u16,
}

#[repr(C)]
#[derive(Default)]
struct Message {
    hwnd: Handle,
    msg: u32,
    wp: usize,
    lp: isize,
    time: u32,
    x: i32,
    y: i32,
    private: u32,
}

#[link(name = "user32")]
extern "system" {
    fn CreateDesktopW(name: *const u16, device: *const u16, mode: *const c_void,
                      flags: u32, access: u32, security: *const c_void) -> Handle;
    fn OpenDesktopW(name: *const u16, flags: u32, inherit: i32, access: u32) -> Handle;
    fn GetThreadDesktop(thread: u32) -> Handle;
    fn SetThreadDesktop(handle: Handle) -> i32;
    fn CloseDesktop(handle: Handle) -> i32;
    fn RegisterClassW(class: *const WindowClass) -> u16;
    fn CreateWindowExW(ex: u32, class: *const u16, name: *const u16, style: u32, x: i32, y: i32,
                       w: i32, h: i32, parent: Handle, menu: Handle, instance: Handle, param: *const c_void) -> Handle;
    fn DefWindowProcW(hwnd: Handle, msg: u32, wp: usize, lp: isize) -> isize;
    fn PostQuitMessage(code: i32);
    fn DestroyWindow(hwnd: Handle) -> i32;
    fn GetMessageW(msg: *mut Message, hwnd: Handle, first: u32, last: u32) -> i32;
    fn DispatchMessageW(msg: *const Message) -> isize;
    fn SetTimer(hwnd: Handle, id: usize, ms: u32, callback: *const c_void) -> usize;
}
#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> Handle;
    fn GetCurrentThreadId() -> u32;
}

#[link(name = "ole32", kind = "raw-dylib")]
extern "system" {
    fn CoCreateGuid(guid: *mut Guid) -> i32;
}

fn desktop_name() -> String {
    let mut id = Guid(0, 0, 0, [0; 8]);
    assert_eq!(unsafe { CoCreateGuid(&mut id) }, 0);
    let tail = u64::from_be_bytes(id.3);
    format!("{PREFIX}{:08x}{:04x}{:04x}{tail:016x}", id.0, id.1, id.2)
}

struct Desktop { handle: Handle, original: Handle }
impl Desktop {
    fn enter(name: &str, create: bool) -> Self {
        let suffix = name.strip_prefix(PREFIX).expect("fixture desktop");
        assert!(suffix.len() == 32 && suffix.bytes().all(|b| b.is_ascii_hexdigit()));
        let name = wide(name);
        let access = 0x01 | 0x02 | 0x40 | 0x80; // read/create/enumerate/write window objects
        let original = unsafe { GetThreadDesktop(GetCurrentThreadId()) };
        assert_ne!(original, 0);
        let handle = unsafe {
            if create { CreateDesktopW(name.as_ptr(), null(), null(), 0, access, null()) }
            else { OpenDesktopW(name.as_ptr(), 0, 0, access) }
        };
        assert_ne!(handle, 0, "desktop: {}", std::io::Error::last_os_error());
        let private = Desktop { handle, original };
        assert_ne!(unsafe { SetThreadDesktop(handle) }, 0, "cannot isolate fixture thread");
        private
    }
}
impl Drop for Desktop {
    fn drop(&mut self) {
        unsafe { SetThreadDesktop(self.original); CloseDesktop(self.handle); }
    }
}

fn add_window(title: &[u16], class: &[u16]) -> Handle {
    unsafe { CreateWindowExW(0, class.as_ptr(), title.as_ptr(), 0, 0, 0, 1, 1, 0, 0, GetModuleHandleW(null()), null()) }
}

unsafe extern "system" fn receiver(hwnd: Handle, msg: u32, wp: usize, lp: isize) -> isize {
    match msg {
        WM_COPYDATA => {
            if wp != 0 || lp == 0 { return 0; }
            let cds = &*(lp as *const CopyData);
            if cds.tag != 0 || cds.bytes == 0 || cds.bytes > 64 || cds.bytes % 2 != 0 || cds.data.is_null() {
                return 0;
            }
            let units = std::slice::from_raw_parts(cds.data, cds.bytes as usize / 2);
            // Independent receiver expectations include the terminator.
            if units.iter().copied().eq("show clipboard\0".encode_utf16()) {
                (!SHOWN.swap(true, Ordering::SeqCst)) as isize
            } else if units.iter().copied().eq("hide\0".encode_utf16()) {
                SHOWN.swap(false, Ordering::SeqCst) as isize
            } else if units.iter().copied().eq("prep\0".encode_utf16()) {
                PREPS.fetch_add(1, Ordering::SeqCst);
                if DELAY_PREP.swap(false, Ordering::SeqCst) {
                    std::thread::sleep(Duration::from_millis(4500));
                }
                1
            } else if units.iter().copied().eq("quit\0".encode_utf16()) {
                PostQuitMessage(0);
                1
            } else {
                ["\0", "show\0", "show home\0", "show agent\0", "show tools\0"]
                    .iter().any(|expected| units.iter().copied().eq(expected.encode_utf16())) as isize
            }
        }
        PAUSE_NEXT_PING => { PAUSE.store(true, Ordering::SeqCst); 1 }
        0 if PAUSE.swap(false, Ordering::SeqCst) => {
            std::thread::sleep(Duration::from_millis(5000));
            0
        }
        DELAY_PREP_REPLY => { DELAY_PREP.store(true, Ordering::SeqCst); 1 }
        PREP_COUNT => PREPS.load(Ordering::SeqCst) as isize,
        ADD_DUPLICATE => {
            let mut title = [0u16; 128];
            let mut class = [0u16; 128];
            GetWindowTextW(hwnd, title.as_mut_ptr(), 128);
            GetClassNameW(hwnd, class.as_mut_ptr(), 128);
            (add_window(&title, &class) != 0) as isize
        }
        0x0113 => { PostQuitMessage(0); 1 } // watchdog WM_TIMER
        _ => DefWindowProcW(hwnd, msg, wp, lp),
    }
}

#[test]
#[ignore = "child process entry point for private_desktop_roundtrip"]
fn fixture_receiver() {
    let name = std::env::var(DESKTOP_ENV).expect("parent fixture required");
    let _desktop = Desktop::enter(&name, false);
    let title = wide(&name);
    for label in ["Chrome_WidgetWin_Synthetic", "WindowsForms10.Synthetic"] {
        let class = wide(label);
        let wc = WindowClass { style: 0, procedure: receiver, class_extra: 0, window_extra: 0,
            instance: unsafe { GetModuleHandleW(null()) }, icon: 0, cursor: 0, background: 0,
            menu: null(), class: class.as_ptr() };
        assert_ne!(unsafe { RegisterClassW(&wc) }, 0);
        let hwnd = add_window(&title, &class);
        assert_ne!(hwnd, 0);
        assert_ne!(unsafe { SetTimer(hwnd, 1, 30000, null()) }, 0);
    }
    let mut msg = Message::default();
    loop {
        match unsafe { GetMessageW(&mut msg, 0, 0, 0) } {
            0 => break,
            -1 => panic!("GetMessageW failed"),
            _ => { unsafe { DispatchMessageW(&msg); } }
        }
    }
    // Destroy the receiver and its decoys before detaching this thread's desktop.
    loop {
        let hwnd = unsafe { FindWindowExW(GetDesktopWindow(), 0, null(), title.as_ptr()) };
        if hwnd == 0 { break; }
        assert_eq!(unsafe { GetWindowThreadProcessId(hwnd, null_mut()) }, unsafe { GetCurrentThreadId() });
        assert_ne!(unsafe { DestroyWindow(hwnd) }, 0);
    }
}

struct Receiver(Child);
impl Drop for Receiver {
    fn drop(&mut self) { let _ = self.0.kill(); let _ = self.0.wait(); }
}

#[test]
fn private_desktop_roundtrip() {
    // Use a fresh thread with no windows or hooks, on a never-displayed desktop.
    std::thread::spawn(|| {
        let name = desktop_name();
        let _desktop = Desktop::enter(&name, true);
        let exe = std::env::current_exe().unwrap();
        let titles = [name.as_str()];
        assert!(discover(&exe, &titles).unwrap().is_none());
        let mut child = Receiver(Spawn::new(&exe)
            .args(["--ignored", "--exact", "windows::tests::fixture_receiver", "--nocapture"])
            .env(DESKTOP_ENV, &name).creation_flags(0x08000000)
            .stdin(Stdio::null()).stdout(Stdio::null()).spawn().unwrap());
        let deadline = Instant::now() + Duration::from_secs(10);
        let host = loop {
            if let Some(h) = discover(&exe, &titles).unwrap() { break h; }
            assert!(child.0.try_wait().unwrap().is_none(), "receiver exited");
            assert!(Instant::now() < deadline, "receiver failed to register its window");
            std::thread::sleep(Duration::from_millis(20));
        };
        assert_eq!(host.pid, child.0.id());
        assert_eq!(host.status(), Ok(Status::Host { responsive: true, visible: Some(false) }));
        assert!(matches!(discover(&exe.with_extension("decoy"), &titles), Err(Error::Unverified)));
        assert!(discover(&exe, &[&name.to_uppercase()]).unwrap().is_none());

        for command in ["", "prep", "show", "show home", "show agent", "show tools"] {
            assert_eq!(crate::ffi::dispatch(command.as_bytes(), |cmd| host.send(cmd)), 0, "{command}");
        }
        host.send(Command::Show(View::Clipboard)).unwrap();
        host.send(Command::Hide).unwrap();
        assert_eq!(host.send(Command::Hide), Err(Error::Rejected));
        assert_eq!(host.send(Command::Show(View::Files)), Err(Error::Rejected));
        assert_eq!(host.message(PAUSE_NEXT_PING, 0), Ok(1));
        assert_eq!(host.status(), Ok(Status::Host { responsive: false, visible: Some(false) }));
        // Windows may classify the receiver as hung until it pumps messages again.
        let recovery = Instant::now() + Duration::from_secs(8);
        while host.status().unwrap() != (Status::Host { responsive: true, visible: Some(false) }) {
            assert!(Instant::now() < recovery, "receiver did not recover from the synthetic stall");
            std::thread::sleep(Duration::from_millis(20));
        }
        // The receiver applies prep before delaying the reply. The ABI must report
        // uncertain delivery exactly once even though the receiver's state changed.
        assert_eq!(host.message(PREP_COUNT, 0), Ok(1));
        assert_eq!(host.message(DELAY_PREP_REPLY, 0), Ok(1));
        assert_eq!(crate::ffi::dispatch(b"prep", |cmd| host.send(cmd)), 5);
        assert_eq!(host.message(PREP_COUNT, 0), Ok(2));

        assert_eq!(host.message(ADD_DUPLICATE, 0), Ok(1));
        assert!(matches!(discover(&exe, &titles), Err(Error::Ambiguous)));
        assert_eq!(crate::ffi::dispatch(b"quit", |cmd| host.send(cmd)), 0);
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            if let Some(exit) = child.0.try_wait().unwrap() {
                assert!(exit.success(), "receiver failed during cleanup");
                break;
            }
            assert!(Instant::now() < deadline, "receiver failed to exit");
            std::thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(host.send(Command::Hide), Err(Error::TargetChanged));
        assert!(discover(&exe, &titles).unwrap().is_none());
    }).join().unwrap();
}

#[test]
fn caption_collisions_do_not_hide_or_invent_a_host() {
    struct Windows(Vec<Handle>);
    impl Windows {
        fn add(&mut self, class: &[u16]) -> Handle {
            let hwnd = add_window(&wide("Capy Space"), class);
            assert_ne!(hwnd, 0);
            self.0.push(hwnd);
            hwnd
        }
    }
    impl Drop for Windows {
        fn drop(&mut self) {
            for hwnd in self.0.drain(..).rev() { unsafe { DestroyWindow(hwnd); } }
        }
    }
    std::thread::spawn(|| {
        let name = desktop_name();
        let _desktop = Desktop::enter(&name, true);
        let exe = std::env::current_exe().unwrap();
        let mut windows = Windows(Vec::new());
        let unrelated = wide("STATIC");
        let class = wide("WindowsForms10.CapyCaptionRegression");
        let wc = WindowClass { style: 0, procedure: receiver, class_extra: 0, window_extra: 0,
            instance: unsafe { GetModuleHandleW(null()) }, icon: 0, cursor: 0, background: 0,
            menu: null(), class: class.as_ptr() };
        assert_ne!(unsafe { RegisterClassW(&wc) }, 0);

        for _ in 0..160 { windows.add(&unrelated); }
        assert!(matches!(discover(&exe, TITLES), Ok(None)), "unrelated captions must permit cold startup");
        let expected = windows.add(&class);
        // Both ahead of and behind the receiver in the desktop Z order.
        for _ in 0..12 { windows.add(&unrelated); }
        let found = discover(&exe, TITLES).unwrap().expect("one verified receiver");
        assert_eq!(found.hwnd, expected);
        assert_eq!(found.send(Command::ExplicitHome), Ok(()));
        assert!(matches!(discover(&exe.with_extension("other"), TITLES), Err(Error::Unverified)));
        windows.add(&class);
        assert!(matches!(discover(&exe, TITLES), Err(Error::Ambiguous)));
    }).join().unwrap();
}

#[test]
fn native_abi_and_accepted_titles() {
    use std::mem::{size_of, align_of};
    assert_eq!(TITLES, &["Capy Space", "Capy Here", "MyRecall"]);
    assert_eq!(size_of::<CopyData>(), 3 * size_of::<usize>());
    assert_eq!(align_of::<CopyData>(), align_of::<usize>());
    assert_eq!(size_of::<Guid>(), 16);
    assert_eq!(size_of::<Message>(), if size_of::<usize>() == 8 { 48 } else { 32 });
}
