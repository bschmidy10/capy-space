//! Minimal bindings for APIs supplied by Windows. Algorithm and key handles have distinct lifetimes.
use std::ffi::c_void;
use std::{io, mem, ptr, slice};
use std::sync::atomic::{compiler_fence, Ordering};

type Handle = *mut c_void;

#[repr(C)]
struct Blob {
    size: u32,
    data: *mut u8,
}

impl Blob {
    fn borrowed(data: &[u8]) -> io::Result<Self> {
        let size = length(data.len())?;
        let data = if data.is_empty() { b"\0".as_ptr() } else { data.as_ptr() };
        Ok(Self { size, data: data as *mut u8 })
    }
}

#[link(name = "crypt32", kind = "raw-dylib")]
extern "system" {
    fn CryptProtectData(input: *const Blob, description: *const u16, entropy: *const Blob,
        reserved: Handle, prompt: Handle, flags: u32, output: *mut Blob) -> i32;
    fn CryptUnprotectData(input: *const Blob, description: *mut *mut u16, entropy: *const Blob,
        reserved: Handle, prompt: Handle, flags: u32, output: *mut Blob) -> i32;
}

#[link(name = "kernel32")]
extern "system" {
    fn LocalFree(allocation: Handle) -> Handle;
}

fn length(n: usize) -> io::Result<u32> {
    u32::try_from(n).map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "buffer exceeds Windows ULONG"))
}

fn wipe(bytes: &mut [u8]) {
    for byte in bytes {
        // Volatile stores keep the final clear when the allocation immediately goes away.
        unsafe { ptr::write_volatile(byte, 0) };
    }
    compiler_fence(Ordering::SeqCst);
}

pub(crate) struct LocalBlob {
    blob: Blob,
    plaintext: bool,
}

impl LocalBlob {
    pub(crate) fn bytes(&self) -> &[u8] {
        if self.blob.size == 0 {
            &[]
        } else {
            // dpapi_owned checked both pointer and size before publishing this allocation.
            unsafe { slice::from_raw_parts(self.blob.data, self.blob.size as usize) }
        }
    }
}

impl Drop for LocalBlob {
    fn drop(&mut self) {
        if !self.blob.data.is_null() {
            // A successful DPAPI call transfers one LocalAlloc allocation to the caller.
            unsafe {
                if self.plaintext && self.blob.size as usize <= isize::MAX as usize {
                    wipe(slice::from_raw_parts_mut(self.blob.data, self.blob.size as usize));
                }
                LocalFree(self.blob.data.cast());
            }
        }
    }
}

pub(crate) fn dpapi(data: &[u8], entropy: Option<&[u8]>, protect: bool) -> io::Result<Vec<u8>> {
    Ok(dpapi_owned(data, entropy, protect)?.bytes().to_vec())
}

pub(crate) fn dpapi_owned(data: &[u8], entropy: Option<&[u8]>, protect: bool) -> io::Result<LocalBlob> {
    let input = Blob::borrowed(data)?;
    let extra = entropy.map(Blob::borrowed).transpose()?;
    let extra_ptr = extra.as_ref().map_or(ptr::null(), |b| b as *const Blob);
    let mut out = LocalBlob { blob: Blob { size: 0, data: ptr::null_mut() }, plaintext: !protect };
    const UI_FORBIDDEN: u32 = 1;
    // All input slices and descriptors remain live throughout the synchronous call.
    let ok = unsafe {
        if protect {
            CryptProtectData(&input, ptr::null(), extra_ptr, ptr::null_mut(), ptr::null_mut(), UI_FORBIDDEN, &mut out.blob)
        } else {
            CryptUnprotectData(&input, ptr::null_mut(), extra_ptr, ptr::null_mut(), ptr::null_mut(), UI_FORBIDDEN, &mut out.blob)
        }
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    let n = out.blob.size as usize;
    if (n != 0 && out.blob.data.is_null()) || n > isize::MAX as usize {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid DPAPI output"));
    }
    Ok(out)
}

// BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO, as used by app/backup.py.
#[repr(C)]
struct AuthInfo {
    size: u32,
    version: u32,
    nonce: *mut u8,
    nonce_len: u32,
    aad: *mut u8,
    aad_len: u32,
    tag: *mut u8,
    tag_len: u32,
    mac: *mut u8,
    mac_len: u32,
    aad_processed: u32,
    data_processed: u64,
    flags: u32,
}

impl AuthInfo {
    fn new(nonce: &mut [u8], aad: &mut [u8; 8], tag: &mut [u8]) -> Self {
        Self {
            size: mem::size_of::<AuthInfo>() as u32, version: 1, nonce: nonce.as_mut_ptr(), nonce_len: 12,
            aad: aad.as_mut_ptr(), aad_len: 8, tag: tag.as_mut_ptr(), tag_len: 16, mac: ptr::null_mut(),
            mac_len: 0, aad_processed: 0, data_processed: 0, flags: 0,
        }
    }
}

#[link(name = "bcrypt", kind = "raw-dylib")]
extern "system" {
    fn BCryptOpenAlgorithmProvider(out: *mut Handle, algorithm: *const u16, provider: *const u16, flags: u32) -> i32;
    fn BCryptCloseAlgorithmProvider(alg: Handle, flags: u32) -> i32;
    fn BCryptSetProperty(alg: Handle, name: *const u16, value: *const u8, value_len: u32, flags: u32) -> i32;
    fn BCryptDeriveKeyPBKDF2(alg: Handle, pw: *const u8, pw_len: u32, salt: *const u8, salt_len: u32,
        iterations: u64, out: *mut u8, out_len: u32, flags: u32) -> i32;
    fn BCryptGenerateSymmetricKey(alg: Handle, key: *mut Handle, object: *mut u8, object_len: u32,
        secret: *const u8, secret_len: u32, flags: u32) -> i32;
    fn BCryptDestroyKey(key: Handle) -> i32;
    fn BCryptGenRandom(alg: Handle, output: *mut u8, len: u32, flags: u32) -> i32;
    fn BCryptEncrypt(key: Handle, input: *const u8, input_len: u32, padding: *mut AuthInfo, iv: *mut u8,
        iv_len: u32, out: *mut u8, out_len: u32, written: *mut u32, flags: u32) -> i32;
    fn BCryptDecrypt(key: Handle, input: *mut u8, input_len: u32, padding: *mut AuthInfo, iv: *mut u8,
        iv_len: u32, out: *mut u8, out_len: u32, written: *mut u32, flags: u32) -> i32;
}

pub(crate) fn random_bytes<const N: usize>() -> io::Result<[u8; N]> {
    let mut out = [0; N];
    cng(unsafe { BCryptGenRandom(ptr::null_mut(), out.as_mut_ptr(), length(N)?, 2) }, "system random")?;
    Ok(out)
}

fn wide(value: &str) -> Vec<u16> {
    value.encode_utf16().chain(Some(0)).collect()
}

fn cng(status: i32, operation: &'static str) -> io::Result<()> {
    if status == 0 {
        Ok(())
    } else {
        Err(io::Error::new(io::ErrorKind::Other, format!("{operation} failed (0x{:08x})", status as u32)))
    }
}

struct Algorithm(Handle);

impl Algorithm {
    fn open(name: &str, flags: u32) -> io::Result<Self> {
        let mut handle = ptr::null_mut();
        cng(unsafe { BCryptOpenAlgorithmProvider(&mut handle, wide(name).as_ptr(), ptr::null(), flags) }, "open algorithm")?;
        Ok(Self(handle))
    }
}

impl Drop for Algorithm {
    fn drop(&mut self) {
        unsafe { BCryptCloseAlgorithmProvider(self.0, 0) };
    }
}

pub(crate) struct Gcm {
    key: Handle,
    _provider: Algorithm,
}

impl Drop for Gcm {
    fn drop(&mut self) {
        // Drop runs before the algorithm field is released.
        unsafe { BCryptDestroyKey(self.key) };
    }
}

impl Gcm {
    pub(crate) fn derive(passphrase: &str, salt: &[u8; 16]) -> io::Result<Self> {
        let pw_len = length(passphrase.len())?;
        let hash = Algorithm::open("SHA256", 8)?; // BCRYPT_ALG_HANDLE_HMAC_FLAG
        let aes = Algorithm::open("AES", 0)?;
        let mode = wide("ChainingModeGCM");
        cng(unsafe { BCryptSetProperty(aes.0, wide("ChainingMode").as_ptr(), mode.as_ptr().cast(),
            (mode.len() * 2) as u32, 0) }, "set GCM")?;
        let mut raw_key = [0u8; 32];
        let mut key = ptr::null_mut();
        let status = unsafe { BCryptDeriveKeyPBKDF2(hash.0, passphrase.as_ptr(), pw_len, salt.as_ptr(), 16,
            crate::backup::ITERATIONS, raw_key.as_mut_ptr(), 32, 0) };
        let result = cng(status, "derive backup key").and_then(|()| {
            cng(unsafe { BCryptGenerateSymmetricKey(aes.0, &mut key, ptr::null_mut(), 0, raw_key.as_ptr(), 32, 0) },
                "create backup key")
        });
        wipe(&mut raw_key);
        result?;
        Ok(Self { key, _provider: aes })
    }

    pub(crate) fn seal(&self, raw: &[u8], index: u64) -> io::Result<Vec<u8>> {
        let n = length(raw.len())?;
        let mut sealed = vec![0; 28 + raw.len()];
        let (nonce, rest) = sealed.split_at_mut(12);
        nonce.copy_from_slice(&random_bytes::<12>()?);
        let (ciphertext, tag) = rest.split_at_mut(raw.len());
        let mut aad = index.to_le_bytes();
        let mut info = AuthInfo::new(nonce, &mut aad, tag);
        let mut written = 0;
        cng(unsafe { BCryptEncrypt(self.key, raw.as_ptr(), n, &mut info, ptr::null_mut(), 0,
            ciphertext.as_mut_ptr(), n, &mut written, 0) }, "seal backup record")?;
        if written != n {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "short encryption output"));
        }
        Ok(sealed)
    }

    pub(crate) fn open(&self, mut sealed: Vec<u8>, index: u64) -> io::Result<Vec<u8>> {
        let ciphertext_len = sealed.len().checked_sub(28)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "short GCM record"))?;
        let n = length(ciphertext_len)?;
        let (nonce, tail) = sealed.split_at_mut(12);
        let (ciphertext, tag) = tail.split_at_mut(ciphertext_len);
        let mut aad = index.to_le_bytes();
        let mut info = AuthInfo::new(nonce, &mut aad, tag);
        let mut written = 0;
        let buffer = ciphertext.as_mut_ptr();
        // CNG supports identical input/output pointers for in-place AES decryption.
        let status = unsafe { BCryptDecrypt(self.key, buffer, n, &mut info, ptr::null_mut(), 0, buffer, n, &mut written, 0) };
        if status != 0 || written != n {
            wipe(ciphertext);
            return Err(io::Error::new(io::ErrorKind::InvalidData, "backup authentication failed"));
        }
        sealed.copy_within(12..12 + ciphertext_len, 0);
        sealed.truncate(ciphertext_len);
        Ok(sealed)
    }
}

