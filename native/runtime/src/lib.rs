//! Identify the process at the other end of an established Capy loopback connection.
//! Callers still own authorization and must compare both PID and image path against
//! the process they launched while holding the same connected socket.
#[cfg(windows)]
mod windows;

#[cfg(windows)]
pub use windows::peer_identity;

#[cfg(windows)]
#[no_mangle]
/// Obtain the accepted server socket's PID and executable path. Returns the number
/// of UTF-16 code units written, or zero if Windows cannot identify the peer.
///
/// # Safety
/// The caller must validate that both live socket endpoints are 127.0.0.1 and
/// keep that connection open throughout verification and dispatch. The two output
/// buffers must be writable, aligned, distinct, and valid for their declared sizes.
pub unsafe extern "C" fn capy_loopback_peer_v1(
    client_port: u16, server_port: u16, pid: *mut u32, path: *mut u16, capacity: usize,
) -> usize {
    use std::os::windows::ffi::OsStrExt;
    if pid.is_null() || path.is_null() || !(2..=32768).contains(&capacity) { return 0; }
    let Ok((found_pid, executable)) = windows::lookup(client_port, server_port) else { return 0; };
    let wide: Vec<_> = executable.as_os_str().encode_wide().collect();
    if wide.is_empty() || wide.len() >= capacity { return 0; }
    std::ptr::copy_nonoverlapping(wide.as_ptr(), path, wide.len());
    path.add(wide.len()).write(0);
    pid.write(found_pid);
    wide.len()
}
