//! Versioned, pure JSON-body builder for the installed Python bridge.
use std::{panic::catch_unwind, ptr, slice};

/// Writes exactly the UTF-8 body, without a terminator, and returns its byte count.
/// Returns -1 for invalid inputs or catalog mismatch, -2 for insufficient output
/// space, and -3 for an internal failure. Errors leave the output untouched.
///
/// # Safety
/// Input must address `input_len` readable bytes; output must address
/// `output_capacity` writable bytes. The two ranges must not overlap.
#[no_mangle]
pub unsafe extern "C" fn capy_plugin_wire_v1(
    input: *const u8,
    input_len: usize,
    output: *mut u8,
    output_capacity: usize,
) -> i32 {
    if input.is_null() || output.is_null() || input_len == 0 || input_len > 4096 {
        return -1;
    }
    let result = catch_unwind(|| {
        let request = unsafe { slice::from_raw_parts(input, input_len) };
        let wire = match crate::catalog::plugin_wire(request) {
            Ok(wire) => wire,
            Err(crate::Error::Unavailable) => return -3,
            Err(_) => return -1,
        };
        if wire.len() > output_capacity {
            return -2;
        }
        let Ok(length) = i32::try_from(wire.len()) else { return -3 };
        unsafe { ptr::copy_nonoverlapping(wire.as_ptr(), output, wire.len()) };
        length
    });
    result.unwrap_or(-3)
}

/// Redact validated UTF-8 with the five native structured rules plus the host's
/// remaining rule spans. Extra pairs are Python/Unicode scalar offsets.
/// Returns the UTF-8 JSON byte count; failures never write a partial result.
///
/// # Safety
/// Input must address input_len bytes; pairs must address 2 * pair_count aligned
/// u32s (may be null for zero pairs); output must address output_capacity
/// writable bytes. All input ranges must be disjoint from the output range.
#[no_mangle]
pub unsafe extern "C" fn capy_shield_text_ucd14_v1(
    input: *const u8, input_len: usize, pairs: *const u32, pair_count: usize,
    output: *mut u8, output_capacity: usize,
) -> i32 {
    unsafe { text_wire(input, input_len, pairs, pair_count, output, output_capacity, false) }
}

/// Complete deterministic typed-text review. The two reserved pair arguments
/// must be empty. The caller still owns authentication and review.
/// # Safety
/// Input and output must address disjoint buffers of their stated lengths.
#[no_mangle]
pub unsafe extern "C" fn capy_shield_review_ucd14_v2(
    input: *const u8, input_len: usize, pairs: *const u32, count: usize,
    output: *mut u8, capacity: usize,
) -> i32 {
    if count != 0 { return -1; }
    unsafe { text_wire(input, input_len, pairs, count, output, capacity, true) }
}

unsafe fn text_wire(input: *const u8, input_len: usize, pairs: *const u32, pair_count: usize,
    output: *mut u8, output_capacity: usize, complete: bool) -> i32 {
    use crate::text::{redact_for_review, review_text, MAX_CHARS, MAX_EXTRA_SPANS};
    if input.is_null() || output.is_null() || input_len > MAX_CHARS * 4 || pair_count > MAX_EXTRA_SPANS ||
        (pair_count > 0 && (pairs.is_null() || !pairs.is_aligned())) { return -1; }
    catch_unwind(|| {
        let input = unsafe { slice::from_raw_parts(input, input_len) };
        let Ok(source) = std::str::from_utf8(input) else { return -1 };
        let raw = if pair_count == 0 { &[][..] } else {
            unsafe { slice::from_raw_parts(pairs, pair_count * 2) }
        };
        let spans: Vec<_> = raw.chunks_exact(2).map(|p| (p[0] as usize, p[1] as usize)).collect();
        let result = if complete { review_text(source) } else { redact_for_review(source, &spans) };
        let Ok(masked) = result else { return -1 };
        let Ok(json) = serde_json::to_vec(&masked) else { return -3 };
        if output_capacity < json.len() { return -2; }
        unsafe { ptr::copy_nonoverlapping(json.as_ptr(), output, json.len()) };
        json.len() as i32
    }).unwrap_or(-3)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn text_ffi_rejects_invalid_utf8_offsets_and_small_outputs_atomically() {
        let mut out = [0x5a; 256];
        let mut call = |text: &[u8], pairs: &[u32], size| unsafe {
            capy_shield_text_ucd14_v1(text.as_ptr(), text.len(), pairs.as_ptr(), pairs.len()/2, out.as_mut_ptr(), size)
        };
        assert_eq!(call(&[0xff], &[], 256), -1);
        assert_eq!(call("🪐A".as_bytes(), &[2, 5], 256), -1);
        assert_eq!(call("雪☃".as_bytes(), &[1, 0], 256), -1);
        assert_eq!(call(b"person@lab.test", &[], 2), -2);
        assert_eq!(out, [0x5a; 256]);
        let count = unsafe { capy_shield_text_ucd14_v1(b"x".as_ptr(), 1, ptr::null(), 0, out.as_mut_ptr(), out.len()) };
        assert_eq!(&out[..count as usize], br#"{"text":"x","count":0}"#);
    }

    #[test]
    fn ffi_rejects_drift_bad_envelopes_and_short_buffers_without_partial_output() {
        let request = json!({
            "provider": "openai", "model": "gpt-4.1-mini", "plugin": "decision-review",
            "request": "checklist", "expected_prompt": "Give a short checklist for comparing options and documenting a decision."
        });
        let call = |input: &[u8], out: &mut [u8]| unsafe {
            capy_plugin_wire_v1(input.as_ptr(), input.len(), out.as_mut_ptr(), out.len())
        };
        let valid = serde_json::to_vec(&request).unwrap();
        let mut buffer = [0x55; 4096];
        assert_eq!(call(&valid, &mut buffer[..8]), -2);
        for (field, value) in [("expected_prompt", "different wording"), ("endpoint", "other"),
                               ("provider", "local"), ("model", "grok-4.7"), ("plugin", "unknown")] {
            let mut bad = request.clone();
            bad[field] = json!(value);
            assert_eq!(call(&serde_json::to_vec(&bad).unwrap(), &mut buffer), -1);
        }
        assert_eq!(call(b"[]", &mut buffer), -1);
        assert_eq!(buffer, [0x55; 4096]);
        let count = call(&valid, &mut buffer);
        assert!(count > 0);
        assert_eq!(buffer[count as usize], 0x55);
        let body: serde_json::Value = serde_json::from_slice(&buffer[..count as usize]).unwrap();
        assert_eq!(body["messages"][0]["content"], request["expected_prompt"]);
    }
}
