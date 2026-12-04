//! Explicit, shared-mode Windows audio input.
use std::{fmt, time::Duration};

mod convert;
#[cfg(windows)]
mod wasapi;
#[cfg(windows)]
mod diagnostic;

pub use convert::{Encoding, Format};
pub const OUTPUT_RATE: u32 = 16_000;
pub const BLOCK_FRAMES: usize = 1600;
const MAX_PACKET_BYTES: usize = 4 * 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source { Microphone, Loopback }

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error { Endpoint, Format, Packet, Stream }
impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Endpoint => "Audio endpoint unavailable",
            Self::Format => "Unsupported audio endpoint format",
            Self::Packet => "Invalid capture packet",
            Self::Stream => "Audio stream interrupted",
        })
    }
}
impl std::error::Error for Error {}

/// A missing payload means a silent packet, including a null WASAPI silent buffer.
pub struct Packet {
    pub frames: usize,
    pub data: Option<Vec<u8>>,
    pub position: Option<u64>,
    pub discontinuity: bool,
}

pub enum Wake { Ready, Idle(Duration) }

/// One session, owned and released on the caller's thread. Implementors stop on Drop.
pub trait PacketSource {
    fn format(&self) -> Format;
    fn next_packet(&mut self, active: &mut dyn FnMut() -> bool) -> Result<Option<Packet>, Error>;
    fn wait(&mut self, maximum: Duration) -> Result<Wake, Error>;
}

struct Output<'a, C, S> {
    active: &'a mut C,
    send: &'a mut S,
    data: Vec<i16>,
    discontinuity: bool,
}

impl<C: FnMut() -> bool, S: FnMut(&[i16], bool) -> bool> Output<'_, C, S> {
    fn flush(&mut self) -> bool {
        if self.data.is_empty() { return true; }
        if !(self.active)() || !(self.send)(&self.data, self.discontinuity) { return false; }
        self.data.clear();
        self.discontinuity = false;
        true
    }

    fn append(&mut self, sample: i16) -> bool {
        self.data.push(sample);
        self.data.len() < BLOCK_FRAMES || self.flush()
    }

    fn boundary(&mut self) -> bool {
        if !self.flush() { return false; }
        self.discontinuity = true;
        true
    }
}

/// Run a caller-initiated session. A false gate or sink stops this session and discards pending samples.
/// Each callback receives 1..=1600 mono PCM16 samples, plus a discontinuity marker for a new segment.
pub fn run_with<P: PacketSource>(
    source: Source, mut active: impl FnMut() -> bool, send: impl FnMut(&[i16], bool) -> bool,
    open: impl FnOnce(&mut dyn FnMut() -> bool) -> Result<Option<P>, Error>,
) -> Result<(), Error> {
    // Once this session loses authorization it cannot resume under a replacement opt-in.
    let mut revoked = false;
    let mut current = || {
        if !revoked { revoked = !active(); }
        !revoked
    };
    if !current() { return Ok(()); }
    let Some(mut stream) = open(&mut current)? else { return Ok(()) };
    let mut converter = convert::Converter::new(stream.format())?;
    let mut send = send;
    let mut output = Output { active: &mut current, send: &mut send,
                              data: Vec::with_capacity(BLOCK_FRAMES), discontinuity: false };
    let mut next_position = None;
    let mut idle = Duration::ZERO;
    let mut filled_idle = false;
    while (output.active)() {
        if let Some(packet) = stream.next_packet(output.active)? {
            if !(output.active)() { break; }
            let jump = next_position.zip(packet.position).is_some_and(|(a,b)| a != b);
            if packet.discontinuity || jump || filled_idle {
                if !output.boundary() { break; }
                converter.reset();
            }
            next_position = packet.position.and_then(|pos| pos.checked_add(packet.frames as u64));
            idle = Duration::ZERO;
            filled_idle = false;
            if !converter.packet(&packet, |s| output.append(s))? { break; }
            continue;
        }
        if !(output.active)() { break; }
        if let Wake::Idle(elapsed) = stream.wait(Duration::from_millis(50))? {
            if !(output.active)() { break; }
            if source == Source::Microphone { continue; }
            // A suspended machine must not replay a long backlog. A render endpoint can
            // deliver no packets at all when idle; keep the consumer clock moving in silence.
            if elapsed > Duration::from_millis(500) {
                if !output.boundary() { break; }
                idle = Duration::from_millis(100);
            } else {
                idle += elapsed;
            }
            while idle >= Duration::from_millis(100) {
                converter.reset();
                filled_idle = true;
                for _ in 0..BLOCK_FRAMES {
                    if !output.append(0) { return Ok(()); }
                }
                idle -= Duration::from_millis(100);
            }
        }
    }
    Ok(())
}

/// Call on the capture worker thread. Dropping the session releases its one default endpoint.
#[cfg(windows)]
pub fn capture(source: Source, active: impl FnMut() -> bool, send: impl FnMut(&[i16], bool) -> bool)
    -> Result<(), Error> {
    run_with(source, active, send, |gate| wasapi::Device::open(source, None, gate))
}

#[cfg(windows)]
mod ffi {
    use super::*;
    use std::{ffi::c_void, panic::catch_unwind};
    type Gate = extern "C" fn(*mut c_void) -> i32;
    type Sink = extern "C" fn(*mut c_void, *const i16, usize, i32) -> i32;

    /// Copy a bounded ASCII diagnostic for the last call on this thread. Length excludes NUL.
    #[no_mangle]
    pub unsafe extern "C" fn capy_audio_error_v1(output: *mut u8, capacity: usize) -> usize {
        let message = diagnostic::message();
        if output.is_null() || capacity <= message.len() { return 0; }
        unsafe {
            std::ptr::copy_nonoverlapping(message.as_ptr(), output, message.len());
            *output.add(message.len()) = 0;
        }
        message.len()
    }

    /// A selected microphone requires the exact PortAudio device index and its module's
    /// PaWasapi_GetIMMDevice export. Loopback uses the default eRender/eConsole device.
    /// ready is called only after Start succeeded and the gate still holds.
    #[no_mangle]
    pub extern "C" fn capy_audio_capture_v2(
        source: u32, index: i32, get: Option<wasapi::GetDevice>, user: *mut c_void,
        gate: Option<Gate>, ready: Option<Gate>, sink: Option<Sink>,
    ) -> i32 {
        diagnostic::clear();
        let (Some(gate), Some(ready), Some(sink)) = (gate, ready, sink) else { return -1 };
        let (source, selected) = match (source, get) {
            (0, Some(get)) if index >= 0 => (Source::Microphone, Some((index, get))),
            (1, None) if index == -1 => (Source::Loopback, None),
            _ => return -1,
        };
        match catch_unwind(|| run_with(source, || gate(user) == 1,
            |pcm, gap| sink(user, pcm.as_ptr(), pcm.len(), i32::from(gap)) == 1,
            |active| {
                let stream = wasapi::Device::open(source, selected, active)?;
                if stream.is_some() && active() && ready(user) == 1 { Ok(stream) } else { Ok(None) }
            })) {
            Ok(Ok(())) => 0,
            Ok(Err(Error::Endpoint)) => -2,
            Ok(Err(Error::Format)) => -3,
            _ => -4,
        }
    }

    /// Blocking ABI. Source 0 is the microphone and 1 is render loopback. Callbacks run
    /// on this thread. The samples are borrowed only for the duration of the sink call.
    #[no_mangle]
    pub extern "C" fn capy_audio_capture_v1(source: u32, user: *mut c_void, gate: Option<Gate>, sink: Option<Sink>) -> i32 {
        diagnostic::clear();
        let (Some(gate), Some(sink)) = (gate, sink) else { return -1 };
        let source = match source { 0 => Source::Microphone, 1 => Source::Loopback, _ => return -1 };
        match catch_unwind(|| capture(source, || gate(user) == 1,
            |pcm, gap| sink(user, pcm.as_ptr(), pcm.len(), i32::from(gap)) == 1)) {
            Ok(Ok(())) => 0,
            Ok(Err(Error::Endpoint)) => -2,
            Ok(Err(Error::Format)) => -3,
            _ => -4,
        }
    }
}
