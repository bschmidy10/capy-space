use std::{
    ffi::{OsStr, OsString},
    io, mem::{size_of, zeroed},
    os::windows::{
        ffi::OsStrExt, io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::Path, ptr::null, time::Duration,
};
use windows_sys::Win32::{
    Foundation::{WAIT_OBJECT_0, WAIT_TIMEOUT},
    System::{JobObjects::*, Threading::*},
};

fn wide(value: &OsStr) -> Vec<u16> {
    value.encode_wide().chain(Some(0)).collect()
}

pub struct ChildJob {
    process: OwnedHandle,
    job: OwnedHandle,
}
impl Drop for ChildJob {
    fn drop(&mut self) {
        // A process can exit before its descendants release service ports or the
        // working directory. Drain this job before a replacement can be started.
        let job = self.job.as_raw_handle();
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        let mut terminated = false;
        loop {
            let mut accounting: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = unsafe { zeroed() };
            let ok = unsafe {
                QueryInformationJobObject(job, JobObjectBasicAccountingInformation,
                    (&mut accounting as *mut JOBOBJECT_BASIC_ACCOUNTING_INFORMATION).cast(),
                    size_of::<JOBOBJECT_BASIC_ACCOUNTING_INFORMATION>() as u32, std::ptr::null_mut())
            };
            if ok == 0 || accounting.ActiveProcesses == 0 || std::time::Instant::now() >= deadline {
                break;
            }
            if !terminated {
                unsafe { TerminateJobObject(job, 1); }
                terminated = true;
            }
            std::thread::sleep(Duration::from_millis(15));
        }
    }
}

impl ChildJob {
    pub fn spawn(exe: &Path, script: &Path, cwd: &Path) -> io::Result<Self> {
        // Only fixed full paths are accepted. Windows filenames cannot contain quotes.
        let mut cmd = OsString::from("\"");
        cmd.push(exe);
        cmd.push("\" \"");
        cmd.push(script);
        cmd.push("\"");
        unsafe {
            let job = CreateJobObjectW(null(), null());
            if job.is_null() { return Err(io::Error::last_os_error()); }
            let job = OwnedHandle::from_raw_handle(job);
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
            info.BasicLimitInformation.LimitFlags =
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            if SetInformationJobObject(job.as_raw_handle(),
                        JobObjectExtendedLimitInformation,
                        (&info as
                                    *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                        size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32) ==
                    0 {
                return Err(io::Error::last_os_error());
            }
            let mut si: STARTUPINFOW = zeroed();
            si.cb = size_of::<STARTUPINFOW>() as u32;
            let mut pi: PROCESS_INFORMATION = zeroed();
            if CreateProcessW(wide(exe.as_os_str()).as_ptr(),
                        wide(&cmd).as_mut_ptr(), null(), null(), 0,
                        CREATE_SUSPENDED | CREATE_NO_WINDOW, null(),
                        wide(cwd.as_os_str()).as_ptr(), &si, &mut pi) == 0 {
                return Err(io::Error::last_os_error());
            }
            let process = OwnedHandle::from_raw_handle(pi.hProcess);
            let thread = OwnedHandle::from_raw_handle(pi.hThread);
            if AssignProcessToJobObject(job.as_raw_handle(),
                        process.as_raw_handle()) == 0 {
                let error = io::Error::last_os_error();
                TerminateProcess(process.as_raw_handle(), 1);
                return Err(error);
            }
            if ResumeThread(thread.as_raw_handle()) == u32::MAX {
                return Err(io::Error::last_os_error());
            }
            Ok(Self { process, job })
        }
    }
    pub fn pin_handles(&self) -> io::Result<(OwnedHandle, OwnedHandle)> {
        Ok((self.process.try_clone()?, self.job.try_clone()?))
    }
    pub fn wait(&self, wait: Duration) -> io::Result<Option<u32>> {
        unsafe {
            match WaitForSingleObject(self.process.as_raw_handle(),
                    wait.as_millis().min(u32::MAX as u128 - 1) as u32) {
                WAIT_OBJECT_0 => {
                    let mut code = 0;
                    if GetExitCodeProcess(self.process.as_raw_handle(),
                                &mut code) == 0 {
                        Err(io::Error::last_os_error())
                    } else { Ok(Some(code)) }
                }
                WAIT_TIMEOUT => Ok(None),
                _ => Err(io::Error::last_os_error()),
            }
        }
    }
    pub fn stop(&self, ask: impl FnOnce(), grace: Duration) {
        if matches!(self.wait(Duration::ZERO),Ok(None)) {
            ask();
            if !matches!(self.wait(grace),Ok(Some(_))) {
                unsafe { TerminateJobObject(self.job.as_raw_handle(), 1); }
                let _ = self.wait(Duration::from_secs(2));
            }
        }
    }
}
