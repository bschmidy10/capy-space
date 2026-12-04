use capy_hub::{router, Session};
use std::{env, io::{self, BufRead, Read, Write}, net::{Ipv4Addr, SocketAddr}};
use tokio::{net::{TcpListener, TcpSocket}, sync::watch};

fn listen(port: u16) -> io::Result<TcpListener> {
    let socket = TcpSocket::new_v4()?;
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawSocket;
        use windows_sys::Win32::Networking::WinSock::{setsockopt, WSAGetLastError, SOL_SOCKET, SO_EXCLUSIVEADDRUSE};
        let enabled = 1i32.to_ne_bytes();
        if unsafe { setsockopt(socket.as_raw_socket() as usize, SOL_SOCKET, SO_EXCLUSIVEADDRUSE,
                enabled.as_ptr(), enabled.len() as i32) } != 0 {
            return Err(io::Error::from_raw_os_error(unsafe { WSAGetLastError() }));
        }
    }
    socket.bind(SocketAddr::from((Ipv4Addr::LOCALHOST, port)))?;
    socket.listen(128)
}

fn sandbox_token() -> io::Result<String> {
    let mut line = String::new();
    io::stdin().lock().take(131).read_line(&mut line)?;
    Ok(line.trim_end_matches(['\r','\n']).to_owned())
}

async fn run(listener: TcpListener, session: Session, mut stop: watch::Receiver<bool>) -> io::Result<()> {
    let port = listener.local_addr()?.port();
    println!("{{\"port\":{port}}}");
    io::stdout().flush()?;
    axum::serve(listener, router(session))
        .with_graceful_shutdown(async move { let _ = stop.wait_for(|value| *value).await; })
        .await
}

#[tokio::main(flavor="multi_thread", worker_threads=2)]
async fn main() -> io::Result<()> {
    let args: Vec<String> = env::args().skip(1).collect();
    let (stop, receiver) = watch::channel(false);
    #[cfg(windows)]
    if args.as_slice() == ["--installed"] {
        let profile = capy_hub::installed::BootProfile::from_executable(&env::current_exe()?)?;
        // Obtain the existing installation's configured port before touching its session broker.
        let listener = listen(profile.port())?;
        let (token, installed) = profile.activate()?;
        let session = Session::new(listener.local_addr()?.port(), token, stop)
            .ok_or_else(|| io::Error::other("Invalid installation token."))?
            .with_installation(installed);
        return run(listener, session, receiver).await;
    }
    let port = match args.as_slice() {
        [flag, value] if flag == "--port" => value.parse::<u16>().ok(),
        [] => Some(0),
        _ => None,
    }.ok_or_else(||io::Error::other("Usage: capy-hub --installed or capy-hub [--port PORT] with a session token on stdin."))?;
    let token = sandbox_token()?;
    let listener = listen(port)?;
    let session = Session::new(listener.local_addr()?.port(), token, stop)
        .ok_or_else(|| io::Error::other("A URL-safe session token is required on stdin."))?;
    run(listener, session, receiver).await
}
