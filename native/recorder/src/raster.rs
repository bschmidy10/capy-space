use crate::{Result, Skip, WebpEncoder};

const MAX_PIXELS: usize = 16_777_216;
pub struct Raster {
    w: u32,
    h: u32,
    pixels: Vec<u8>,
}
impl Raster {
    pub(crate) fn length(w: u32, h: u32) -> Result<usize> {
        if w == 0 || h == 0 || w > 8192 || h > 8192 ||
                (w as usize * h as usize) > MAX_PIXELS {
            return Err(Skip::Capture);
        }
        Ok(w as usize * h as usize * 4)
    }
    pub fn new(w: u32, h: u32, pixels: Vec<u8>) -> Result<Self> {
        if pixels.len() != Self::length(w, h)? { return Err(Skip::Capture); }
        Ok(Self { w, h, pixels })
    }
    pub fn width(&self) -> u32 { self.w }
    pub fn height(&self) -> u32 { self.h }
    pub fn bgra(&self) -> &[u8] { &self.pixels }
    pub(crate) fn cover(&mut self, bounds: [u32; 4]) {
        let [l, t, r, b] = bounds;
        for y in t..b {
            for p in
                self.pixels[((y * self.w + l) * 4) as
                                usize..((y * self.w + r) * 4) as usize].chunks_exact_mut(4)
                {
                p.copy_from_slice(&[40, 34, 32, 255]);
            }
        }
    }
    pub fn resize_to_width(&self, w: u32) -> Result<Self> {
        if w == 0 { return Err(Skip::Encoding); }
        let h =
            ((u64::from(self.h) * u64::from(w) + u64::from(self.w / 2)) /
                        u64::from(self.w)).max(1);
        let h = u32::try_from(h).map_err(|_| Skip::Encoding)?;
        let mut pixels = Vec::with_capacity(Self::length(w, h)?);
        for y in 0..h {
            for x in 0..w {
                let i =
                    ((y * self.h / h) * self.w + x * self.w / w) as usize * 4;
                pixels.extend_from_slice(&self.pixels[i..i + 4]);
            }
        }
        Self::new(w, h, pixels)
    }
    // Area averages keep thin features from disappearing between sample positions.
    pub(crate) fn fingerprint(&self) -> Vec<u8> {
        let mut sample = Vec::with_capacity(64 * 40);
        for y in 0..40 {
            for x in 0..64 {
                let (left, top) = (x * self.w / 64, y * self.h / 40);
                let (right, bottom) =
                    (((x + 1) * self.w / 64).max(left + 1),
                        ((y + 1) * self.h / 40).max(top + 1));
                let mut sum = 0u64;
                for row in top..bottom {
                    for p in
                        self.pixels[((row * self.w + left) * 4) as
                                        usize..((row * self.w + right) * 4) as
                                        usize].chunks_exact(4) {
                        sum +=
                            29 * u64::from(p[0]) + 150 * u64::from(p[1]) +
                                77 * u64::from(p[2]);
                    }
                }
                sample.push((sum /
                                (256 * u64::from((right - left) * (bottom - top)))) as u8);
            }
        }
        sample
    }
}
pub(crate) fn difference(a: &[u8], b: &[u8]) -> f64 {
    a.iter().zip(b).map(|(x, y)| f64::from(x.abs_diff(*y))).sum::<f64>() /
        a.len() as f64
}

pub(crate) fn validate_webp(data: &[u8], w: u32, h: u32) -> Result<()> {
    if data.len() < 25 || data.len() > 64 * 1024 * 1024 ||
                    &data[..4] != b"RIFF" || &data[8..12] != b"WEBP" ||
            u32::from_le_bytes(data[4..8].try_into().unwrap()) as usize !=
                data.len() - 8 {
        return Err(Skip::Encoding);
    }
    let mut at = 12;
    while let Some(head) = data.get(at..at + 8) {
        let n = u32::from_le_bytes(head[4..8].try_into().unwrap()) as usize;
        let start = at + 8;
        let body = data.get(start..start + n).ok_or(Skip::Encoding)?;
        let dimensions =
            match &head[..4] {
                b"VP8L" if body.len() >= 5 && body[0] == 0x2f => {
                    let bits =
                        u32::from_le_bytes(body[1..5].try_into().unwrap());
                    if bits >> 29 != 0 { return Err(Skip::Encoding); }
                    Some(((bits & 16383) + 1, ((bits >> 14) & 16383) + 1))
                }
                b"VP8 " if
                    body.len() >= 10 && body[0] & 1 == 0 &&
                        body[3..6] == [0x9d, 1, 0x2a] =>
                    Some((u32::from(u16::from_le_bytes([body[6], body[7]]) &
                                    0x3fff),
                            u32::from(u16::from_le_bytes([body[8], body[9]]) &
                                    0x3fff))),
                b"VP8X" | b"ALPH" => None,
                _ => return Err(Skip::Encoding),
            };
        at = start + n + (n & 1);
        if let Some(size) = dimensions {
            return if size == (w, h) && at == data.len() {
                    Ok(())
                } else { Err(Skip::Encoding) };
        }
    }
    Err(Skip::Encoding)
}

// An opaque VP8L encoder for desktop rasters. Repeated pixels use the length/
// distance alphabet. Prequantization is monotonic in quality and exact at 100.
// This is independent of Pillow/libwebp's lossy VP8 tuning.
pub struct DesktopWebp;
struct Bits {
    bytes: Vec<u8>,
    pending: u32,
    used: u32,
}
impl Bits {
    fn put(&mut self, value: u32, n: u32) {
        self.pending |= value << self.used;
        self.used += n;
        while self.used >= 8 {
            self.bytes.push(self.pending as u8);
            self.pending >>= 8;
            self.used -= 8;
        }
    }
    fn code(&mut self, value: u32, n: u32) {
        self.put(value.reverse_bits() >> (32 - n), n);
    }
    fn finish(mut self) -> Vec<u8> {
        if self.used > 0 { self.bytes.push(self.pending as u8); }
        self.bytes
    }
    fn singleton(&mut self, symbol: u8) {
        self.put(1, 1);
        self.put(0, 1);
        let wide = symbol > 1;
        self.put(wide as u32, 1);
        self.put(u32::from(symbol), if wide { 8 } else { 1 });
    }
    // Green/length uses lengths 8,9. Red/blue use just length 8. A complete
    // two-symbol code-length tree avoids special handling for an empty alphabet.
    fn tree(&mut self, green: bool) {
        self.put(0, 1);
        const ORDER: [u8; 14] =
            [17, 18, 0, 1, 2, 3, 4, 5, 16, 6, 7, 8, 9, 10];
        let count = 13;
        self.put(count - 4, 4);
        for &s in &ORDER[..count as usize] {
            self.put((s == 8 || s == 9) as u32, 3);
        }
        self.put(0, 1);
        for i in 0..if green { 280 } else { 256 } {
            self.put((green && i >= 232) as u32, 1);
        }
    }
    fn green(&mut self, s: u32) {
        if s < 232 { self.code(s, 8); } else { self.code(s + 232, 9); }
    }
    fn run(&mut self, length: u32) {
        let value = length - 1;
        let (prefix, extra) =
            if value < 4 {
                (value, 0)
            } else {
                let extra = value.ilog2() - 1;
                (2 + 2 * extra + ((value >> extra) & 1), extra)
            };
        self.green(256 + prefix);
        self.put(value & ((1 << extra) - 1), extra);
        // Distance symbol 1 (distance code 2) means the pixel immediately left.
    }
}
impl WebpEncoder for DesktopWebp {
    fn encode(&self, raster: &Raster, quality: u8) -> Result<Vec<u8>> {
        if quality > 100 { return Err(Skip::Encoding); }
        let mut bits = Bits { bytes: Vec::new(), pending: 0, used: 0 };
        bits.put(0x2f, 8);
        bits.put(raster.w - 1, 14);
        bits.put(raster.h - 1, 14);
        bits.put(0, 4); // opaque, version 0
        bits.put(0, 3); // no transforms, color cache, or meta groups
        bits.tree(true);
        bits.tree(false);
        bits.tree(false);
        bits.singleton(255);
        bits.singleton(1);
        let step = 1 + u16::from(100 - quality) / 10;
        let quantize =
            |v: u8|
                (((u16::from(v) + step / 2) / step) * step).min(255) as u8;
        let mut last = None;
        let mut run = 0;
        for p in raster.bgra().chunks_exact(4) {
            let pixel = [quantize(p[0]), quantize(p[1]), quantize(p[2])];
            if last == Some(pixel) {
                run += 1;
                if run == 4096 { bits.run(run); run = 0; }
            } else {
                if run > 0 { bits.run(run); run = 0; }
                bits.green(u32::from(pixel[1]));
                bits.code(u32::from(pixel[2]), 8);
                bits.code(u32::from(pixel[0]), 8);
                last = Some(pixel);
            }
        }
        if run > 0 { bits.run(run); }
        let body = bits.finish();
        let pad = body.len() & 1;
        let mut file = Vec::with_capacity(body.len() + 20 + pad);
        file.extend_from_slice(b"RIFF");
        file.extend_from_slice(&((body.len() + 12 + pad) as
                            u32).to_le_bytes());
        file.extend_from_slice(b"WEBPVP8L");
        file.extend_from_slice(&(body.len() as u32).to_le_bytes());
        file.extend(body);
        if pad != 0 { file.push(0); }
        Ok(file)
    }
}
