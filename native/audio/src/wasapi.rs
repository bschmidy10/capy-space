use super::diagnostic::{at, fail, try_timer};
use super::{Encoding, Error, Format, Packet, PacketSource, Source, Wake};
use std::{ptr, time::{Duration, Instant}};
use windows::{
    core::{GUID, Interface, PCWSTR},
    Win32::{
        Foundation::{CloseHandle, HANDLE, RPC_E_CHANGED_MODE, WAIT_OBJECT_0, WAIT_TIMEOUT},
        Media::Audio::*,
        System::{
            Com::{CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED},
            Threading::{CreateEventW, WaitForSingleObject},
        },
    },
};

/// COM on the capture thread. `false` when the thread already had COM in another apartment
/// (RPC_E_CHANGED_MODE, e.g. a single-threaded apartment that PortAudio or the host set up): WASAPI
/// works there as well, and that initialization isn't ours to undo.
struct Apartment(bool);
impl Drop for Apartment {
    fn drop(&mut self) { if self.0 { unsafe { CoUninitialize() } } }
}
struct Event(HANDLE);
impl Drop for Event {
    fn drop(&mut self) { unsafe { let _ = CloseHandle(self.0); } }
}
struct Mix(*mut WAVEFORMATEX);
impl Drop for Mix {
    fn drop(&mut self) { unsafe { CoTaskMemFree(Some(self.0.cast())); } }
}

impl Mix {
    fn format(&self) -> Result<Format, Error> {
        if self.0.is_null() { return Err(Error::Format); }
        let wave = unsafe { ptr::read_unaligned(self.0) };
        let bits = wave.wBitsPerSample;
        let (tag, valid_bits) = if wave.wFormatTag == 0xfffe {
            if wave.cbSize < 22 { return Err(Error::Format); }
            let ext: WAVEFORMATEXTENSIBLE = unsafe { ptr::read_unaligned(self.0.cast()) };
            let subtype = ext.SubFormat;
            let pcm = GUID::from_u128(0x00000001_0000_0010_8000_00aa00389b71);
            let float = GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71);
            let tag = if subtype == pcm { 1 } else if subtype == float { 3 } else { return Err(Error::Format) };
            (tag, unsafe { ext.Samples.wValidBitsPerSample })
        } else {
            (wave.wFormatTag, bits)
        };
        let encoding = match (tag, bits) {
            (1, 8) => Encoding::U8, (1, 16) => Encoding::I16, (1, 24) => Encoding::I24,
            (1, 32) => Encoding::I32, (3, 32) => Encoding::F32, (3, 64) => Encoding::F64,
            _ => return Err(Error::Format),
        };
        let format = Format { rate: wave.nSamplesPerSec, channels: wave.nChannels, encoding, valid_bits };
        format.validate()?;
        if format.frame_bytes() != usize::from(wave.nBlockAlign)
            || wave.nAvgBytesPerSec != format.rate * u32::from(wave.nBlockAlign) {
            return Err(Error::Format);
        }
        Ok(format)
    }
}

pub(super) struct Device {
    capture: IAudioCaptureClient,
    client: IAudioClient,
    event: Option<Event>,
    format: Format,
    buffer_frames: u32,
    _apartment: Apartment,
}

pub(super) type GetDevice = unsafe extern "C" fn(i32, *mut *mut std::ffi::c_void) -> i32;

type Prepared = (IAudioCaptureClient, IAudioClient, Option<Event>, Format, u32);

impl Device {
    pub fn open(source: Source, selected: Option<(i32, GetDevice)>, active: &mut dyn FnMut() -> bool) -> Result<Option<Self>, Error> {
        if !active() { return Ok(None); }
        let joined = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        let apartment = if joined == RPC_E_CHANGED_MODE {
            Apartment(false)
        } else {
            at(joined.ok(), "CoInitializeEx", Error::Endpoint)?;
            Apartment(true)
        };
        unsafe {
            if !active() { return Ok(None); }
            let direction = match source { Source::Microphone => eCapture, Source::Loopback => eRender };
            let device = if let Some((index, get)) = selected {
                // PortAudio owns this IMMDevice. Retain a reference for this specific capture,
                // without reopening a default by role or guessing from its display name.
                let mut raw = ptr::null_mut();
                if source != Source::Microphone || index < 0 { return Err(Error::Endpoint); }
                let code = get(index, &mut raw);
                if code != 0 || raw.is_null() {
                    return Err(fail("PaWasapi_GetIMMDevice", "PortAudio", code, Error::Endpoint));
                }
                let device = IMMDevice::from_raw_borrowed(&raw).ok_or(Error::Endpoint)?.clone();
                let endpoint: IMMEndpoint = at(device.cast(), "IMMEndpoint", Error::Endpoint)?;
                if at(endpoint.GetDataFlow(), "GetDataFlow", Error::Endpoint)? != eCapture {
                    return Err(fail("Selected endpoint is not a microphone", "flow", 0, Error::Endpoint));
                }
                device
            } else {
                let devices: IMMDeviceEnumerator = at(CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_INPROC_SERVER), "MMDeviceEnumerator", Error::Endpoint)?;
                if !active() { return Ok(None); }
                at(devices.GetDefaultAudioEndpoint(direction, eConsole), "GetDefaultAudioEndpoint", Error::Endpoint)?
            };
            let result = Self::prepare(&device, source, true, active);
            let prepared = match result {
                Err(_) if try_timer() && active() => Self::prepare(&device, source, false, active)?,
                other => other?,
            };
            let Some((capture, client, event, format, buffer_frames)) = prepared else { return Ok(None) };
            if !active() { return Ok(None); }
            at(client.Start(), "Start", Error::Endpoint)?;
            Ok(Some(Self { capture, client, event, format, buffer_frames, _apartment: apartment }))
        }
    }

    fn prepare(device: &IMMDevice, source: Source, event_driven: bool, active: &mut dyn FnMut() -> bool)
        -> Result<Option<Prepared>, Error> {
        if !active() { return Ok(None); }
        unsafe {
            let client: IAudioClient = at(device.Activate(CLSCTX_INPROC_SERVER, None), "Activate(IAudioClient)", Error::Endpoint)?;
            let mix = Mix(at(client.GetMixFormat(), "GetMixFormat", Error::Format)?);
            let format = mix.format().map_err(|_| fail("Validate mix format", "format", 0, Error::Format))?;
            let mut flags = if event_driven { AUDCLNT_STREAMFLAGS_EVENTCALLBACK } else { 0 };
            if source == Source::Loopback { flags |= AUDCLNT_STREAMFLAGS_LOOPBACK; }
            if !active() { return Ok(None); }
            let (duration, stage) = if event_driven { (0, "Initialize(event)") } else { (2_000_000, "Initialize(timer)") };
            at(client.Initialize(AUDCLNT_SHAREMODE_SHARED, flags, duration, 0, mix.0, None), stage, Error::Endpoint)?;
            let buffer_frames = at(client.GetBufferSize(), "GetBufferSize", Error::Endpoint)?;
            format.packet_bytes(buffer_frames as usize)
                .map_err(|_| fail("Validate buffer size", "frames", buffer_frames as i32, Error::Packet))?;
            let event = if event_driven {
                let handle = Event(at(CreateEventW(None, false, false, PCWSTR::null()), "CreateEventW", Error::Endpoint)?);
                at(client.SetEventHandle(handle.0), "SetEventHandle", Error::Endpoint)?;
                Some(handle)
            } else { None };
            let capture = at(client.GetService(), "GetService(IAudioCaptureClient)", Error::Endpoint)?;
            Ok(Some((capture, client, event, format, buffer_frames)))
        }
    }
}

impl Drop for Device {
    fn drop(&mut self) { unsafe { let _ = self.client.Stop(); } }
}

struct Buffer<'a> {
    capture: &'a IAudioCaptureClient,
    frames: u32,
    held: bool,
}
impl Buffer<'_> {
    fn release(mut self) -> Result<(), Error> {
        self.held = false;
        at(unsafe { self.capture.ReleaseBuffer(self.frames) }, "ReleaseBuffer", Error::Stream)
    }
}
impl Drop for Buffer<'_> {
    fn drop(&mut self) {
        if self.held { unsafe { let _ = self.capture.ReleaseBuffer(self.frames); } }
    }
}

impl PacketSource for Device {
    fn format(&self) -> Format { self.format }

    fn next_packet(&mut self, active: &mut dyn FnMut() -> bool) -> Result<Option<Packet>, Error> {
        unsafe {
            if at(self.capture.GetNextPacketSize(), "GetNextPacketSize", Error::Stream)? == 0 { return Ok(None); }
            if !active() { return Ok(None); }
            let (mut data, mut frames, mut flags, mut position) = (ptr::null_mut(), 0, 0, 0);
            at(self.capture.GetBuffer(&mut data, &mut frames, &mut flags, Some(&mut position), None),
               "GetBuffer", Error::Stream)?;
            if frames == 0 { return Ok(None); } // AUDCLNT_S_BUFFER_EMPTY
            let held = Buffer { capture: &self.capture, frames, held: true };
            if !active() {
                held.release()?;
                return Ok(None);
            }
            if frames > self.buffer_frames { return Err(fail("Capture packet too large", "frames", frames as i32, Error::Packet)); }
            let size = self.format.packet_bytes(frames as usize)?;
            let payload = if flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0 {
                None
            } else {
                if data.is_null() { return Err(fail("Null audio buffer", "flags", flags as i32, Error::Packet)); }
                Some(std::slice::from_raw_parts(data, size).to_vec())
            };
            held.release()?;
            Ok(Some(Packet { data: payload, frames: frames as usize,
                position: (flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR.0 as u32 == 0).then_some(position),
                discontinuity: flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY.0 as u32 != 0 }))
        }
    }

    fn wait(&mut self, maximum: Duration) -> Result<Wake, Error> {
        let start = Instant::now();
        let Some(event) = &self.event else {
            std::thread::sleep(maximum.min(Duration::from_millis(10)));
            return Ok(Wake::Idle(start.elapsed()));
        };
        match unsafe { WaitForSingleObject(event.0, maximum.as_millis() as u32) } {
            WAIT_OBJECT_0 => Ok(Wake::Ready),
            WAIT_TIMEOUT => Ok(Wake::Idle(start.elapsed())),
            _ => Err(fail("WaitForSingleObject", "Win32", std::io::Error::last_os_error().raw_os_error().unwrap_or(0), Error::Stream)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::mem::ManuallyDrop;

    #[test]
    fn parses_only_consistent_supported_mix_descriptors() {
        let mut mix = WAVEFORMATEXTENSIBLE::default();
        mix.Format = WAVEFORMATEX { wFormatTag: 0xfffe, nChannels: 2, nSamplesPerSec: 48000, nAvgBytesPerSec: 384000,
                                    nBlockAlign: 8, wBitsPerSample: 32, cbSize: 22 };
        mix.SubFormat = GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71);
        mix.Samples.wValidBitsPerSample = 32;
        let parsed = |m: &mut WAVEFORMATEXTENSIBLE| ManuallyDrop::new(Mix(ptr::addr_of_mut!(m.Format))).format();
        assert!(matches!(parsed(&mut mix).unwrap().encoding, Encoding::F32));
        mix.Format.cbSize = 0;
        assert!(matches!(parsed(&mut mix), Err(Error::Format)));
        mix.Format.cbSize = 22;
        mix.Format.nBlockAlign = 4;
        assert!(matches!(parsed(&mut mix), Err(Error::Format)));
        mix.Format.nBlockAlign = 8;
        mix.SubFormat = GUID::zeroed();
        assert!(matches!(parsed(&mut mix), Err(Error::Format)));
    }
}
