//! Synchronous, bounded metadata batches. No borrowed pointer survives its callback.
use crate::windows::{self, Authority};
use std::{
    cell::RefCell, fs::Metadata, io, os::windows::fs::MetadataExt, panic::catch_unwind,
    path::{Path, PathBuf}, slice, str, time::{Duration, Instant},
};

type Check = extern "C" fn() -> i32;
type Permit = extern "C" fn(*const u8, usize, u32, i32) -> i32;
type Rows = extern "C" fn(*const u8, usize) -> i32;

fn interrupted() -> io::Error {
    io::Error::new(io::ErrorKind::Interrupted, "scan interrupted")
}

struct Applied {
    permit: Permit,
    mask: u32,
    last_permitted_dir: RefCell<PathBuf>,
}

impl Authority for Applied {
    fn permit(&self, path: &Path, attributes: u32, directory: bool) -> io::Result<bool> {
        // No callback can grant traversal of a reparse point.
        if attributes & 0x400 != 0 || (path.file_name().is_some() && attributes & self.mask != 0) {
            return Ok(false);
        }
        let Some(raw) = path.to_str() else { return Ok(false) }; // Python excludes unpaired surrogates.
        // Files contribute directory-entry metadata only. Host-side name checks run
        // on the batch before inserting a row. Only directories can be opened here.
        if !directory || self.last_permitted_dir.borrow().as_path() == path {
            return Ok(true);
        }
        match (self.permit)(raw.as_ptr(), raw.len(), attributes, i32::from(directory)) {
            0 => Ok(false),
            1 => {
                self.last_permitted_dir.replace(path.to_owned());
                Ok(true)
            }
            _ => Err(interrupted()),
        }
    }
}

struct Batch {
    rows: Vec<(String, Option<u64>, u64, bool)>,
    bytes: usize,
    send: Rows,
}

impl Batch {
    fn push(&mut self, relative: &Path, metadata: &Metadata) -> io::Result<()> {
        let name = relative.to_str().ok_or_else(|| io::Error::other("unrepresentable name"))?;
        let leaf = relative.file_name().and_then(|value| value.to_str()).unwrap_or("");
        let check_leaf = !metadata.is_dir() && (!leaf.is_ascii() || !windows::valid_name(leaf));
        self.rows.push((name.to_owned(), (!metadata.is_dir()).then_some(metadata.len()),
                        metadata.last_write_time(), check_leaf));
        self.bytes += name.len();
        if self.rows.len() >= 512 || self.bytes >= 256 * 1024 {
            self.flush()?;
        }
        Ok(())
    }

    fn flush(&mut self) -> io::Result<()> {
        if !self.rows.is_empty() {
            let bytes = serde_json::to_vec(&self.rows)?;
            if (self.send)(bytes.as_ptr(), bytes.len()) != 1 {
                return Err(interrupted());
            }
            self.rows.clear();
            self.bytes = 0;
        }
        Ok(())
    }
}

fn run(root: &str, data: &str, mask: u32, check: Check, permit: Permit, send: Rows) -> io::Result<usize> {
    if check() != 1 { return Err(interrupted()); }
    let root = windows::absolute(root)?;
    windows::absolute(data)?;
    let policy = Applied { permit, mask, last_permitted_dir: RefCell::new(PathBuf::new()) };
    let mut batch = Batch { rows: Vec::with_capacity(512), bytes: 0, send };
    let mut last_check = Instant::now();
    let mut poll = || {
        if last_check.elapsed() >= Duration::from_millis(25) {
            if check() != 1 { return Err(interrupted()); }
            last_check = Instant::now();
        }
        Ok(())
    };
    let skipped = windows::full(&root, &policy, &mut poll, &mut |path, info| {
        let relative = path.strip_prefix(&root).map_err(io::Error::other)?;
        batch.push(relative, info)
    })?;
    if check() != 1 { return Err(interrupted()); }
    batch.flush()?;
    Ok(skipped)
}

/// Visit one local root. Returns its skipped count, or -1 to discard all staged batches.
///
/// # Safety
/// Both inputs must be readable UTF-8 byte slices of the supplied lengths for this call.
/// Callbacks must remain valid, run synchronously, and copy any data retained after returning.
#[no_mangle]
pub unsafe extern "C" fn capy_find_batches_v1(
    root: *const u8, root_len: usize, data: *const u8, data_len: usize, mask: u32,
    check: Option<Check>, permit: Option<Permit>, rows: Option<Rows>,
) -> i32 {
    if root.is_null() || data.is_null() || !(1..=131_040).contains(&root_len)
        || !(1..=131_040).contains(&data_len) { return -1; }
    let (Some(check), Some(permit), Some(rows)) = (check, permit, rows) else { return -1 };
    catch_unwind(|| {
        let root = str::from_utf8(unsafe { slice::from_raw_parts(root, root_len) }).ok()?;
        let data = str::from_utf8(unsafe { slice::from_raw_parts(data, data_len) }).ok()?;
        i32::try_from(run(root, data, mask, check, permit, rows).ok()?).ok()
    }).ok().flatten().unwrap_or(-1)
}

#[cfg(test)]
mod tests {
    use super::*;

    extern "C" fn reject() -> i32 { 0 }
    extern "C" fn no_entry(_: *const u8, _: usize, _: u32, _: i32) -> i32 { -1 }
    extern "C" fn no_rows(_: *const u8, _: usize) -> i32 { -1 }

    #[test]
    fn rejects_missing_buffers_callbacks_and_revoked_owner() {
        let root = br"C:\fixture";
        let run = |pointer, len, check| unsafe {
            capy_find_batches_v1(pointer, len, root.as_ptr(), root.len(), 0x441406,
                                 check, Some(no_entry), Some(no_rows))
        };
        assert_eq!(run(std::ptr::null(), 1, Some(reject)), -1);
        assert_eq!(run(root.as_ptr(), root.len(), None), -1);
        assert_eq!(run(root.as_ptr(), root.len(), Some(reject)), -1);
    }

    #[test]
    fn failed_staging_callback_aborts_the_batch() {
        let mut batch = Batch { rows: vec![("x.txt".into(), Some(1), 1, false)], bytes: 5, send: no_rows };
        assert_eq!(batch.flush().unwrap_err().kind(), io::ErrorKind::Interrupted);
    }
}
