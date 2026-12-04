use super::{Error, Packet, MAX_PACKET_BYTES, OUTPUT_RATE};

#[derive(Clone, Copy, Debug)]
pub enum Encoding { U8, I16, I24, I32, F32, F64 }

impl Encoding {
    fn bytes(self) -> usize {
        match self { Self::U8 => 1, Self::I16 => 2, Self::I24 => 3, Self::I32 | Self::F32 => 4, Self::F64 => 8 }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Format {
    pub rate: u32,
    pub channels: u16,
    pub encoding: Encoding,
    /// Valid bits are left-aligned in extensible integer PCM.
    pub valid_bits: u16,
}

impl Format {
    pub fn frame_bytes(self) -> usize { self.encoding.bytes() * usize::from(self.channels) }

    pub fn validate(self) -> Result<(), Error> {
        let bits = (self.encoding.bytes() * 8) as u16;
        if !(8000..=192000).contains(&self.rate) || !(1..=32).contains(&self.channels)
            || self.valid_bits == 0 || self.valid_bits > bits
            || (matches!(self.encoding, Encoding::F32 | Encoding::F64) && self.valid_bits != bits) {
            return Err(Error::Format);
        }
        Ok(())
    }

    pub(crate) fn packet_bytes(self, frames: usize) -> Result<usize, Error> {
        if frames == 0 || frames > self.rate as usize { return Err(Error::Packet); }
        let bytes = frames.checked_mul(self.frame_bytes()).ok_or(Error::Packet)?;
        if bytes > MAX_PACKET_BYTES { Err(Error::Packet) } else { Ok(bytes) }
    }

    fn sample(self, data: &[u8]) -> f64 {
        let value = match self.encoding {
            Encoding::F32 => f32::from_le_bytes(data.try_into().unwrap()) as f64,
            Encoding::F64 => f64::from_le_bytes(data.try_into().unwrap()),
            encoding => {
                let value = match encoding {
                    Encoding::U8 => (i32::from(data[0]) - 128) << 24,
                    Encoding::I16 => i32::from(i16::from_le_bytes([data[0], data[1]])) << 16,
                    Encoding::I24 => i32::from_le_bytes([0, data[0], data[1], data[2]]),
                    Encoding::I32 => i32::from_le_bytes(data.try_into().unwrap()),
                    _ => unreachable!(),
                };
                (value >> (32 - self.valid_bits)) as f64 / (1u64 << (self.valid_bits - 1)) as f64
            }
        };
        if value.is_finite() { value.clamp(-1.0, 1.0) } else { 0.0 }
    }
}

pub(crate) struct Converter {
    format: Format,
    phase: u32,
    sum: f64,
    previous: Option<f64>,
}

impl Converter {
    pub(crate) fn new(format: Format) -> Result<Self, Error> {
        format.validate()?;
        Ok(Self { format, phase: 0, sum: 0.0, previous: None })
    }

    pub(crate) fn reset(&mut self) {
        self.phase = 0;
        self.sum = 0.0;
        self.previous = None;
    }

    pub(crate) fn packet(&mut self, packet: &Packet, mut emit: impl FnMut(i16) -> bool) -> Result<bool, Error> {
        let bytes = self.format.packet_bytes(packet.frames)?;
        if packet.data.as_ref().is_some_and(|data| data.len() != bytes) { return Err(Error::Packet); }
        let stride = self.format.frame_bytes();
        for i in 0..packet.frames {
            let value = packet.data.as_ref().map_or(0.0, |data| {
                let channels = data[i * stride..(i + 1) * stride].chunks_exact(self.format.encoding.bytes());
                channels.map(|ch| self.format.sample(ch)).sum::<f64>() / f64::from(self.format.channels)
            });
            // Exact integer phase carries across packets. Downsampling averages the
            // time covered by each frame; upsampling interpolates from the previous frame.
            let mut remaining = OUTPUT_RATE;
            while remaining > 0 {
                let take = remaining.min(self.format.rate - self.phase);
                self.phase += take;
                remaining -= take;
                self.sum += value * f64::from(take);
                if self.phase == self.format.rate {
                    let v = if self.format.rate < OUTPUT_RATE {
                        let prev = self.previous.unwrap_or(value);
                        prev + (value - prev) * f64::from(OUTPUT_RATE - remaining) / f64::from(OUTPUT_RATE)
                    } else {
                        self.sum / f64::from(self.format.rate)
                    };
                    self.phase = 0;
                    self.sum = 0.0;
                    if !emit((v * 32768.0).round().clamp(-32768.0, 32767.0) as i16) { return Ok(false); }
                }
            }
            self.previous = Some(value);
        }
        Ok(true)
    }
}
