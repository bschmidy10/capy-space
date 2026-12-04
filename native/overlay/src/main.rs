#![cfg_attr(windows, windows_subsystem = "windows")]
#[cfg(windows)] mod browser;
#[cfg(windows)] mod host;
#[cfg(windows)] mod window;
#[cfg(any(windows, test))] mod commands;

#[cfg(windows)]
fn run() -> Result<(), Box<dyn std::error::Error>> {
    use std::{env, rc::Rc};
    use capy_overlay::HubOrigin;
    use commands::Command;
    use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};

    let mut url = None;
    let mut fixture = false;
    let mut words = Vec::new();
    for arg in env::args_os().skip(1) {
        let arg = arg.into_string().map_err(|_| "invalid argument")?;
        if let Some(value) = arg.strip_prefix("--url=") {
            if url.replace(value.to_owned()).is_some() { return Err("duplicate URL".into()); }
        } else if arg == "--fixture" {
            fixture = true;
        } else {
            words.push(arg);
        }
    }
    let cmd = Command::parse(&words.join(" ")).ok_or("unknown command")?;
    let desktop = window::desktop_name()?;
    let isolated = desktop.strip_prefix("CapyRustOverlay-").is_some_and(|s|
        s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit()));
    if let Some(expected) = env::var_os("CAPY_OVERLAY_FIXTURE_DESKTOP") {
        if !isolated || expected != desktop.as_str() { return Err("fixture desktop mismatch".into()); }
    }
    if fixture && !isolated { return Err("fixture desktop mismatch".into()); }
    // A normal launcher on the isolated rehearsal desktop must never capture pixels.
    let fixture = isolated;
    let suffix = if fixture { desktop.as_str() } else { "" };
    let _instance = match window::Instance::acquire("RustOverlay", suffix)? {
        Some(first) => first,
        None => return window::forward(&cmd),
    };
    // The WinForms host also holds this name from startup through exit.
    // A mixed set of launchers may forward only to their own selected host.
    let _exclusive = window::Instance::acquire("Overlay", suffix)?.ok_or("another overlay is active")?;
    let root = window::root(fixture)?;
    let policy = HubOrigin::from_config(&root.join("config.json"))?;
    let start = policy.startup(url.as_deref().ok_or("startup URL required")?).ok_or("invalid hub origin")?;
    // Browser process overrides could replace the policy arguments or isolated profile.
    for name in ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",
                 "WEBVIEW2_USER_DATA_FOLDER", "WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER",
                 "WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER", "WEBVIEW2_RELEASE_CHANNEL_PREFERENCE"] {
        env::remove_var(name);
    }
    unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok()?; }
    struct Apartment;
    impl Drop for Apartment { fn drop(&mut self) { unsafe { CoUninitialize(); } } }
    let _sta = Apartment;
    let window = window::Window::create(fixture, &root)?;
    let host = Rc::new(host::Host::new(window.hwnd, policy, fixture, cmd));
    window::attach(Some(host.clone()));
    let result = (|| {
        let browser = browser::Browser::create(&host, &root.join("data/overlay-rust-webview2"))?;
        host.attach(browser);
        host.navigate(&start)?;
        window::pump()
    })();
    window::attach(None);
    host.close();
    result
}

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    match run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(_) => {
            // Avoid reflecting startup URLs, tokens and page content.
            eprintln!("Capy overlay could not open or complete the local request.");
            std::process::ExitCode::FAILURE
        }
    }
}

#[cfg(not(windows))]
fn main() { eprintln!("The Capy overlay requires Windows."); }
