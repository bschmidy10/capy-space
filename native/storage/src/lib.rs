//! Windows account encryption and streaming I/O for Capy's v1 portable backups.
//! These APIs operate on supplied buffers/streams. They do not locate a profile or restore files.

pub mod backup;
pub mod dpapi;

#[cfg(windows)]
pub mod ffi;
#[cfg(windows)]
mod archive_ffi;

#[cfg(windows)]
#[path = "windows.rs"]
mod os;

#[cfg(not(windows))]
mod os {
    use std::io;

    fn unsupported() -> io::Error {
        io::Error::new(io::ErrorKind::Unsupported, "Capy storage requires Windows cryptography")
    }

    pub(crate) fn dpapi(_: &[u8], _: Option<&[u8]>, _: bool) -> io::Result<Vec<u8>> {
        Err(unsupported())
    }

    pub(crate) fn random_bytes<const N: usize>() -> io::Result<[u8; N]> { Err(unsupported()) }

    pub(crate) struct Gcm;

    impl Gcm {
        pub(crate) fn derive(_: &str, _: &[u8; 16]) -> io::Result<Self> {
            Err(unsupported())
        }

        pub(crate) fn seal(&self, _: &[u8], _: u64) -> io::Result<Vec<u8>> { Err(unsupported()) }

        pub(crate) fn open(&self, _: Vec<u8>, _: u64) -> io::Result<Vec<u8>> {
            Err(unsupported())
        }
    }
}

