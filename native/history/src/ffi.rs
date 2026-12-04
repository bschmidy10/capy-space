use super::{read_file, Error};
use std::{panic::catch_unwind, path::Path, slice, str};

type Emit = unsafe extern "C" fn(*const u8, usize, *const u8, usize) -> i32;

/// Synchronous, read-only request. Return zero on success, 1 for an invalid
/// request, 2 for a database error and 3 when the consumer cancels.
///
/// # Safety
/// Path and request are readable UTF-8 byte spans for the duration of this call.
/// The callback may copy its borrowed spans and must not retain either pointer.
#[no_mangle]
pub unsafe extern "C" fn capy_history_read_v1(
    path: *const u8, path_len: usize, request: *const u8, request_len: usize, emit: Option<Emit>,
) -> u32 {
    let Some(emit) = emit else { return 1 };
    if path.is_null() || request.is_null() || path_len == 0 || path_len > 131072
        || request_len == 0 || request_len > 1024 * 1024 {
        return 1;
    }
    let execute = || {
        let path = str::from_utf8(unsafe { slice::from_raw_parts(path, path_len) }).map_err(|_| Error::Input)?;
        let request = unsafe { slice::from_raw_parts(request, request_len) };
        read_file(Path::new(path), request, |rows, embeddings| unsafe {
            emit(rows.as_ptr(), rows.len(), embeddings.as_ptr(), embeddings.len()) == 1
        })
    };
    match catch_unwind(execute) {
        Ok(Ok(())) => 0,
        Ok(Err(Error::Input)) => 1,
        Ok(Err(Error::Cancelled)) => 3,
        _ => 2,
    }
}

