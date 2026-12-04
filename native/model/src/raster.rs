//! Decode only inline PNG/JPEG with the specified inbox Windows codec. Re-encode
//! a new bitmap from oriented pixels, so source metadata and trailing bytes never reach the model.
use std::io;
use windows::{core::{Error,HRESULT,Result}, Graphics::Imaging::*, Storage::Streams::*,
              Win32::System::WinRT::{RoInitialize,RoUninitialize,RO_INIT_MULTITHREADED}};

const MAX: usize = 2 * 1024 * 1024;
fn invalid() -> Error { Error::from_hresult(HRESULT(0x80070057u32 as i32)) }
struct Apartment;
impl Drop for Apartment { fn drop(&mut self) { unsafe { RoUninitialize(); } } }

fn decode64(encoded:&str)->Option<Vec<u8>> {
    let b=encoded.as_bytes();
    if b.is_empty() || b.len()>MAX.div_ceil(3)*4 || b.len()%4!=0 { return None; }
    let digit=|b:u8| match b {
        b'A'..=b'Z'=>Some(b-b'A'), b'a'..=b'z'=>Some(b-b'a'+26),
        b'0'..=b'9'=>Some(b-b'0'+52), b'+'=>Some(62), b'/'=>Some(63), _=>None,
    };
    let mut out=Vec::with_capacity(b.len()/4*3);
    for (i,group) in b.chunks_exact(4).enumerate() {
        let last=(i+1)*4==b.len();
        let a=digit(group[0])?; let v=digit(group[1])?;
        out.push((a<<2)|(v>>4));
        if group[2]==b'=' {
            if !last || group[3]!=b'=' || v&15!=0 {return None;}
            continue;
        }
        let c=digit(group[2])?;
        out.push((v<<4)|(c>>2));
        if group[3]==b'=' {
            if !last || c&3!=0 {return None;}
        } else {out.push((c<<6)|digit(group[3])?);}
    }
    (out.len()<=MAX).then_some(out)
}

fn raster(encoded:&str) -> Result<Vec<u8>> {
    let (prefix,payload)=encoded.split_once(',').ok_or_else(invalid)?;
    let jpeg=match prefix {"data:image/png;base64"=>false,"data:image/jpeg;base64"=>true,_=>return Err(invalid())};
    let input=decode64(payload).ok_or_else(invalid)?;
    let (w,h)=if jpeg {super::private::jpeg_size(&input)} else {super::private::png_size(&input)}.ok_or_else(invalid)?;
    if w==0 || h==0 || w>4096 || h>4096 || u64::from(w)*u64::from(h)>8_388_608 {return Err(invalid());}
    unsafe {RoInitialize(RO_INIT_MULTITHREADED)?;}
    let _apartment=Apartment;
    let source=InMemoryRandomAccessStream::new()?;
    let writer=DataWriter::new()?;
    writer.WriteBytes(&input)?;
    if source.WriteAsync(&writer.DetachBuffer()?)?.join()? as usize!=input.len() {return Err(invalid());}
    source.Seek(0)?;
    let codec=if jpeg {BitmapDecoder::JpegDecoderId()?} else {BitmapDecoder::PngDecoderId()?};
    let decoder=BitmapDecoder::CreateWithIdAsync(codec,&source)?.join()?;
    if decoder.FrameCount()?!=1 || (decoder.PixelWidth()?,decoder.PixelHeight()?)!=(w,h) {return Err(invalid());}
    let transform=BitmapTransform::new()?;
    let (ow,oh)=(decoder.OrientedPixelWidth()?,decoder.OrientedPixelHeight()?);
    let max=w.max(h).max(1024);
    let scale=|v:u32|(v*1024/max).max(1);
    transform.SetScaledWidth(scale(w))?;
    transform.SetScaledHeight(scale(h))?;
    let format=BitmapPixelFormat::Bgra8;
    let alpha=BitmapAlphaMode::Straight;
    let pixels=decoder.GetPixelDataTransformedAsync(format,alpha,&transform,
        ExifOrientationMode::RespectExifOrientation,ColorManagementMode::DoNotColorManage)?.join()?.DetachPixelData()?;
    if pixels.len()!=scale(ow) as usize*scale(oh) as usize*4 {return Err(invalid());}
    let output=InMemoryRandomAccessStream::new()?;
    let encoder=BitmapEncoder::CreateAsync(BitmapEncoder::PngEncoderId()?,&output)?.join()?;
    encoder.SetPixelData(format,alpha,scale(ow),scale(oh),96.0,96.0,&pixels)?;
    encoder.FlushAsync()?.join()?;
    let size=output.Size()?;
    if size==0 || size>MAX as u64 {return Err(invalid());}
    output.Seek(0)?;
    let size=size as u32;
    let buf=output.ReadAsync(&Buffer::Create(size)?,size,InputStreamOptions::None)?.join()?;
    if buf.Length()?!=size {return Err(invalid());}
    let mut png=vec![0;size as usize];
    DataReader::FromBuffer(&buf)?.ReadBytes(&mut png)?;
    Ok(png)
}

/// Call on a blocking MTA-capable thread. The source is never opened as a URI.
pub fn normalize_inline_image(url:&str)->io::Result<Vec<u8>> {
    raster(url).map_err(|_|io::Error::new(io::ErrorKind::InvalidInput,"unsupported inline image"))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reencodes_oriented_pixels_only() {
        for _ in 0..5 {
            let png=std::thread::spawn(||normalize_inline_image(include_str!("../fixtures/picture.data-url").trim())).join().unwrap().unwrap();
            assert_eq!(crate::private::png_size(&png),Some((297,163)));
        }
        let rotated=normalize_inline_image(include_str!("../fixtures/oriented.data-url").trim()).unwrap();
        assert_eq!(crate::private::png_size(&rotated),Some((7,4)));
        let marker=b"capy-fixture-metadata-marker";
        assert!(!rotated.windows(marker.len()).any(|p|p==marker));
        for url in ["https://example.invalid/img.png","file:///test.png","data:image/png;base64,YW==","data:image/svg+xml;base64,AAAA"] {
            assert!(normalize_inline_image(url).is_err());
        }
    }
}
