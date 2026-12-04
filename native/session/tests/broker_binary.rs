//! Exercises the GUI-subsystem production executable's redirected binary stdin
//! and the actual Python launcher. This installation has no token file, so it
//! cannot query a real logon ID, subscribe to WTS or ask for Hello.
#![cfg(windows)]

use std::{fs, io::Write, os::windows::process::CommandExt, path::{Path, PathBuf}, process::{Command, Stdio}, time::{SystemTime, UNIX_EPOCH}};

#[test]
fn real_binary_rejects_unsolicited_requests_and_reports_its_error_through_python() {
    let unique = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
    let root = std::env::temp_dir().join(format!("capy-session-fixture-{}-{unique}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let bin = root.join("bin");
    fs::create_dir(&bin).unwrap();
    let exe = bin.join("capy-session-broker.exe");
    fs::copy(env!("CARGO_BIN_EXE_capy-session-broker"), &exe).unwrap();
    for (arguments, bytes, expected) in [
        (false, vec![], 2), (true, vec![0;16], 2), (true, vec![7;17], 2),
        (true, vec![13,10,26,0,255,1,2,3,4,5,6,7,8,9,10,11], 1),
    ] {
        let mut cmd = Command::new(&exe);
        if arguments { cmd.arg("--broker"); }
        let mut child = cmd.creation_flags(0x08000000).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
        if !bytes.is_empty() { child.stdin.as_mut().unwrap().write_all(&bytes).unwrap(); }
        drop(child.stdin.take());
        let output = child.wait_with_output().unwrap();
        assert!(output.stdout.is_empty());
        assert_eq!(output.status.code(), Some(expected));
    }
    let project = std::env::var_os("CAPY_SESSION_PARITY_ROOT").map(PathBuf::from)
        .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().to_owned());
    let output = Command::new(project.join("venv/Scripts/python.exe"))
        .args(["-I", "-B", "-c", include_str!("native_launch.py")])
        .arg(project.join("app/hello_session.py")).arg(&root).creation_flags(0x08000000)
        .stdin(Stdio::null()).output().unwrap();
    fs::remove_file(exe).unwrap();
    fs::remove_dir(bin).unwrap();
    fs::remove_dir(root).unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
}
