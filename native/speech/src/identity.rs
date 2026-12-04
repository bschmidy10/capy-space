use crate::Failure;
use std::{
    ffi::{c_void, OsStr}, fs::{File, OpenOptions},
    os::windows::{ffi::OsStrExt, fs::{MetadataExt, OpenOptionsExt}},
    path::{Path, PathBuf}, ptr,
};
use windows::{
    core::{s, w, GUID, HRESULT, Interface, PCWSTR},
    Win32::{
        Foundation::{FreeLibrary, HMODULE},
        System::{
            Com::IClassFactory,
            LibraryLoader::{GetModuleFileNameW, GetProcAddress, LoadLibraryExW, SetDefaultDllDirectories,
                            LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR, LOAD_LIBRARY_SEARCH_SYSTEM32},
            Registry::{RegGetValueW, HKEY, HKEY_CLASSES_ROOT, HKEY_LOCAL_MACHINE, REG_EXPAND_SZ,
                       REG_SZ, REG_VALUE_TYPE, RRF_NOEXPAND, RRF_RT_REG_EXPAND_SZ, RRF_RT_REG_SZ},
            SystemInformation::GetSystemDirectoryW,
        },
    },
};

pub const TOKEN: &str = r"SOFTWARE\Microsoft\Speech\Recognizers\Tokens\MS-1033-80-DESK";
pub const ENGINE: GUID = GUID::from_u128(0xdac9f469_0c67_4643_9258_87ec128c5941);
const CLSID: &str = "{DAC9F469-0C67-4643-9258-87EC128C5941}";

pub fn wide(s: &OsStr) -> Vec<u16> { s.encode_wide().chain(Some(0)).collect() }

fn registry_text(hive: HKEY, key: &str, name: PCWSTR) -> Result<(String, REG_VALUE_TYPE), Failure> {
    let sub = wide(OsStr::new(key));
    let mut buf = vec![0u16; 32768];
    let mut bytes = (buf.len() * 2) as u32;
    let mut kind = Default::default();
    // Read the original string. Accept only the known SystemRoot expansion below.
    unsafe {
        RegGetValueW(hive, PCWSTR(sub.as_ptr()), name, RRF_NOEXPAND | RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ,
                     Some(&mut kind),
                     Some(buf.as_mut_ptr().cast()), Some(&mut bytes)).ok()
    }.map_err(|_| Failure::Unavailable)?;
    let len = bytes as usize / 2;
    if bytes % 2 != 0 || len < 2 || len > buf.len()
        || buf[len - 1] != 0 || buf[..len - 1].contains(&0) {
        return Err(Failure::Unavailable);
    }
    Ok((String::from_utf16(&buf[..len - 1]).map_err(|_| Failure::Unavailable)?, kind))
}

fn system_dir() -> Result<PathBuf, Failure> {
    let mut buffer = vec![0; 32768];
    let n = unsafe { GetSystemDirectoryW(Some(&mut buffer)) } as usize;
    if n == 0 || n >= buffer.len() { return Err(Failure::Unavailable); }
    let path = String::from_utf16(&buffer[..n]).map_err(|_| Failure::Unavailable)?;
    let bytes = path.as_bytes();
    if bytes.len() < 3 || !bytes[0].is_ascii_alphabetic() || &bytes[1..3] != b":\\" {
        return Err(Failure::Unavailable);
    }
    Ok(PathBuf::from(path))
}

fn check_registration(engine: &Path) -> Result<(), Failure> {
    let (selected, kind) = registry_text(HKEY_LOCAL_MACHINE, TOKEN, w!("CLSID"))?;
    if kind != REG_SZ || !selected.eq_ignore_ascii_case(CLSID) { return Err(Failure::Unavailable); }
    let inproc = format!(r"CLSID\{CLSID}\InprocServer32");
    let machine = registry_text(HKEY_LOCAL_MACHINE, &format!(r"Software\Classes\{inproc}"), PCWSTR::null())?;
    let effective = registry_text(HKEY_CLASSES_ROOT, &inproc, PCWSTR::null())?;
    let expected = engine.to_str().ok_or(Failure::Unavailable)?;
    for (raw, kind) in [machine, effective] {
        if raw.eq_ignore_ascii_case(expected) { continue; }
        if kind != REG_EXPAND_SZ || !raw.eq_ignore_ascii_case(r"%SystemRoot%\System32\Speech\Engines\SR\spsreng.dll") {
            return Err(Failure::Unavailable);
        }
        let system_root = std::env::var("SystemRoot").map_err(|_| Failure::Unavailable)?;
        if !format!(r"{system_root}\System32\Speech\Engines\SR\spsreng.dll").eq_ignore_ascii_case(expected) {
            return Err(Failure::Unavailable);
        }
    }
    Ok(())
}

struct Image {
    module: HMODULE,
    _pins: Vec<File>,
}

impl Image {
    fn open(path: &Path) -> Result<Self, Failure> {
        let mut pins = Vec::new();
        let ancestors: Vec<_> = path.ancestors().collect();
        for part in ancestors.into_iter().rev() {
            // Read attributes only. Hold every component against rename and reject redirects/recall.
            let sharing = if part == path { 1 } else { 3 }; // Pin each DLL against writes as well.
            let file = OpenOptions::new().access_mode(0x80).share_mode(sharing)
                .custom_flags(0x02000000 | 0x00200000 | 0x00100000).open(part)
                .map_err(|_| Failure::Unavailable)?;
            let meta = file.metadata().map_err(|_| Failure::Unavailable)?;
            if meta.file_attributes() & (0x400 | 0x1000 | 0x40000 | 0x400000) != 0
                || (part == path && !meta.is_file()) || (part != path && !meta.is_dir()) {
                return Err(Failure::Unavailable);
            }
            pins.push(file);
        }
        let name = wide(path.as_os_str());
        let module = unsafe { LoadLibraryExW(PCWSTR(name.as_ptr()), None,
                                             LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32) }
            .map_err(|_| Failure::Unavailable)?;
        let image = Self { module, _pins: pins };
        let mut loaded = vec![0; 32768];
        let n = unsafe { GetModuleFileNameW(Some(module), &mut loaded) } as usize;
        if n == 0 || n >= loaded.len()
            || !String::from_utf16_lossy(&loaded[..n]).eq_ignore_ascii_case(path.to_str().ok_or(Failure::Unavailable)?) {
            return Err(Failure::Unavailable);
        }
        Ok(image)
    }
}

impl Drop for Image {
    fn drop(&mut self) { unsafe { let _ = FreeLibrary(self.module); } }
}

pub struct Inbox {
    sapi: Image,
    _engine: Image,
    engine_path: PathBuf,
}

impl Inbox {
    pub fn open() -> Result<Self, Failure> {
        let system = system_dir()?;
        let engine_path = system.join(r"Speech\Engines\SR\spsreng.dll");
        check_registration(&engine_path)?;
        unsafe { SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) }.map_err(|_| Failure::Unavailable)?;
        Ok(Self { sapi: Image::open(&system.join(r"Speech\Common\sapi.dll"))?,
                  _engine: Image::open(&engine_path)?, engine_path })
    }

    pub fn verify_engine(&self) -> Result<(), Failure> { check_registration(&self.engine_path) }

    pub fn sapi_class<T: Interface>(&self, clsid: &GUID) -> Result<T, Failure> {
        // Resolve SAPI's own class factory from its pinned inbox module. No ProgID/default activation.
        type DllGetClassObject = unsafe extern "system" fn(*const GUID, *const GUID, *mut *mut c_void) -> HRESULT;
        let get = unsafe { GetProcAddress(self.sapi.module, s!("DllGetClassObject")) }.ok_or(Failure::Unavailable)?;
        let get: DllGetClassObject = unsafe { std::mem::transmute(get) };
        let mut raw = ptr::null_mut();
        unsafe { get(clsid, &IClassFactory::IID, &mut raw).ok() }.map_err(|_| Failure::Unavailable)?;
        if raw.is_null() { return Err(Failure::Unavailable); }
        let factory = unsafe { IClassFactory::from_raw(raw) };
        unsafe { factory.CreateInstance(None) }.map_err(|_| Failure::Unavailable)
    }
}
