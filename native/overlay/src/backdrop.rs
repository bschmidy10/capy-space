//! Low-resolution, in-memory backdrop for the glass overlay.
use windows::Win32::Foundation::HGLOBAL;
use windows::Win32::Graphics::{Gdi as gdi, GdiPlus as gdip};
use windows::Win32::System::Com::{StructuredStorage::CreateStreamOnHGlobal, STREAM_SEEK_END, STREAM_SEEK_SET};
use windows::core::{BOOL, GUID};

fn box_pass(input: &[u32], output: &mut [u32], width: usize, height: usize, horizontal: bool) {
    let (lines, len, step) = if horizontal { (height, width, 1) } else { (width, height, width) };
    for line in 0..lines {
        let base = if horizontal { line * width } else { line };
        let pixel = |n: isize| input[base + n.clamp(0, len as isize - 1) as usize * step];
        let mut sums = [0i32; 3];
        for offset in -4..=4 {
            let color = pixel(offset);
            for (channel, sum) in sums.iter_mut().enumerate() { *sum += ((color >> (8 * channel)) & 255) as i32; }
        }
        for i in 0..len {
            output[base + i * step] = 0xff000000 | (sums[0] / 9) as u32 |
                ((sums[1] / 9) as u32) << 8 | ((sums[2] / 9) as u32) << 16;
            let add = pixel(i as isize + 5);
            let remove = pixel(i as isize - 4);
            for (c, sum) in sums.iter_mut().enumerate() {
                *sum += ((add >> (8 * c)) & 255) as i32 - ((remove >> (8 * c)) & 255) as i32;
            }
        }
    }
}

fn blur(pixels: &mut [u32], width: usize, height: usize) -> f64 {
    let mut scratch = vec![0; pixels.len()];
    for _ in 0..3 {
        box_pass(pixels, &mut scratch, width, height, true);
        box_pass(&scratch, pixels, width, height, false);
    }
    pixels.iter().map(|c| 0.2126 * ((c >> 16) & 255) as f64 +
        0.7152 * ((c >> 8) & 255) as f64 + 0.0722 * (c & 255) as f64).sum::<f64>()
        / pixels.len() as f64 / 255.0
}

fn jpeg(pixels: &[u32], w: i32, h: i32) -> Option<Vec<u8>> {
    static GDIPLUS: std::sync::OnceLock<Option<usize>> = std::sync::OnceLock::new();
    let active = GDIPLUS.get_or_init(|| unsafe {
        let mut token = 0;
        let options = gdip::GdiplusStartupInput { GdiplusVersion: 1, SuppressExternalCodecs: BOOL(1),
                                                 ..Default::default() };
        (gdip::GdiplusStartup(&mut token, &options, std::ptr::null_mut()) == gdip::Ok).then_some(token)
    });
    if active.is_none() { return None; }
    let clsid_jpeg = GUID::from_u128(0x557cf401_1a04_11d3_9a73_0000f81ef32e);
    unsafe {
        let stream = CreateStreamOnHGlobal(HGLOBAL::default(), true).ok()?;
        let mut bitmap = std::ptr::null_mut();
        // PixelFormat32bppRGB uses little-endian B,G,R,padding on Windows.
        if gdip::GdipCreateBitmapFromScan0(w, h, w * 4, 0x22009, Some(pixels.as_ptr().cast()), &mut bitmap) != gdip::Ok {
            return None;
        }
        let mut quality = 85u32;
        let params = gdip::EncoderParameters { Count: 1, Parameter: [gdip::EncoderParameter {
            Guid: gdip::EncoderQuality, NumberOfValues: 1, Type: gdip::EncoderParameterValueTypeLong.0 as u32,
            Value: (&mut quality as *mut u32).cast(),
        }] };
        let result = gdip::GdipSaveImageToStream(bitmap.cast(), &stream, &clsid_jpeg, &params);
        gdip::GdipDisposeImage(bitmap.cast());
        if result != gdip::Ok { return None; }
        let mut len = 0;
        stream.Seek(0, STREAM_SEEK_END, Some(&mut len)).ok()?;
        if !(4..=2_097_152).contains(&len) { return None; }
        stream.Seek(0, STREAM_SEEK_SET, None).ok()?;
        let mut bytes = vec![0u8; len as usize];
        let mut read = 0;
        stream.Read(bytes.as_mut_ptr().cast(), len as u32, Some(&mut read)).ok().ok()?;
        (read as u64 == len).then_some(bytes)
    }
}

fn data_url(bytes: &[u8]) -> String {
    const ALPHABET: &[u8;64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(23 + bytes.len().div_ceil(3) * 4);
    out.push_str("data:image/jpeg;base64,");
    for s in bytes.chunks(3) {
        let value = (s[0] as u32) << 16 | (s.get(1).copied().unwrap_or(0) as u32) << 8
            | s.get(2).copied().unwrap_or(0) as u32;
        for (i, shift) in [18,12,6,0].into_iter().enumerate() {
            out.push(if i <= s.len() { ALPHABET[((value >> shift) & 63) as usize] as char } else { '=' });
        }
    }
    out
}

/// Sample only the selected monitor, downscale in GDI, then blur before returning
/// any bytes to the webview. Capture failures leave the normal glass tint available.
pub fn grab(x: i32, y: i32, width: i32, height: i32) -> Option<(String, f64)> {
    if width <= 0 || height <= 0 { return None; }
    let w = 320;
    let h = usize::try_from((320i64 * i64::from(height) / i64::from(width)).max(1)).ok()?;
    if h > 2048 { return None; }
    let mut info = gdi::BITMAPINFO::default();
    info.bmiHeader = gdi::BITMAPINFOHEADER { biSize: std::mem::size_of::<gdi::BITMAPINFOHEADER>() as u32,
        biWidth: w as i32, biHeight: -(h as i32), biPlanes: 1, biBitCount: 32, biCompression: gdi::BI_RGB.0,
        ..Default::default() };
    let mut pixels = unsafe {
        let screen = gdi::GetDC(None);
        if screen.is_invalid() { return None; }
        let dc = gdi::CreateCompatibleDC(Some(screen));
        let mut result = None;
        if !dc.is_invalid() {
            let mut bits = std::ptr::null_mut();
            if let Ok(bitmap) = gdi::CreateDIBSection(Some(dc), &info, gdi::DIB_RGB_COLORS, &mut bits, None, 0) {
                let previous = gdi::SelectObject(dc, bitmap.into());
                if !previous.is_invalid() {
                    gdi::SetStretchBltMode(dc, gdi::COLORONCOLOR);
                    if !bits.is_null() && gdi::StretchBlt(dc,0,0,w as i32,h as i32,Some(screen),
                                                        x,y,width,height,gdi::SRCCOPY).as_bool() && gdi::GdiFlush().as_bool() {
                        result = Some(std::slice::from_raw_parts(bits.cast::<u32>(), w*h).to_vec());
                    }
                    gdi::SelectObject(dc, previous);
                }
                let _ = gdi::DeleteObject(bitmap.into());
            }
            let _ = gdi::DeleteDC(dc);
        }
        gdi::ReleaseDC(None, screen);
        result?
    };
    let luminance = blur(&mut pixels,w,h);
    Some((data_url(&jpeg(&pixels,w as i32,h as i32)?),luminance))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn solid_color_and_single_pixel_keep_their_luminance() {
        for (w,h) in [(1,1),(9,2),(7,18)] {
            let mut pixels = vec![0x00ff0000;w*h];
            assert!((blur(&mut pixels,w,h) - 0.2126).abs() < 1e-10);
            assert!(pixels.iter().all(|c| *c == 0xffff0000));
        }
    }
    #[test]
    fn synthetic_image_encodes_to_local_jpeg() {
        let bytes = jpeg(&[0xff66bbcc;64],8,8).expect("Windows JPEG encoder");
        assert!(bytes.starts_with(&[0xff,0xd8]) && bytes.ends_with(&[0xff,0xd9]));
        assert_eq!(data_url(&[0xff,0xd8]), "data:image/jpeg;base64,/9g=");
    }
}
