//! A metadata-only Windows scan. The owner of the index supplies policy and authorization.
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, io, path::PathBuf};

#[cfg(windows)]
mod windows;
#[cfg(windows)]
mod bulk;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    pub version: u32,
    pub root: String,
    pub data_dir: String,
    pub excluded_paths: Vec<String>,
    pub excluded_dir_names: Vec<String>,
    pub changed: Option<Vec<String>>,
    /// Return a failed batch when a name needs Python's platform-specific path folding.
    #[serde(default)]
    pub python_compatible: bool,
}

#[derive(Debug, Serialize)]
pub struct Entry {
    pub kind: &'static str,
    pub size: Option<u64>,
    pub mtime: f64,
    pub filetime: u64,
}

#[derive(Debug, Serialize)]
pub struct Batch {
    pub version: u32,
    pub root: PathBuf,
    pub replace: Vec<PathBuf>,
    pub entries: BTreeMap<PathBuf, Entry>,
    pub skipped: usize,
    pub inaccessible: usize,
}

/// Call `check` against the same authorization at scan time and again before committing a batch.
pub fn scan(manifest: &Manifest, mut check: impl FnMut() -> io::Result<()>) -> io::Result<Batch> {
    check()?;
    if manifest.version != 1 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "unsupported scan version"));
    }
    #[cfg(windows)]
    {
        let batch = windows::scan(manifest, &mut check)?;
        check()?;
        Ok(batch)
    }
    #[cfg(not(windows))]
    Err(io::Error::new(io::ErrorKind::Unsupported, "Windows scanner required"))
}
