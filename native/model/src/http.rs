//! Minimal HTTP/1.x response framing for two fixed paths on numeric IPv4 loopback.
use std::io::{self, BufRead, BufReader, ErrorKind, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::{Duration, Instant};

const POLL: Duration = Duration::from_millis(100);
const HEADERS: usize = 16 * 1024;
const MAX_CHUNKS: usize = 32_768;

pub(crate) fn invalid(message: &'static str) -> io::Error {
    io::Error::new(ErrorKind::InvalidData, message)
}

pub(crate) struct Guard<'a> {
    pub deadline: Instant,
    pub cancelled: &'a dyn Fn() -> bool,
    pub authorize: &'a dyn Fn() -> io::Result<()>,
}

impl Guard<'_> {
    pub fn check(&self) -> io::Result<()> {
        if (self.cancelled)() {
            return Err(io::Error::new(ErrorKind::ConnectionAborted, "inference cancelled"));
        }
        if Instant::now() >= self.deadline {
            return Err(io::Error::new(ErrorKind::TimedOut, "inference deadline expired"));
        }
        (self.authorize)()
    }
}

struct Socket<'a> {
    stream: TcpStream,
    guard: &'a Guard<'a>,
}

fn retry(error: &io::Error) -> bool {
    matches!(error.kind(), ErrorKind::TimedOut | ErrorKind::WouldBlock | ErrorKind::Interrupted)
}

impl Read for Socket<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        loop {
            self.guard.check()?;
            match self.stream.read(buf) {
                Err(err) if retry(&err) => continue,
                result => return result,
            }
        }
    }
}

impl Socket<'_> {
    fn send(&mut self, mut bytes: &[u8]) -> io::Result<()> {
        while !bytes.is_empty() {
            self.guard.check()?;
            match self.stream.write(&bytes[..bytes.len().min(8192)]) {
                Ok(0) => return Err(io::Error::new(ErrorKind::WriteZero, "closed model connection")),
                Ok(n) => bytes = &bytes[n..],
                Err(err) if retry(&err) => continue,
                Err(err) => return Err(err),
            }
        }
        Ok(())
    }
}

fn line(r: &mut impl BufRead, budget: &mut usize) -> io::Result<Vec<u8>> {
    // take() bounds allocation even for an unterminated line.
    let mut buf = Vec::new();
    let cap = (*budget).min(8192);
    r.take(cap as u64).read_until(b'\n', &mut buf)?;
    if !buf.ends_with(b"\r\n") {
        return Err(invalid("incomplete or oversized HTTP line"));
    }
    *budget -= buf.len();
    buf.truncate(buf.len() - 2);
    Ok(buf)
}

enum Framing {
    Length(usize),
    Chunked,
    Close,
}

fn headers(r: &mut impl BufRead, mime: &str, limit: usize) -> io::Result<Framing> {
    let mut budget = HEADERS;
    let status = line(r, &mut budget)?;
    let mut fields = status.split(|b| *b == b' ');
    if !matches!(fields.next(), Some(b"HTTP/1.0" | b"HTTP/1.1")) {
        return Err(invalid("invalid local model HTTP response"));
    }
    let code = fields.next();
    if code == Some(b"400") {return Err(io::Error::new(ErrorKind::InvalidInput,"local engine declined request"));}
    if code != Some(b"200") {
        return Err(invalid("model endpoint did not return HTTP 200"));
    }
    let mut length = None;
    let mut chunked = false;
    let mut content_type = false;
    for _ in 0..64 {
        let raw = line(r, &mut budget)?;
        if raw.is_empty() {
            if !content_type || (length.is_some() && chunked) {
                return Err(invalid("unexpected model response framing or media type"));
            }
            return Ok(if chunked { Framing::Chunked } else if let Some(n) = length {
                Framing::Length(n)
            } else { Framing::Close });
        }
        let field = std::str::from_utf8(&raw).map_err(|_| invalid("invalid model header"))?;
        let (name, value) = field.split_once(':').ok_or_else(|| invalid("invalid model header"))?;
        if name.is_empty() || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_~".contains(&b)) {
            return Err(invalid("invalid model header name"));
        }
        let value = value.trim_matches([' ', '\t']);
        if name.eq_ignore_ascii_case("Content-Length") {
            if length.is_some() || value.is_empty() || !value.bytes().all(|b| b.is_ascii_digit()) {
                return Err(invalid("ambiguous response length"));
            }
            let n = value.parse::<usize>().map_err(|_| invalid("invalid response length"))?;
            if n > limit { return Err(invalid("model response too large")); }
            length = Some(n);
        } else if name.eq_ignore_ascii_case("Transfer-Encoding") {
            if chunked || !value.eq_ignore_ascii_case("chunked") {
                return Err(invalid("unsupported transfer encoding"));
            }
            chunked = true;
        } else if name.eq_ignore_ascii_case("Content-Type") {
            if content_type || !value.split(';').next().unwrap_or("").trim().eq_ignore_ascii_case(mime) {
                return Err(invalid("unexpected model response media type"));
            }
            content_type = true;
        } else if name.eq_ignore_ascii_case("Content-Encoding") && !value.eq_ignore_ascii_case("identity") {
            return Err(invalid("unsupported content encoding"));
        }
    }
    Err(invalid("too many model response headers"))
}

pub(crate) enum Route<'a> {
    Models,
    Chat(&'a [u8]),
    Completion(&'a [u8]),
}

// feed returns true at the application's end marker. Length/chunked bodies still
// validate their declared ending. A close-delimited SSE stream may remain open.
pub(crate) fn request(
    port: u16, route: Route<'_>, guard: &Guard<'_>, verify_peer: impl FnOnce(&TcpStream) -> io::Result<()>,
    mut feed: impl FnMut(&[u8]) -> io::Result<bool>,
) -> io::Result<()> {
    guard.check()?;
    let (method, path, body, mime, limit): (_, _, &[u8], _, usize) = match route {
        Route::Models => ("GET", "/v1/models", &[], "application/json", 65_536),
        Route::Chat(data) => ("POST", "/v1/chat/completions", data, "text/event-stream", 1_048_576),
        Route::Completion(data) => ("POST", "/v1/chat/completions", data, "application/json", 2_000_000),
    };
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let stream = TcpStream::connect_timeout(&address, Duration::from_millis(500))?;
    verify_peer(&stream)?;
    guard.check()?;
    stream.set_read_timeout(Some(POLL))?;
    stream.set_write_timeout(Some(POLL))?;
    let mut socket = Socket { stream, guard };
    let head = format!("{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: {mime}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
    socket.send(head.as_bytes())?;
    socket.send(body)?;
    let mut r = BufReader::new(socket);
    let framing = headers(&mut r, mime, limit)?;
    let mut buf = [0; 8192];
    let mut total = 0;
    let mut done = false;
    let mut read_bytes = |r: &mut BufReader<Socket<'_>>, size: usize| -> io::Result<()> {
        if size > limit - total { return Err(invalid("model response too large")); }
        let mut left = size;
        while left > 0 {
            guard.check()?;
            let want = left.min(buf.len());
            let n = r.read(&mut buf[..want])?;
            if n == 0 { return Err(invalid("truncated model response")); }
            if !done { done = feed(&buf[..n])?; }
            left -= n;
            total += n;
        }
        Ok(())
    };
    match framing {
        Framing::Length(n) => read_bytes(&mut r, n),
        Framing::Chunked => {
            let mut framing_budget = 256 * 1024;
            for _ in 0..MAX_CHUNKS {
                guard.check()?;
                let chunk = line(&mut r, &mut framing_budget)?;
                let digits = chunk.split(|&b| b == b';').next().unwrap_or_default();
                if digits.is_empty() || digits.len() > 16 || !digits.iter().all(u8::is_ascii_hexdigit) {
                    return Err(invalid("invalid HTTP chunk length"));
                }
                let size = usize::from_str_radix(std::str::from_utf8(digits).unwrap(), 16)
                    .map_err(|_| invalid("invalid HTTP chunk length"))?;
                if size == 0 {
                    let mut budget = HEADERS;
                    for _ in 0..64 {
                        if line(&mut r, &mut budget)?.is_empty() { return Ok(()); }
                    }
                    return Err(invalid("too many HTTP trailers"));
                }
                read_bytes(&mut r, size)?;
                let mut end = [0; 2];
                r.read_exact(&mut end)?;
                if end != *b"\r\n" { return Err(invalid("invalid chunk terminator")); }
            }
            Err(invalid("too many HTTP chunks"))
        }
        Framing::Close => {
            loop {
                guard.check()?;
                let n = r.read(&mut buf)?;
                if n == 0 { return Ok(()); }
                total += n;
                if total > limit { return Err(invalid("model response too large")); }
                if feed(&buf[..n])? { return Ok(()); }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::thread;

    #[cfg(windows)]
    #[test]
    fn grant_revoked_after_peer_check_sends_no_header_or_body() {
        use std::cell::Cell;
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let peer = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
            let mut buf = [0; 1];
            assert_eq!(socket.read(&mut buf).unwrap(), 0);
        });
        let live = Cell::new(true);
        let authorize = || if live.get() { Ok(()) } else {
            Err(io::Error::new(ErrorKind::PermissionDenied, "expired synthetic grant"))
        };
        let guard = Guard { deadline: Instant::now() + Duration::from_secs(2),
                            cancelled: &|| false, authorize: &authorize };
        let result = request(port, Route::Chat(b"synthetic body"), &guard, |connected| {
            let (pid, _) = capy_runtime::peer_identity(connected)?;
            assert_eq!(pid, std::process::id());
            live.set(false);
            Ok(())
        }, |_| panic!("unexpected body"));
        assert_eq!(result.unwrap_err().kind(), ErrorKind::PermissionDenied);
        peer.join().unwrap();
    }

    #[test]
    fn absolute_deadline_also_limits_a_trickling_peer() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let worker = thread::spawn(move || {
            let (mut peer, _) = listener.accept().unwrap();
            peer.set_write_timeout(Some(Duration::from_secs(1))).unwrap();
            let _ = peer.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n");
            for _ in 0..30 {
                if peer.write_all(b" ").is_err() { break; }
                thread::sleep(Duration::from_millis(25));
            }
        });
        let start = Instant::now();
        let guard = Guard { deadline: start + Duration::from_millis(250), cancelled: &|| false, authorize: &|| Ok(()) };
        let failure = request(port, Route::Models, &guard, |_| Ok(()), |_| Ok(false)).unwrap_err();
        assert_eq!(failure.kind(), ErrorKind::TimedOut);
        worker.join().unwrap();
    }
}

