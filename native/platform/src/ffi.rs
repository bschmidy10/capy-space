//! Stable C ABI used by the Python hub launcher. See include/capy_platform.h.
use crate::{Command, Error, View};
use std::panic::catch_unwind;

const INVALID: i32 = 2;
const INTERNAL: i32 = 9;
const MAX_COMMAND: usize = 63;

fn parse(text: &str) -> Option<Command> {
    Some(match text {
        "" => Command::Warm,
        "show" => Command::Show(View::Home),
        "show home" => Command::ExplicitHome,
        "hide" => Command::Hide,
        "prep" => Command::Prep,
        "quit" => Command::Quit,
        _ => Command::Show(View::parse(text.strip_prefix("show ")?)?),
    })
}

fn result_code(result: Result<(), Error>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(Error::Absent) => 1,
        Err(Error::Ambiguous) => 3,
        Err(Error::TargetChanged) => 4,
        Err(Error::DeliveryFailed) => 5,
        Err(Error::Rejected) => 6,
        Err(Error::Unverified) => 7,
        Err(Error::InstallPath | Error::Unsupported) => 8,
    }
}

pub(crate) fn dispatch(bytes: &[u8], deliver: impl FnOnce(Command) -> Result<(), Error>) -> i32 {
    let Some(cmd) = std::str::from_utf8(bytes).ok().and_then(parse) else { return INVALID; };
    result_code(deliver(cmd))
}

/// Synchronously discover the host and queue at most one command.
///
/// # Safety
/// For a nonzero length of at most 63, a non-null pointer must be readable
/// for that many bytes until this function returns. No pointer is retained.
#[no_mangle]
pub unsafe extern "C" fn capy_overlay_send_v1(data: *const u8, len: usize) -> i32 {
    if len > MAX_COMMAND || (len != 0 && data.is_null()) { return INVALID; }
    let bytes = if len == 0 { &[] } else { unsafe { std::slice::from_raw_parts(data, len) } };
    catch_unwind(|| dispatch(bytes, crate::send)).unwrap_or(INTERNAL)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn abi_commands_round_trip_without_rewriting_the_view() {
        for wire in ["", "show", "show home", "hide", "prep", "quit", "show agent", "show tools",
                     "show prefs", "show meetings", "show files", "show clipboard", "show capyplugins",
                     "show capyshield", "show capysend", "show capyfind"] {
            assert_eq!(dispatch(wire.as_bytes(), |cmd| { assert_eq!(cmd.wire(), wire); Ok(()) }), 0);
        }
    }

    #[test]
    fn invalid_abi_calls_never_discover_or_send() {
        for bytes in [&b"ready"[..], b"show unknown", b"show prefs\0", b"quit now", &[255]] {
            assert_eq!(dispatch(bytes, |_| panic!("must not dispatch")), INVALID);
            assert_eq!(unsafe { capy_overlay_send_v1(bytes.as_ptr(), bytes.len()) }, INVALID);
        }
        assert_eq!(unsafe { capy_overlay_send_v1(std::ptr::null(), 1) }, INVALID);
        assert_eq!(unsafe { capy_overlay_send_v1(std::ptr::null(), usize::MAX) }, INVALID);
    }
}
