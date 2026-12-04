use std::{ffi::c_void, panic::catch_unwind, slice, thread};
type Sink = extern "C" fn(*mut c_void, *const u8, usize) -> i32;

/// The caller owns the input for the entire synchronous call and copies the
/// complete JSON result during the callback. On any error no partial OCR is emitted.
///
/// # Safety
/// `pixels` must be readable for `length` bytes; `context` is owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn capy_ocr_bgra_v1(
    pixels: *const u8, length: usize, width: u32, height: u32, sink: Option<Sink>, context: *mut c_void,
) -> i32 {
    let Some(sink) = sink else { return 1; };
    if pixels.is_null() || length == 0 || length > 64 * 1024 * 1024
        || (width as usize).checked_mul(height as usize).and_then(|n| n.checked_mul(4)) != Some(length) {
        return 1;
    }
    let data = unsafe { slice::from_raw_parts(pixels, length) };
    // The embedding process may be an STA or may already have an event loop.
    let result = catch_unwind(|| thread::scope(|scope| {
        thread::Builder::new().name("capy-ocr".into()).spawn_scoped(scope, || super::recognize(width, height, data))
            .ok()?.join().ok()?.ok()
    }));
    match result {
        Ok(Some(bytes)) if bytes.len() <= 8 * 1024 * 1024 => sink(context, bytes.as_ptr(), bytes.len()),
        _ => 2,
    }
}
