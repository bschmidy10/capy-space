//! Hold local directory/file handles against rename or replacement during reads.
use super::AccessError;
use std::{fs::{File, OpenOptions}, io::{Read, ErrorKind}, os::windows::{ffi::OsStrExt,
    fs::{MetadataExt,OpenOptionsExt},io::AsRawHandle}, path::{Component, Path, PathBuf, Prefix}};
use windows_sys::Win32::Storage::FileSystem::{GetDriveTypeW, GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION};

pub(super) fn component(name: &str) -> bool {
    if name.is_empty() || name.ends_with(['.',' ']) || name.chars().any(|c| c<' ' || r#"<>:"/\|?*"#.contains(c)) {
        return false;
    }
    let device = name.split('.').next().unwrap_or("").trim_end().to_ascii_uppercase();
    if matches!(device.as_str(),"AUX"|"PRN"|"NUL"|"CON"|"CLOCK$"|"CONIN$"|"CONOUT$") { return false; }
    !matches!(device.strip_prefix("COM").or_else(||device.strip_prefix("LPT")),
        Some("1"|"2"|"3"|"4"|"5"|"6"|"7"|"8"|"9"|"¹"|"²"|"³"))
}

fn io_error(e: std::io::Error) -> AccessError {
    if e.kind() == ErrorKind::NotFound { AccessError::Missing } else { AccessError::Unavailable }
}

pub(super) struct Pinned {
    pub path: PathBuf,
    handles: Vec<File>,
}

impl Pinned {
    pub fn open(path: &Path, directory: bool, contents: bool) -> Result<Self,AccessError> {
        let text = path.to_str().ok_or(AccessError::Changed)?;
        let path = Path::new(text.strip_prefix(r"\\?\").unwrap_or(text));
        if !path.is_absolute() || !matches!(path.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),Prefix::Disk(_)))
            || path.components().any(|p| matches!(p,Component::ParentDir) || matches!(p,Component::Normal(s) if !s.to_str().is_some_and(component))) {
            return Err(AccessError::Changed);
        }
        let mut chain: Vec<_> = path.ancestors().collect();
        chain.reverse();
        let drive: Vec<_> = chain[0].as_os_str().encode_wide().chain(Some(0)).collect();
        if !matches!(unsafe { GetDriveTypeW(drive.as_ptr()) }, 2|3|6) { return Err(AccessError::Changed); }
        let mut handles = Vec::with_capacity(chain.len());
        for part in chain {
            let leaf = part == path;
            let mut options = OpenOptions::new();
            // Read attributes, and keep SQLite writers working. Raster readers additionally deny writes.
            options.access_mode(if leaf && contents { 0x80000000 } else { 0x80 })
                .share_mode(if leaf && contents {1} else {3})
                .custom_flags(0x02000000 | 0x00200000 | 0x00100000);
            let handle = options.open(part).map_err(io_error)?;
            let meta = handle.metadata().map_err(io_error)?;
            if meta.file_attributes() & (0x400|0x1000|0x40000|0x400000) != 0 || meta.is_dir() != (!leaf || directory) {
                return Err(AccessError::Changed);
            }
            if leaf && !directory {
                let mut info: BY_HANDLE_FILE_INFORMATION = unsafe { std::mem::zeroed() };
                if unsafe {GetFileInformationByHandle(handle.as_raw_handle(),&mut info)} == 0 || info.nNumberOfLinks != 1
                    || !meta.is_file() { return Err(AccessError::Changed); }
            }
            handles.push(handle);
        }
        Ok(Self {path:path.to_owned(),handles})
    }

    pub fn read(mut self, limit: u64) -> Result<Vec<u8>,AccessError> {
        let handle = self.handles.last_mut().ok_or(AccessError::Unavailable)?;
        let size = handle.metadata().map_err(io_error)?.len();
        if size>limit {return Err(AccessError::Unavailable);}
        let mut bytes = Vec::new();
        handle.take(size+1).read_to_end(&mut bytes).map_err(io_error)?;
        if bytes.len() as u64 != size {return Err(AccessError::Changed);}
        Ok(bytes)
    }
}

