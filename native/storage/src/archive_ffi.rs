//! Synchronous calls on one private job's archive. File handles are duplicated, and
//! the duplicate shares the caller's stream position. Use unbuffered file objects.
use crate::backup::{ArchiveReader, ArchiveWriter, Counts, MAX_METADATA, MAX_SEALED_RECORD};
use std::{ffi::c_void, fs::File, io, os::windows::io::BorrowedHandle, panic::{catch_unwind, AssertUnwindSafe}, ptr, slice, str};

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Bytes {
    data: *const u8,
    len: usize,
}

impl Bytes {
    unsafe fn view<'a>(self, limit: usize) -> io::Result<&'a [u8]> {
        if self.len > limit || self.len > isize::MAX as usize || (self.len != 0 && self.data.is_null()) {
            return Err(io::Error::from(io::ErrorKind::InvalidInput));
        }
        Ok(if self.len == 0 { &[] } else { unsafe { slice::from_raw_parts(self.data, self.len) } })
    }
}

enum Stream {
    Reader { reader: ArchiveReader<File>, current: Vec<u8> },
    Writer(ArchiveWriter<File>),
}

pub struct Job(Stream);

fn status(run: impl FnOnce() -> io::Result<()>) -> u32 {
    match catch_unwind(AssertUnwindSafe(run)) {
        Ok(Ok(())) => 0,
        Ok(Err(e)) if matches!(e.kind(), io::ErrorKind::InvalidInput | io::ErrorKind::InvalidData | io::ErrorKind::UnexpectedEof) => 13,
        Ok(Err(e)) => e.raw_os_error().filter(|e| *e != 0).unwrap_or(31) as u32,
        Err(_) => 31,
    }
}

unsafe fn duplicate(raw: *mut c_void) -> io::Result<File> {
    if raw.is_null() || raw as isize == -1 {
        return Err(io::Error::from(io::ErrorKind::InvalidInput));
    }
    Ok(File::from(unsafe { BorrowedHandle::borrow_raw(raw) }.try_clone_to_owned()?))
}

fn utf8(bytes: &[u8]) -> io::Result<&str> {
    str::from_utf8(bytes).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))
}

/// # Safety
/// file is an open unbuffered writable Windows file handle; its position is exclusive to
/// the job. Inputs live for the call. out is writable and initially null.
#[no_mangle]
pub unsafe extern "C" fn capy_archive_writer_v1(file: *mut c_void, pw: Bytes, frames: u64, meetings: u64,
                                                out: *mut *mut Job) -> u32 {
    status(|| {
        if out.is_null() || !unsafe { *out }.is_null() { return Err(io::ErrorKind::InvalidInput.into()); }
        let file = unsafe { duplicate(file)? };
        let passphrase = utf8(unsafe { pw.view(u32::MAX as usize)? })?;
        let writer = ArchiveWriter::new(file, passphrase, Counts { snapshots: frames, meetings })?;
        unsafe { *out = Box::into_raw(Box::new(Job(Stream::Writer(writer)))) };
        Ok(())
    })
}

/// # Safety
/// file is immediately after the signature, length and supplied raw JSON header.
/// All other ownership and lifetime requirements are as for capy_archive_writer_v1.
#[no_mangle]
pub unsafe extern "C" fn capy_archive_reader_after_header_v1(file: *mut c_void, pw: Bytes, header: Bytes,
                                                out: *mut *mut Job) -> u32 {
    status(|| {
        if out.is_null() || !unsafe { *out }.is_null() { return Err(io::ErrorKind::InvalidInput.into()); }
        let file = unsafe { duplicate(file)? };
        let passphrase = utf8(unsafe { pw.view(u32::MAX as usize)? })?;
        let header = unsafe { header.view(65536)? };
        let reader = ArchiveReader::after_header(file, passphrase, header)?;
        unsafe { *out = Box::into_raw(Box::new(Job(Stream::Reader { reader, current: Vec::new() }))) };
        Ok(())
    })
}

/// # Safety
/// job is the exclusively owned writer handle. The metadata and blob array/slices
/// must remain readable until return. No input pointers are retained.
#[no_mangle]
pub unsafe extern "C" fn capy_archive_put_v1(job: *mut Job, metadata: Bytes, blobs: *const Bytes, count: usize) -> u32 {
    status(|| {
        let Some(Job(Stream::Writer(writer))) = (unsafe { job.as_mut() }) else { return Err(io::ErrorKind::InvalidInput.into()) };
        if count > 3 || (count != 0 && blobs.is_null()) { return Err(io::ErrorKind::InvalidInput.into()); }
        let meta = serde_json::from_slice(unsafe { metadata.view(MAX_METADATA)? })
            .map_err(|_| io::Error::from(io::ErrorKind::InvalidData))?;
        let entries = if count == 0 { &[] } else { unsafe { slice::from_raw_parts(blobs, count) } };
        let slices = entries.iter().map(|b| unsafe { b.view(MAX_SEALED_RECORD) }).collect::<io::Result<Vec<_>>>()?;
        writer.push(meta, &slices)
    })
}

/// # Safety
/// job is an exclusively owned reader. Output is borrowed until the next call or
/// close. A successful empty output certifies terminal record and exact EOF.
#[no_mangle]
pub unsafe extern "C" fn capy_archive_next_v1(job: *mut Job, out: *mut Bytes) -> u32 {
    status(|| {
        let Some(out) = (unsafe { out.as_mut() }) else { return Err(io::ErrorKind::InvalidInput.into()) };
        *out = Bytes { data: ptr::null(), len: 0 };
        let Some(Job(Stream::Reader {reader, current})) = (unsafe { job.as_mut() }) else { return Err(io::ErrorKind::InvalidInput.into()) };
        *current = Vec::new();
        if let Some(record) = reader.next_staged()? {
            *current = record;
            *out = Bytes { data: current.as_ptr(), len: current.len() };
        }
        Ok(())
    })
}

/// # Safety
/// Call on an exclusively owned writer. Closing on error never synthesizes a terminator.
#[no_mangle]
pub unsafe extern "C" fn capy_archive_finish_v1(job: *mut Job) -> u32 {
    status(|| {
        let Some(Job(Stream::Writer(writer))) = (unsafe { job.as_mut() }) else { return Err(io::ErrorKind::InvalidInput.into()) };
        writer.finish()
    })
}

/// # Safety
/// slot contains the original handle produced by this DLL, or null. No concurrent calls.
#[no_mangle]
pub unsafe extern "C" fn capy_archive_close_v1(slot: *mut *mut Job) {
    if !slot.is_null() {
        let job = unsafe { ptr::replace(slot, ptr::null_mut()) };
        if !job.is_null() { unsafe { drop(Box::from_raw(job)) }; }
    }
}

