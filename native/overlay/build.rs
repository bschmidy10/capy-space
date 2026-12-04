// webview2-com-sys 0.39.1 requests -ladvapi32 even on its dynamic-loader GNU path.
// The native gnullvm sysroot has no Advapi32 import library. LLD can read the
// export table directly from the system DLL. Expose that one file in the linker
// search path so system32 cannot shadow the sysroot CRT and unwind libraries.
fn main() {
    #[cfg(windows)]
    {
        let target = std::env::var("TARGET").unwrap();
        if target != std::env::var("HOST").unwrap() || !target.ends_with("-windows-gnullvm") { return; }
        // Keep the exact executable hash reproducible across clean release builds.
        println!("cargo:rustc-link-arg-bin=capy-overlay=--no-insert-timestamp");
        use std::{ffi::OsString, os::windows::ffi::OsStringExt, path::PathBuf};
        #[link(name = "kernel32")]
        extern "system" { fn GetSystemDirectoryW(buf: *mut u16, len: u32) -> u32; }
        let mut buf = vec![0; 32768];
        let n = unsafe { GetSystemDirectoryW(buf.as_mut_ptr(), buf.len() as u32) } as usize;
        assert!(n > 0 && n < buf.len(), "system directory unavailable");
        let dll = PathBuf::from(OsString::from_wide(&buf[..n])).join("advapi32.dll");
        let out = PathBuf::from(std::env::var_os("OUT_DIR").unwrap()).join("system-import");
        std::fs::create_dir_all(&out).unwrap();
        std::fs::copy(&dll, out.join("advapi32.dll")).expect("system Advapi32 import");
        println!("cargo:rerun-if-changed={}", dll.display());
        println!("cargo:rustc-link-search=native={}", out.display());
    }
}
