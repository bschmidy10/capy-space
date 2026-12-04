use crate::{Batch, Entry, Manifest};
use std::{
    collections::BTreeMap,
    ffi::{c_void, OsStr, OsString},
    fs::{self, File, Metadata, OpenOptions, ReadDir},
    io,
    os::windows::{
        ffi::{OsStrExt, OsStringExt},
        fs::{MetadataExt, OpenOptionsExt},
        io::AsRawHandle,
    },
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

#[link(name = "kernel32")]
extern "system" {
    fn GetDriveTypeW(root: *const u16) -> u32;
    fn GetFileAttributesW(path: *const u16) -> u32;
    fn GetFinalPathNameByHandleW(handle: *mut c_void, buffer: *mut u16, size: u32, flags: u32) -> u32;
    fn CompareStringOrdinal(a: *const u16, na: i32, b: *const u16, nb: i32, ignore_case: i32) -> i32;
}

const REPARSE: u32 = 0x400;
const BLOCKED: u32 = REPARSE | 0x2 | 0x4 | 0x1000 | 0x40000 | 0x400000;
const READ_ATTRIBUTES: u32 = 0x80;
const OPEN_DIRECTORY_OR_LINK: u32 = 0x02000000 | 0x00200000 | 0x00100000; // backup semantics, open reparse point, no recall
const SKIP_DIRS: &[&str] = &["node_modules", "venv", "__pycache__", "appdata", "$recycle.bin",
    "site-packages", "obj"]; // All dot directories are independently excluded.

fn invalid() -> io::Error { io::Error::new(io::ErrorKind::InvalidInput, "invalid scan policy or path") }
fn excluded() -> io::Error { io::Error::new(io::ErrorKind::PermissionDenied, "excluded or aliased path") }
fn limit() -> io::Error { io::Error::new(io::ErrorKind::InvalidData, "scan limit reached") }

pub(super) fn valid_name(name: &str) -> bool {
    if name.is_empty() || name.ends_with('.') || name.ends_with(' ') ||
        name.chars().any(|c| c < ' ' || r#"<>:"/\|?*"#.contains(c)) {
        return false;
    }
    let stem = name.split('.').next().unwrap_or("").trim_end().to_ascii_uppercase();
    if matches!(stem.as_str(), "AUX" | "PRN" | "NUL" | "CON" | "CONIN$" | "CONOUT$" | "CLOCK$") {
        return false;
    }
    let device_number = stem.strip_prefix("COM").or_else(|| stem.strip_prefix("LPT"));
    !matches!(device_number, Some("0" | "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"))
}

pub(super) fn absolute(raw: &str) -> io::Result<PathBuf> {
    let value = raw.replace('/', "\\");
    let bytes = value.as_bytes();
    if bytes.len() < 3 || !bytes[0].is_ascii_alphabetic() || &bytes[1..3] != b":\\" ||
        value.encode_utf16().count() > 32760 { return Err(invalid()); }
    let mut path = PathBuf::from(format!("{}:\\", (bytes[0] as char).to_ascii_uppercase()));
    for part in value[3..].split('\\').filter(|p| !p.is_empty()) {
        if !valid_name(part) { return Err(invalid()); }
        path.push(part);
    }
    Ok(path)
}

fn relative(raw: &str) -> io::Result<PathBuf> {
    if raw.encode_utf16().count() > 32760 { return Err(invalid()); }
    let mut path = PathBuf::new();
    for part in raw.split(['/', '\\']) {
        if !valid_name(part) { return Err(invalid()); }
        path.push(part);
    }
    Ok(path)
}

fn wide(s: &OsStr) -> Vec<u16> { s.encode_wide().collect() }

fn same_name(a: &[u16], b: &[u16]) -> bool {
    // Equal Windows names can have different case and can be non-ASCII.
    matches!(unsafe { CompareStringOrdinal(a.as_ptr(), a.len() as i32, b.as_ptr(), b.len() as i32, 1) }, 0 | 2)
}

fn policy_name(name: &str) -> String {
    // Python re.I additionally matches dotless/dotted I, long S, and Kelvin sign in ASCII rules.
    name.replace(['İ', 'ı'], "i").replace('ſ', "s").to_lowercase()
}

struct Policy {
    paths: Vec<Vec<u16>>,
    dirs: Vec<String>,
}

impl Policy {
    fn new(m: &Manifest) -> io::Result<Self> {
        if m.excluded_paths.len() > 256 || m.excluded_dir_names.len() > 256 { return Err(invalid()); }
        let mut paths = Vec::new();
        for raw in std::iter::once(&m.data_dir).chain(&m.excluded_paths) {
            let path = absolute(raw)?;
            // Policy uses long local names; a short-name alias cannot safely identify an exclusion.
            if raw.contains('~') { return Err(invalid()); }
            paths.push(wide(path.as_os_str()));
        }
        let mut dirs = Vec::new();
        for name in &m.excluded_dir_names {
            if !valid_name(name) { return Err(invalid()); }
            dirs.push(policy_name(name));
        }
        Ok(Self { paths, dirs })
    }

    fn allows(&self, path: &Path, attributes: u32, directory: bool) -> bool {
        let encoded = wide(path.as_os_str());
        if attributes & REPARSE != 0 || self.paths.iter().any(|p| same_name(&encoded, p)) { return false; }
        let Some(name) = path.file_name() else { return true }; // volume roots can be hidden/system
        let Some(name) = name.to_str() else { return false };
        if attributes & BLOCKED != 0 || !valid_name(name) { return false; }
        if !directory { return true; }
        let lower = policy_name(name);
        let parent = path.parent().and_then(Path::file_name).and_then(OsStr::to_str);
        !name.starts_with('.') && !SKIP_DIRS.contains(&lower.as_str()) && !self.dirs.contains(&lower) &&
            !(lower == "debug" && parent.is_some_and(|p| policy_name(p) == "bin"))
    }
}

fn local_drive(root: &Path) -> io::Result<()> {
    let drive = root.ancestors().last().ok_or_else(invalid)?;
    let mut name = wide(drive.as_os_str());
    name.push(0);
    // GetDriveTypeW reads this local drive's type before any filesystem traversal.
    if matches!(unsafe { GetDriveTypeW(name.as_ptr()) }, 2 | 3 | 6) { Ok(()) } else { Err(excluded()) }
}

pub(super) trait Authority {
    fn permit(&self, path: &Path, attributes: u32, directory: bool) -> io::Result<bool>;
}

impl Authority for Policy {
    fn permit(&self, path: &Path, attributes: u32, directory: bool) -> io::Result<bool> {
        Ok(self.allows(path, attributes, directory))
    }
}

fn pin(path: &Path, policy: &dyn Authority, directory_only: bool) -> io::Result<(File, Metadata)> {
    let mut name: Vec<u16> = r"\\?\".encode_utf16().collect();
    name.extend(path.as_os_str().encode_wide());
    name.push(0);
    let attributes = unsafe { GetFileAttributesW(name.as_ptr()) };
    if attributes == u32::MAX { return Err(io::Error::last_os_error()); }
    if directory_only && attributes & 0x10 == 0 { return Err(excluded()); }
    if !policy.permit(path, attributes, attributes & 0x10 != 0)? { return Err(excluded()); }
    let file = OpenOptions::new().access_mode(READ_ATTRIBUTES).share_mode(1)
        .custom_flags(OPEN_DIRECTORY_OR_LINK).open(path)?;
    let info = file.metadata()?;
    if directory_only && !info.is_dir() { return Err(excluded()); }
    if !policy.permit(path, info.file_attributes(), info.is_dir())? { return Err(excluded()); }
    let mut actual = vec![0; wide(path.as_os_str()).len() + 6];
    let count = unsafe {
        GetFinalPathNameByHandleW(file.as_raw_handle(), actual.as_mut_ptr(), actual.len() as u32, 0)
    } as usize;
    if count == 0 || count >= actual.len() { return Err(excluded()); }
    let actual = OsString::from_wide(&actual[..count]).into_string().map_err(|_| excluded())?;
    let actual = actual.strip_prefix(r"\\?\").ok_or_else(excluded)?;
    // Require the long, exact component spelling, also on case-sensitive directories.
    if absolute(actual)? != path { return Err(excluded()); }
    Ok((file, info))
}

fn directory_chain(path: &Path, policy: &dyn Authority) -> io::Result<Vec<File>> {
    let components: Vec<_> = path.ancestors().collect();
    if components.len() > 256 { return Err(limit()); }
    let mut pins = Vec::with_capacity(components.len());
    for directory in components.into_iter().rev() {
        let (handle, info) = pin(directory, policy, true)?;
        if !info.is_dir() { return Err(excluded()); }
        pins.push(handle);
    }
    Ok(pins)
}

type Emit<'a> = dyn FnMut(&Path, &Metadata) -> io::Result<()> + 'a;

struct Scan<'a> {
    policy: &'a dyn Authority,
    emit: Option<&'a mut Emit<'a>>,
    python_compatible: bool,
    check: &'a mut dyn FnMut() -> io::Result<()>,
    batch: Batch,
    path_bytes: usize,
    visited: usize,
    recorded: usize,
}

impl Scan<'_> {
    fn record(&mut self, path: PathBuf, info: &Metadata) -> io::Result<()> {
        self.recorded += 1;
        self.path_bytes += path.as_os_str().len();
        if self.recorded > 500_000 || self.path_bytes > 64 * 1024 * 1024 { return Err(limit()); }
        if let Some(emit) = &mut self.emit {
            return emit(&path, info);
        }
        let modified = match info.modified()?.duration_since(UNIX_EPOCH) {
            Ok(elapsed) => elapsed.as_secs_f64(),
            Err(before) => -before.duration().as_secs_f64(),
        };
        let directory = info.is_dir();
        self.batch.entries.insert(path, Entry { kind: if directory { "folder" } else { "file" },
            size: (!directory).then_some(info.len()), mtime: modified, filetime: info.last_write_time() });
        Ok(())
    }

    fn walk(&mut self, path: &Path, pinned: File, info: &Metadata) -> io::Result<()> {
        // Each ancestor's handle denies write/delete sharing until all children have been visited.
        let mut stack: Vec<(ReadDir, File)> = vec![(fs::read_dir(path)?, pinned)];
        self.record(path.to_owned(), info)?;
        while !stack.is_empty() {
            self.visited += 1;
            if self.visited > 2_000_000 || stack.len() > 256 { return Err(limit()); }
            if self.visited % 32 == 1 { (self.check)()?; }
            let child = match stack.last_mut().unwrap().0.next() {
                Some(Ok(entry)) => entry,
                Some(Err(_)) => { self.batch.inaccessible += 1; continue; }
                None => { stack.pop(); continue; }
            };
            let path = child.path();
            if self.python_compatible && !path.file_name().and_then(OsStr::to_str)
                .is_some_and(|name| name.is_ascii() && valid_name(name)) {
                return Err(invalid());
            }
            // DirEntry::metadata on Windows uses the no-follow directory entry metadata.
            let info = match child.metadata() {
                Ok(info) => info,
                Err(_) => { self.batch.inaccessible += 1; continue; }
            };
            if !self.policy.permit(&path, info.file_attributes(), info.is_dir())? {
                self.batch.skipped += 1;
            } else if info.is_dir() {
                match pin(&path, self.policy, true) {
                    Ok((file, info)) if info.is_dir() => match fs::read_dir(&path) {
                        Ok(children) => { self.record(path, &info)?; stack.push((children, file)); }
                        Err(_) => self.batch.inaccessible += 1,
                    },
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => return Err(e),
                    _ => self.batch.inaccessible += 1,
                }
            } else if info.is_file() {
                self.record(path, &info)?;
            }
        }
        Ok(())
    }

    fn changed(&mut self, path: &Path) -> io::Result<()> {
        let parent = path.parent().ok_or_else(invalid)?;
        let pins = directory_chain(parent, self.policy)?;
        self.record(parent.to_owned(), &pins.last().ok_or_else(invalid)?.metadata()?)?;
        match pin(path, self.policy, false) {
            Ok((file, info)) if info.is_dir() => self.walk(path, file, &info),
            Ok((_file, info)) if info.is_file() => self.record(path.to_owned(), &info),
            Ok(_) => Ok(()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
            Err(e) if e.kind() == io::ErrorKind::PermissionDenied => { self.batch.skipped += 1; Ok(()) }
            Err(e) => Err(e),
        }
    }
}

fn empty_batch(root: &Path) -> Batch {
    Batch { version: 1, root: root.to_owned(), replace: Vec::new(), entries: BTreeMap::new(),
            skipped: 0, inaccessible: 0 }
}

pub(super) fn full(root: &Path, policy: &dyn Authority, check: &mut dyn FnMut() -> io::Result<()>,
                   emit: &mut Emit<'_>) -> io::Result<usize> {
    local_drive(root)?;
    let mut pins = directory_chain(root, policy)?;
    let handle = pins.pop().ok_or_else(invalid)?;
    let info = handle.metadata()?;
    let mut scanner = Scan { policy, emit: Some(emit), python_compatible: false, check,
        path_bytes: 0, visited: 0, recorded: 0, batch: empty_batch(root) };
    scanner.walk(root, handle, &info)?;
    if scanner.batch.inaccessible != 0 {
        return Err(io::Error::other("incomplete scan"));
    }
    Ok(scanner.batch.skipped)
}

pub(super) fn scan(m: &Manifest, check: &mut dyn FnMut() -> io::Result<()>) -> io::Result<Batch> {
    if m.python_compatible && (!m.root.is_ascii() || !m.data_dir.is_ascii() || m.changed.is_some()
        || !m.excluded_paths.is_empty() || !m.excluded_dir_names.is_empty()) {
        return Err(invalid());
    }
    let root = absolute(&m.root)?;
    local_drive(&root)?;
    let policy = Policy::new(m)?;
    let mut pins = directory_chain(&root, &policy)?;
    let mut scanner = Scan { policy: &policy, python_compatible: m.python_compatible, check,
        emit: None, path_bytes: 0, visited: 0, recorded: 0, batch: empty_batch(&root) };
    if let Some(changes) = &m.changed {
        if changes.is_empty() || changes.len() > 256 { return Err(invalid()); }
        let mut paths = Vec::new();
        for change in changes { paths.push(root.join(relative(change)?)); }
        paths.sort();
        for path in paths {
            if scanner.batch.replace.iter().any(|ancestor| path.starts_with(ancestor)) { continue; }
            (scanner.check)()?;
            scanner.changed(&path)?;
            scanner.batch.replace.push(path);
        }
    } else {
        let handle = pins.pop().ok_or_else(invalid)?;
        let info = handle.metadata()?;
        scanner.walk(&root, handle, &info)?;
        scanner.batch.replace.push(root);
    }
    Ok(scanner.batch)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_nonlocal_syntax_before_any_open() {
        for path in [r"\\server\share", r"\\?\C:\safe", r"\\.\C:", r"C:relative",
            r"C:\first\..\second", r"C:\file:stream", r"C:\aux.txt", r"C:\COM¹.txt", r"C:\bad."] {
            assert!(absolute(path).is_err(), "{path}");
        }
        for change in ["", "..", ".", r"\other", r"D:\other", r"folder\..\other", "ok/nul"] {
            assert!(relative(change).is_err(), "{change}");
        }
    }

    #[test]
    fn builtins_and_caller_denials_are_additive() {
        let request = Manifest { version: 1, root: r"C:\sample".into(), data_dir: r"C:\sample\data".into(),
            excluded_paths: vec![r"C:\sample\private.txt".into()], excluded_dir_names: vec!["secret".into()],
            changed: None, python_compatible: false };
        let policy = Policy::new(&request).unwrap();
        for name in ["node_modules", ".cache", ".git", ".private", "AppData", "$Recycle.Bin", "ſite-packages",
            "__pycache__", "Venv", "obj", r"bin\Debug", "SeCret", "DATA"] {
            assert!(!policy.allows(&Path::new(&request.root).join(name), 0, true), "{name}");
        }
        let ordinary = Path::new(r"C:\sample\ordinary.txt");
        assert!(policy.allows(ordinary, 0, false));
        assert!(!policy.allows(Path::new(r"C:\sample\PRIVATE.txt"), 0, false));
        for attr in [0x2, 0x4, REPARSE, 0x1000, 0x40000, 0x400000] {
            assert!(!policy.allows(ordinary, attr, false));
        }
    }

    #[test]
    fn revoked_grant_prevents_scan() {
        let request: Manifest = serde_json::from_str(r#"{"version":1,"root":"invalid","data_dir":"",
            "excluded_paths":[],"excluded_dir_names":[]}"#).unwrap();
        let err = crate::scan(&request, || Err(io::Error::new(io::ErrorKind::Interrupted, "cancelled"))).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::Interrupted);
    }
}
