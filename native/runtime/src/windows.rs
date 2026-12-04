use std::ffi::{c_void, OsString};
use std::io::{self, ErrorKind};
use std::net::{IpAddr, Ipv4Addr, TcpStream};
use std::os::windows::ffi::OsStringExt;
use std::path::PathBuf;
use std::ptr;

#[link(name = "iphlpapi", kind = "raw-dylib")]
extern "system" {
    fn GetExtendedTcpTable(table: *mut c_void, size: *mut u32, order: i32,
                           family: u32, class: u32, reserved: u32) -> u32;
}
#[link(name = "kernel32")]
extern "system" {
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut c_void;
    fn QueryFullProcessImageNameW(process: *mut c_void, flags: u32, name: *mut u16, size: *mut u32) -> i32;
    fn CloseHandle(handle: *mut c_void) -> i32;
}

fn refused() -> io::Error {
    io::Error::new(ErrorKind::PermissionDenied, "Cannot identify the private model connection")
}

pub fn peer_identity(conn: &TcpStream) -> io::Result<(u32, PathBuf)> {
    let client = conn.local_addr()?;
    let server = conn.peer_addr()?;
    let loopback = IpAddr::V4(Ipv4Addr::LOCALHOST);
    if client.ip() != loopback || server.ip() != loopback { return Err(refused()); }
    lookup(client.port(), server.port())
}

pub(crate) fn lookup(client_port: u16, server_port: u16) -> io::Result<(u32, PathBuf)> {
    if client_port == 0 || server_port == 0 || client_port == server_port { return Err(refused()); }
    let mut needed = 0u32;
    let mut words = Vec::<u32>::new();
    // The table can grow between the sizing call and the data call.
    for _ in 0..4 {
        let buf = if words.is_empty() { ptr::null_mut() } else { words.as_mut_ptr().cast() };
        let status = unsafe { GetExtendedTcpTable(buf, &mut needed, 0, 2, 4, 0) };
        if status == 122 && (4..=64 * 1024 * 1024).contains(&needed) {
            words.resize((needed as usize).div_ceil(4), 0);
            continue;
        }
        if status != 0 || words.is_empty() { return Err(refused()); }
        let rows = words[0] as usize;
        if rows > (words.len() - 1) / 6 { return Err(refused()); }
        let local = u32::from_ne_bytes(Ipv4Addr::LOCALHOST.octets());
        for row in words[1..1 + rows * 6].chunks_exact(6) {
            if row[0] == 5 && row[1] == local && u16::from_be(row[2] as u16) == server_port
                && row[3] == local && u16::from_be(row[4] as u16) == client_port
            {
                let pid = row[5];
                let handle = unsafe { OpenProcess(0x1000, 0, pid) };
                if handle.is_null() { return Err(refused()); }
                let mut path = vec![0u16; 32768];
                let mut len = path.len() as u32;
                let ok = unsafe { QueryFullProcessImageNameW(handle, 0, path.as_mut_ptr(), &mut len) };
                unsafe { CloseHandle(handle); }
                if ok == 0 || len == 0 || len as usize >= path.len() { return Err(refused()); }
                return Ok((pid, PathBuf::from(OsString::from_wide(&path[..len as usize]))));
            }
        }
        return Err(refused());
    }
    Err(refused())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn verifies_the_accepted_side_of_a_live_connection() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (_accepted, _) = listener.accept().unwrap();
        let (pid, path) = peer_identity(&client).unwrap();
        assert_eq!(pid, std::process::id());
        assert_eq!(path.canonicalize().unwrap(), std::env::current_exe().unwrap().canonicalize().unwrap());
    }

    #[test]
    fn rejects_incomplete_socket_tuple() {
        assert!(lookup(0, 18181).is_err());
        assert!(lookup(18181, 18181).is_err());
    }
}
