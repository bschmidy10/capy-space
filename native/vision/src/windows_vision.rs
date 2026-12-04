use serde_json::{json, Value};
use windows::{
    core::{Error, HRESULT, Result},
    Graphics::Imaging::{BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap},
    Media::{FaceAnalysis::FaceDetector, Ocr::OcrEngine},
    Storage::Streams::DataWriter,
    Win32::System::WinRT::{RoInitialize, RoUninitialize, RO_INIT_MULTITHREADED},
};

fn invalid() -> Error { Error::from_hresult(HRESULT(0x80070057u32 as i32)) }

struct Apartment;
impl Apartment {
    fn enter() -> Result<Self> {
        unsafe { RoInitialize(RO_INIT_MULTITHREADED)?; }
        Ok(Self)
    }
}
impl Drop for Apartment { fn drop(&mut self) { unsafe { RoUninitialize() } } }

fn dimensions(width: u32, height: u32, limit: u32, channels: usize, length: usize) -> Result<()> {
    if width == 0 || height == 0 || width > limit || height > limit
        || (width as usize).checked_mul(height as usize).and_then(|n| n.checked_mul(channels)) != Some(length) {
        return Err(invalid());
    }
    Ok(())
}

/// Run on a fresh MTA thread. Output coordinates are in original pixel space.
pub fn recognize(width: u32, height: u32, bgra: &[u8]) -> Result<Vec<u8>> {
    let _apartment = Apartment::enter()?;
    dimensions(width, height, OcrEngine::MaxImageDimension()?, 4, bgra.len())?;
    let writer = DataWriter::new()?;
    writer.WriteBytes(bgra)?;
    let bitmap = SoftwareBitmap::CreateCopyWithAlphaFromBuffer(
        &writer.DetachBuffer()?, BitmapPixelFormat::Bgra8, width as i32, height as i32,
        BitmapAlphaMode::Premultiplied)?;
    let engine = OcrEngine::TryCreateFromUserProfileLanguages()?;
    let result = engine.RecognizeAsync(&bitmap)?.join()?;
    let lines = result.Lines()?;
    if lines.Size()? > 8192 { return Err(invalid()); }
    let mut rows = Vec::new();
    let mut total_words = 0;
    let mut text_bytes = 0;
    for i in 0..lines.Size()? {
        let line = lines.GetAt(i)?;
        let line_text = line.Text()?.to_string();
        let words = line.Words()?;
        let count = words.Size()?;
        if count > 32768 - total_words { return Err(invalid()); }
        total_words += count;
        text_bytes += line_text.len();
        let mut row: Vec<Value> = Vec::with_capacity(count as usize);
        for j in 0..count {
            let word = words.GetAt(j)?;
            let rect = word.BoundingRect()?;
            if ![rect.X, rect.Y, rect.Width, rect.Height].iter().all(|n| n.is_finite()) {
                return Err(invalid());
            }
            let text = word.Text()?.to_string();
            text_bytes += text.len();
            if text_bytes > 2 * 1024 * 1024 { return Err(invalid()); }
            // Widen to f64 before JSON encoding to preserve WinRT's exact f32 value in Python.
            row.push(json!({"text":text,"x":f64::from(rect.X),"y":f64::from(rect.Y),
                "w":f64::from(rect.Width),"h":f64::from(rect.Height)}));
        }
        rows.push(json!({"text":line_text,"words":row}));
    }
    serde_json::to_vec(&rows).map_err(|_|invalid())
}

/// Read a Gray8 raster and return the same little-endian box packet as Shield's helper.
pub fn face_boxes(width: u32, height: u32, pixels: &[u8]) -> Result<Vec<u8>> {
    let _apartment = Apartment::enter()?;
    dimensions(width, height, 1280, 1, pixels.len())?;
    if !FaceDetector::IsSupported()? || !FaceDetector::IsBitmapPixelFormatSupported(BitmapPixelFormat::Gray8)? {
        return Err(invalid());
    }
    let writer = DataWriter::new()?;
    writer.WriteBytes(pixels)?;
    let bitmap = SoftwareBitmap::CreateCopyFromBuffer(
        &writer.DetachBuffer()?, BitmapPixelFormat::Gray8, width as i32, height as i32)?;
    let detector = FaceDetector::CreateAsync()?.join()?;
    let faces = detector.DetectFacesAsync(&bitmap)?.join()?;
    let count = faces.Size()?;
    if count > 1024 { return Err(invalid()); }
    let mut reply = Vec::with_capacity(2 + (count as usize) * 8);
    reply.extend_from_slice(&(count as u16).to_le_bytes());
    for i in 0..count {
        let b = faces.GetAt(i)?.FaceBox()?;
        if b.Width == 0 || b.Height == 0 || b.X.checked_add(b.Width).is_none_or(|r|r > width)
            || b.Y.checked_add(b.Height).is_none_or(|r|r > height) { return Err(invalid()); }
        for v in [b.X,b.Y,b.Width,b.Height] { reply.extend_from_slice(&(v as u16).to_le_bytes()); }
    }
    Ok(reply)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn requires_a_complete_raster() {
        assert!(dimensions(0, 20, 1280, 4, 0).is_err());
        assert!(dimensions(4, 3, 1280, 4, 48).is_ok());
        assert!(dimensions(4, 3, 1280, 4, 47).is_err());
        assert!(dimensions(1281, 1, 1280, 1, 1281).is_err());
    }
}
