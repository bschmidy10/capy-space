#![cfg_attr(windows, windows_subsystem = "windows")]
mod model;
#[cfg(windows)] mod api;
#[cfg(windows)] mod peer;
#[cfg(windows)] mod job;
#[cfg(windows)] mod runtime;
#[cfg(windows)] mod shell;
#[cfg(all(test, windows))] mod tests;

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    let result = (|| -> std::io::Result<()> {
        if std::env::args_os().len() != 1 {
            return Err(std::io::Error::other("unexpected tray arguments"));
        }
        let exe = std::env::current_exe()?;
        let bin = exe.parent().filter(|p| p.ends_with("bin")).ok_or_else(||std::io::Error::other("expected installed bin directory"))?;
        let root = bin.parent().ok_or_else(||std::io::Error::other("missing installation root"))?;
        runtime::run(runtime::Setup::installed(root.to_path_buf())?)
    })();
    if result.is_ok() { std::process::ExitCode::SUCCESS } else { std::process::ExitCode::FAILURE }
}
#[cfg(not(windows))]
fn main() { eprintln!("Capy tray requires Windows."); }
