//! Last failure on the calling capture thread. Stage names are static; no endpoint IDs or audio.
use crate::Error;
use std::cell::Cell;

#[derive(Clone, Copy)]
struct Detail {
    stage: &'static str,
    domain: &'static str,
    code: i32,
}

thread_local! {
    static LAST: Cell<Option<Detail>> = const { Cell::new(None) };
    static RETRIED: Cell<Option<Detail>> = const { Cell::new(None) };
}

pub fn clear() {
    LAST.set(None);
    RETRIED.set(None);
}

pub fn fail(stage: &'static str, domain: &'static str, code: i32, kind: Error) -> Error {
    LAST.set(Some(Detail { stage, domain, code }));
    kind
}

pub fn at<T>(result: windows::core::Result<T>, stage: &'static str, kind: Error) -> Result<T, Error> {
    result.map_err(|err| fail(stage, "HRESULT", err.code().0, kind))
}

pub fn try_timer() -> bool {
    use windows::Win32::Media::Audio::*;
    let Some(detail) = LAST.get() else { return false };
    let compatible = matches!(detail.stage, "Initialize(event)" | "SetEventHandle")
        && (detail.code == 0x80070057u32 as i32 || detail.code == 0x80004001u32 as i32
            || detail.code == AUDCLNT_E_EVENTHANDLE_NOT_EXPECTED.0
            || detail.code == AUDCLNT_E_INVALID_DEVICE_PERIOD.0
            || detail.code == AUDCLNT_E_BUFDURATION_PERIOD_NOT_EQUAL.0);
    if compatible {
        RETRIED.set(Some(detail));
        LAST.set(None);
    }
    compatible
}

pub fn message() -> String {
    let Some(d) = LAST.get() else { return String::new() };
    let mut text = format!("{}: {} 0x{:08X}", d.stage, d.domain, d.code as u32);
    if let Some(first) = RETRIED.get() {
        text.push_str(&format!(" (after {}: 0x{:08X})", first.stage, first.code as u32));
    }
    text
}
