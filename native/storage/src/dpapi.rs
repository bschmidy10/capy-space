//! Current-user DPAPI in the same raw binary format as the Python storage helpers.

use std::io;

/// Select the application's entropy explicitly. Decryption never tries alternate profiles.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Profile {
    History,
    MemoryAndSim,
}

impl Profile {
    pub(crate) fn entropy(self) -> Option<&'static [u8]> {
        match self {
            Self::History => Some(b"MyRecall-v1"),
            Self::MemoryAndSim => None,
        }
    }

    pub fn protect(self, plaintext: &[u8]) -> io::Result<Vec<u8>> {
        crate::os::dpapi(plaintext, self.entropy(), true)
    }

    pub fn unprotect(self, blob: &[u8]) -> io::Result<Vec<u8>> {
        crate::os::dpapi(blob, self.entropy(), false)
    }
}

pub fn protect(plaintext: &[u8]) -> io::Result<Vec<u8>> {
    Profile::History.protect(plaintext)
}

pub fn unprotect(blob: &[u8]) -> io::Result<Vec<u8>> {
    Profile::History.unprotect(blob)
}

