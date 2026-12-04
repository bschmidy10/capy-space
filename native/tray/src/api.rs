use serde_json::Value;use std::{
    fs::File, io::{self, Read, Write},
    net::{Ipv4Addr, SocketAddr, TcpStream},
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

fn invalid() -> io::Error {
    io::Error::other("invalid local service response")
}

pub fn port(root: &Path) -> io::Result<u16> {
    let file =
        match File::open(root.join("config.json")) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(18200),
            other => other?,
        };
    let cfg: Value = serde_json::from_reader(file.take(1024 * 1024))?;
    if !cfg.is_object() { return Err(invalid()); }
    match cfg.get("web_port") {
        None => Ok(18200),
        Some(v) =>
            v.as_u64().and_then(|p|
                            u16::try_from(p).ok()).filter(|&p|
                        p > 0).ok_or_else(invalid),
    }
}

#[derive(Clone)]
pub struct Api {
    pub root: PathBuf,
    port: u16,
    #[cfg(test)]
    published_port: bool,
    pub authority: crate::peer::Authority,
}
impl Api {
    pub fn new(root: PathBuf, port: u16) -> Self {
        Self { root, port, #[cfg(test)] published_port: false, authority: Default::default() }
    }

    #[cfg(test)]
    pub fn fixture(root: PathBuf) -> Self {
        Self { published_port: true, ..Self::new(root, 0) }
    }
    fn address(&self) -> io::Result<SocketAddr> {
        #[cfg(test)]
        if self.published_port {
            let port = match std::fs::read_to_string(self.root.join("socket-port")) {
                Err(e) if e.kind() == io::ErrorKind::NotFound => return Err(io::ErrorKind::ConnectionRefused.into()),
                other => other?,
            };
            let port = port.parse::<u16>().map_err(|_| invalid())?;
            return Ok(SocketAddr::from((Ipv4Addr::LOCALHOST, port)));
        }
        Ok(SocketAddr::from((Ipv4Addr::LOCALHOST, self.port)))
    }

    pub fn existing_service(&self) -> io::Result<bool> {
        match self.address().and_then(|addr| TcpStream::connect_timeout(&addr, Duration::from_secs(5))) {
            Err(e) if e.kind() == io::ErrorKind::ConnectionRefused => Ok(false),
            Err(e) => Err(e),
            Ok(stream) => {
                crate::peer::incumbent(&stream, &self.root.join("bin/capy-hub.exe"))?;
                Ok(true)
            }
        }
    }

    pub fn request(&self, path: &str, body: Option<&Value>)
        -> io::Result<Value> {
        let addr = self.address()?;
        let timeout = Duration::from_secs(5);
        let end = Instant::now() + timeout;
        let mut stream = TcpStream::connect_timeout(&addr, timeout)?;
        stream.set_write_timeout(Some(timeout))?;
        {
            let peer = self.authority.verify(&stream)?;
            let mut token = String::new();
            File::open(self.root.join("data/token.txt"))?.take(4097).read_to_string(&mut token)?;
            let token = token.trim();
            if token.is_empty() || token.len() > 4096 || !token.bytes().all(|b| b.is_ascii_graphic()) {
                return Err(io::Error::other("invalid local credential"));
            }
            let method = if body.is_some() { "POST" } else { "GET" };
            let data = body.map(Value::to_string).unwrap_or_default();
            peer.recheck()?;
            write!(&stream, "{method} {path} HTTP/1.0\r\nHost: {addr}\r\nConnection: close\r\n\
                X-MyRecall: 1\r\nX-MyRecall-Token: {token}\r\nContent-Type: application/json\r\n\
                Content-Length: {}\r\n\r\n{data}", data.len())?;
        }
        let mut bytes = Vec::new();
        let mut block = [0; 8192];
        loop {
            let left =
                end.checked_duration_since(Instant::now()).ok_or(io::ErrorKind::TimedOut)?;
            stream.set_read_timeout(Some(left.max(Duration::from_millis(1))))?;
            let n = stream.read(&mut block)?;
            if n == 0 { break; }
            if bytes.len() + n > 1024 * 1024 { return Err(invalid()); }
            bytes.extend_from_slice(&block[..n]);
        }
        let split =
            bytes.windows(4).position(|w|
                            w == b"\r\n\r\n").ok_or_else(invalid)?;
        let headers =
            std::str::from_utf8(&bytes[..split]).map_err(|_| invalid())?;
        let code =
            headers.lines().next().and_then(|s|
                        s.split_whitespace().nth(1)).and_then(|s|
                    s.parse::<u16>().ok());
        if !matches!(code,Some(200..=299)) { return Err(invalid()); }
        let payload = &bytes[split + 4..];
        for line in headers.lines().skip(1) {
            if let Some((key, value)) = line.split_once(':') {
                if key.eq_ignore_ascii_case("content-length") &&
                        value.trim().parse::<usize>().ok() != Some(payload.len()) {
                    return Err(invalid());
                }
            }
        }
        if payload.is_empty() { return Ok(serde_json::json!({})); }
        Ok(serde_json::from_slice(payload)?)
    }
}

pub fn helper(port: u16, command: &str) -> io::Result<()> {
    let t = Duration::from_secs(2);
    let mut stream =
        TcpStream::connect_timeout(&SocketAddr::from((Ipv4Addr::LOCALHOST,
                            port)), t)?;
    stream.set_write_timeout(Some(t))?;
    writeln!(stream,"{command}")
}
