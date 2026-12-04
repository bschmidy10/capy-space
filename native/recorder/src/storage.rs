use crate::{policy::Subject, raster::Raster, Authority, Result, Skip};
use capy_db::{Connection, Step};
use capy_history::store::{AccessError, LocalPathPin};
use capy_storage::dpapi::Profile;
use std::{
    fs::{self, File, OpenOptions},
    io::{ErrorKind, Write},
    os::windows::{fs::OpenOptionsExt, io::AsRawHandle},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};
use windows_sys::Win32::{
    Foundation::{FILETIME, SYSTEMTIME},
    Storage::FileSystem::{
        FileDispositionInfo, SetFileInformationByHandle, FILE_DISPOSITION_INFO,
    },
    System::Time::{FileTimeToSystemTime, SystemTimeToTzSpecificLocalTime},
};

impl From<capy_db::Error> for Skip {
    fn from(_: capy_db::Error) -> Self { Self::Storage }
}

pub struct Writer {
    data: PathBuf,
}
impl Writer {
    /// Host-selected, already initialized data directory (never from an HTTP path).
    pub fn new(data: PathBuf) -> Self { Self { data } }

    pub(crate) fn save(&self, host: &impl Authority,
        check: &impl Fn() -> Result<()>, subject: &Subject, text: &str,
        full: &Raster, image: &[u8], thumb: &[u8]) -> Result<i64> {
        check()?;
        let sealed =
            Profile::History.protect(image).map_err(|_| Skip::Storage)?;
        check()?;
        let small =
            Profile::History.protect(thumb).map_err(|_| Skip::Storage)?;
        check()?;
        let main =
            LocalPathPin::open(&self.data.join("myrecall.db"),
                        false).map_err(|_| Skip::Storage)?;
        let mut sidecars = Vec::new();
        for suffix in ["-wal", "-shm", "-journal"] {
            match LocalPathPin::open(&self.data.join(format!("myrecall.db{suffix}")),
                    false) {
                Ok(pin) => sidecars.push(pin),
                Err(AccessError::Missing) => (),
                Err(_) => return Err(Skip::Storage),
            }
        }
        let frames = directory(&self.data.join("frames"))?;
        let mut db = Connection::open(main.path(), false)?;
        // Keep an unpublished OCR/FTS change out of temporary files and WAL spills.
        db.execute_batch("PRAGMA temp_store=MEMORY; PRAGMA cache_spill=OFF")?;
        let tx = db.begin_immediate()?;
        check()?;
        let (ts, millis, day) = stamp()?;
        let folder = directory(&frames.path().join(&day))?;
        let rel = format!("{day}/{millis}");
        let mut big =
            NewImage::write(&folder.path().join(format!("{millis}.bin")),
                    &sealed)?;
        check()?;
        let mut preview =
            NewImage::write(&folder.path().join(format!("{millis}_t.bin")),
                    &small)?;
        check()?;
        host.with_commit_fence(|| {
            check()?;
            let mut insert = tx.prepare(
                "INSERT INTO frames(ts,app,title,path,width,height,text) VALUES (?,?,?,?,?,?,?)"
            )?;
            insert.bind_f64(1, ts)?;
            insert.bind_text(2, &subject.app)?;
            insert.bind_text(3, &subject.title)?;
            insert.bind_text(4, &rel)?;
            insert.bind_i64(5, i64::from(full.width()))?;
            insert.bind_i64(6, i64::from(full.height()))?;
            insert.bind_text(7, text)?;
            if insert.step()? != Step::Done || tx.changes() != 1 {
                return Err(Skip::Storage);
            }
            drop(insert);
            let id = tx.last_insert_rowid();
            check()?;

            // Until here a terminated writer loses both new files on handle close.
            // Make the images durable before publishing their database reference.
            big.delete_on_close(false)?;
            preview.delete_on_close(false)?;
            tx.commit()?;
            big.keep = true;
            preview.keep = true;
            drop(big);
            drop(preview);
            Ok(id)
        })
    }
}

fn directory(path: &Path) -> Result<LocalPathPin> {
    match fs::create_dir(path) {
        Ok(()) => (),
        Err(e) if e.kind() == ErrorKind::AlreadyExists => (),
        Err(_) => return Err(Skip::Storage),
    }
    LocalPathPin::open(path, true).map_err(|_| Skip::Storage)
}

fn stamp() -> Result<(f64, u128, String)> {
    let elapsed =
        SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|
                    Skip::Storage)?;
    let millis = elapsed.as_millis();
    let file_ticks =
        u64::try_from(elapsed.as_nanos() /
                                100).ok().and_then(|n|
                        n.checked_add(116444736000000000)).ok_or(Skip::Storage)?;
    let ft = FILETIME {
            dwLowDateTime: file_ticks as u32,
            dwHighDateTime: (file_ticks >> 32) as u32,
        };
    let mut utc = SYSTEMTIME::default();
    let mut local = SYSTEMTIME::default();
    unsafe {
        if FileTimeToSystemTime(&ft, &mut utc) == 0 ||
                SystemTimeToTzSpecificLocalTime(std::ptr::null(), &utc,
                        &mut local) == 0 {
            return Err(Skip::Storage);
        }
    }
    Ok((elapsed.as_secs_f64(), millis,
            format!("{:04}-{:02}-{:02}",local.wYear,local.wMonth,local.wDay)))
}

// Use CREATE_NEW and hold the exact handle until commit. Rollback deletes by
// handle, so a pre-existing file or a different path occupant is never removed.
struct NewImage {
    file: File,
    keep: bool,
}
impl NewImage {
    fn write(path: &Path, bytes: &[u8]) -> Result<Self> {
        let file =
            OpenOptions::new().write(true).create_new(true).share_mode(0).access_mode(0x40000000
                                |
                                0x10000).open(path).map_err(|e|
                        if e.kind() == ErrorKind::AlreadyExists {
                            Skip::Collision
                        } else { Skip::Storage })?;
        let mut image = Self { file, keep: false };
        image.delete_on_close(true)?;
        image.file.write_all(bytes).and_then(|()|
                        image.file.sync_all()).map_err(|_| Skip::Storage)?;
        Ok(image)
    }
    fn delete_on_close(&mut self, delete: bool) -> Result<()> {
        let disposition = FILE_DISPOSITION_INFO { DeleteFile: delete };
        let ok = unsafe {
                SetFileInformationByHandle(self.file.as_raw_handle(),
                    FileDispositionInfo,
                    (&disposition as *const FILE_DISPOSITION_INFO).cast(),
                    std::mem::size_of_val(&disposition) as u32)
            };
        if ok == 0 { Err(Skip::Storage) } else { Ok(()) }
    }
}
impl Drop for NewImage {
    fn drop(&mut self) {
        if !self.keep { let _ = self.delete_on_close(true); }
    }
}
