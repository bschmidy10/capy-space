//! A fake independent hub for exercising the installed-image and argv pins.
//! Both accepted and refused preflights must send zero application bytes.
#![cfg_attr(windows, allow(dead_code))]
#[cfg(windows)] #[path="../src/api.rs"] mod api;
#[cfg(windows)] #[path="../src/job.rs"] mod job;
#[cfg(windows)] #[path="../src/peer.rs"] mod peer;

#[cfg(windows)]
fn run() -> std::io::Result<()> {
    use std::{env, fs, io::{self, Read}, net::TcpListener,
        process::{Command, Stdio}, thread, time::{Duration, Instant}};
    let exe = env::current_exe()?;
    if exe.file_name() == Some("capy-hub.exe".as_ref()) {
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        fs::write("pending", listener.local_addr()?.port().to_string())?;
        fs::rename("pending", "port")?;
        let (mut stream, _) = listener.accept()?;
        stream.set_read_timeout(Some(Duration::from_secs(5)))?;
        let mut one = [0u8; 1];
        assert_eq!(stream.read(&mut one)?, 0, "preflight sent application data");
        return Ok(());
    }
    for (dir, args, trusted) in [
        ("bin", vec!["--installed"], true),
        ("other", vec!["--installed"], false),
        ("bin", vec!["--port", "0"], false),
        ("bin", vec![], false),
    ] {
        let root = env::temp_dir().join(format!("capy-tray-incumbent-{}-{}", std::process::id(), args.len()));
        fs::create_dir(&root)?;
        let result = (|| -> io::Result<()> {
            fs::create_dir(root.join(dir))?;
            let fixture = root.join(dir).join("capy-hub.exe");
            fs::copy(&exe, &fixture)?;
            let mut child = Command::new(&fixture).args(&args).current_dir(&root)
                .stdin(Stdio::null()).stdout(Stdio::null()).spawn()?;
            let result = (|| -> io::Result<()> {
                let until = Instant::now() + Duration::from_secs(8);
                while !root.join("port").exists() {
                    if Instant::now() > until || child.try_wait()?.is_some() {
                        return Err(io::Error::other("independent fixture did not bind"));
                    }
                    thread::sleep(Duration::from_millis(10));
                }
                let port = fs::read_to_string(root.join("port"))?.parse().map_err(io::Error::other)?;
                let check = api::Api::new(root.clone(), port).existing_service();
                if trusted {
                    if !check? { return Err(io::Error::other("installed peer was missed")); }
                } else if check.err().map(|e| e.kind()) != Some(io::ErrorKind::PermissionDenied) {
                    return Err(io::Error::other("unexpected peer accepted"));
                }
                while child.try_wait()?.is_none() && Instant::now() < until {
                    thread::sleep(Duration::from_millis(10));
                }
                if !child.try_wait()?.is_some_and(|status| status.success()) {
                    return Err(io::Error::other("independent fixture did not see clean EOF"));
                }
                Ok(())
            })();
            let _ = child.kill();
            let _ = child.wait();
            result
        })();
        fs::remove_dir_all(&root)?;
        result?;
    }
    println!("Installed and three untrusted peer cases passed with zero HTTP bytes.");
    Ok(())
}

#[cfg(windows)]
fn main() -> std::io::Result<()> { run() }
#[cfg(not(windows))]
fn main() {}
