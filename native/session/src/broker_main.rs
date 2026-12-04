#![cfg_attr(windows, windows_subsystem = "windows")]

fn main() {
    std::process::exit(capy_session::broker_main());
}
