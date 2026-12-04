//! C ABI for the in-process Python bridge. The DLL retains ownership of DPAPI output.
use crate::{dpapi::Profile, os::{dpapi_owned, LocalBlob}};
use std::{ffi::c_void, panic::catch_unwind, ptr, slice};

#[repr(C)]
pub struct Output {
    pub data: *const u8,
    pub len: usize,
    pub owner: *mut c_void,
}

impl Output {
    fn empty() -> Self {
        Self { data: ptr::null(), len: 0, owner: ptr::null_mut() }
    }
}

const INVALID_PARAMETER: u32 = 87;
const GEN_FAILURE: u32 = 31;

/// Returns a Windows error code, or zero on success. Profile 1 is history, 2 is
/// memory/SIM. Operation 0 decrypts and 1 encrypts. Input data is never retained.
///
/// # Safety
/// The caller supplies a writable, zero-initialized output descriptor and a valid
/// nonoverlapping input range (null is allowed for zero bytes). Release the descriptor
/// exactly once per success. Never copy its ownership field into another descriptor.
#[no_mangle]
pub unsafe extern "C" fn capy_dpapi_v1(
    profile: u32, operation: u32, input: *const u8, len: usize, output: *mut Output,
) -> u32 {
    if output.is_null() || (input.is_null() && len != 0) || len > u32::MAX as usize || len > isize::MAX as usize {
        return INVALID_PARAMETER;
    }
    let out = unsafe { &mut *output };
    if !out.owner.is_null() || !out.data.is_null() || out.len != 0 {
        return INVALID_PARAMETER;
    }
    let profile = match profile {
        1 => Profile::History,
        2 => Profile::MemoryAndSim,
        _ => return INVALID_PARAMETER,
    };
    let protect = match operation {
        0 => false,
        1 => true,
        _ => return INVALID_PARAMETER,
    };
    let data = if len == 0 { &[] } else { unsafe { slice::from_raw_parts(input, len) } };
    match catch_unwind(|| dpapi_owned(data, profile.entropy(), protect)) {
        Ok(Ok(blob)) => {
            let blob = Box::new(blob);
            let bytes = blob.bytes();
            let result = Output {
                data: if bytes.is_empty() { ptr::null() } else { bytes.as_ptr() },
                len: bytes.len(),
                owner: Box::into_raw(blob).cast(),
            };
            *out = result;
            0
        }
        Ok(Err(err)) => err.raw_os_error().map_or(GEN_FAILURE, |e| e as u32),
        Err(_) => GEN_FAILURE,
    }
}

/// Release with the same DLL that returned the buffer. The descriptor is cleared
/// first, and the DLL uses its own allocation length for cleanup. Repeated release
/// of the same cleared descriptor is harmless.
///
/// # Safety
/// Pass null or the original writable descriptor initialized or returned by this ABI.
#[no_mangle]
pub unsafe extern "C" fn capy_dpapi_release_v1(output: *mut Output) {
    if !output.is_null() {
        let owned = unsafe { ptr::replace(output, Output::empty()) };
        if !owned.owner.is_null() {
            unsafe { drop(Box::from_raw(owned.owner.cast::<LocalBlob>())) };
        }
    }
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn check_descriptor_ownership_and_invalid_inputs() {
        let mut out = Output::empty();
        unsafe {
            assert_ne!(capy_dpapi_v1(7, 1, ptr::null(), 0, &mut out), 0);
            assert_ne!(capy_dpapi_v1(1, 7, ptr::null(), 0, &mut out), 0);
            assert_ne!(capy_dpapi_v1(1, 1, ptr::null(), 1, &mut out), 0);
            if let Some(n) = (u32::MAX as usize).checked_add(1) {
                assert_ne!(capy_dpapi_v1(1, 1, b"x".as_ptr(), n, &mut out), 0);
            }
            assert!(out.owner.is_null());
            assert_eq!(capy_dpapi_v1(1, 1, ptr::null(), 0, &mut out), 0);
            assert!(!out.owner.is_null() && out.len > 0);
            assert_ne!(capy_dpapi_v1(1, 1, ptr::null(), 0, &mut out), 0);
            let mut empty = Output::empty();
            assert_eq!(capy_dpapi_v1(1, 0, out.data, out.len, &mut empty), 0);
            assert_eq!(empty.len, 0);
            assert!(empty.data.is_null());
            capy_dpapi_release_v1(&mut empty);
            capy_dpapi_release_v1(&mut out);
            assert!(out.owner.is_null() && out.data.is_null() && out.len == 0);
            capy_dpapi_release_v1(&mut out);
            capy_dpapi_release_v1(ptr::null_mut());
        }
    }
}
