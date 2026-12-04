#![cfg(not(windows))]

use capy_session::{availability, Availability, Session};
use std::{io, path::Path, process::{Command, Stdio}};

#[test]
fn unavailable_host_preserves_configured_protection_and_rejects_broker_launch() {
    assert_eq!(availability().unwrap_err().kind(), io::ErrorKind::Unsupported);
    assert_eq!(Session::for_installation(Path::new("synthetic"), b"fixture").err().unwrap().kind(), io::ErrorKind::Unsupported);
    for status in [None, Some(Availability::Available), Some(Availability::DeviceBusy),
                   Some(Availability::DisabledByPolicy), Some(Availability::NotConfiguredForUser),
                   Some(Availability::DeviceNotPresent)] {
        assert!(Availability::protection_required(true, status));
    }
    let output = Command::new(env!("CARGO_BIN_EXE_capy-session-broker")).arg("--broker")
        .stdin(Stdio::null()).output().unwrap();
    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty());
}
