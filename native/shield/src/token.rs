use crate::Error;

// Same alphabet, entropy and unpadded encoding as secrets.token_urlsafe(32).
pub(crate) fn issue() -> Result<String, Error> {
    let mut bytes = [0; 32];
    random_bytes(&mut bytes)?;
    let alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut token = String::with_capacity(43);
    let mut bits = 0;
    let mut acc: u32 = 0;
    for byte in bytes {
        acc = (acc << 8) | u32::from(byte);
        bits += 8;
        while bits >= 6 {
            bits -= 6;
            token.push(alphabet[((acc >> bits) & 63) as usize] as char);
        }
    }
    token.push(alphabet[((acc << (6 - bits)) & 63) as usize] as char);
    Ok(token)
}

#[cfg(windows)]
fn random_bytes(bytes: &mut [u8; 32]) -> Result<(), Error> {
    #[link(name = "bcrypt", kind = "raw-dylib")]
    extern "system" {
        fn BCryptGenRandom(algorithm: *mut std::ffi::c_void, output: *mut u8, len: u32, flags: u32) -> i32;
    }
    // SAFETY: system-preferred RNG accepts a null algorithm handle. The pointer
    // addresses the entire writable buffer and is valid until this call returns.
    let status = unsafe { BCryptGenRandom(std::ptr::null_mut(), bytes.as_mut_ptr(), 32, 2) };
    if status == 0 { Ok(()) } else { Err(Error::Unavailable) }
}

#[cfg(unix)]
fn random_bytes(bytes: &mut [u8; 32]) -> Result<(), Error> {
    use std::io::Read;
    std::fs::File::open("/dev/urandom")
        .and_then(|mut file| file.read_exact(bytes))
        .map_err(|_| Error::Unavailable)
}

#[cfg(not(any(windows, unix)))]
fn random_bytes(_: &mut [u8; 32]) -> Result<(), Error> {
    Err(Error::Unavailable)
}
