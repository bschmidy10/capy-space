//! Windows inbox raster codecs over memory streams. Only decoded pixels enter the published PNG/DIB.
use crate::{formats::Format, transfer::{Fault,Item,Result}, valid_image_dimensions, Kind, MAX_PNG};
use windows::{Graphics::Imaging::*, Storage::Streams::*, Win32::System::WinRT::*};

struct Apartment;
impl Apartment {
    fn enter()->Result<Self>{unsafe{RoInitialize(RO_INIT_MULTITHREADED)}.map_err(|_|Fault::Unavailable)?;Ok(Self)}
}
impl Drop for Apartment {fn drop(&mut self){unsafe{RoUninitialize()}}}
impl From<windows::core::Error> for Fault {fn from(_:windows::core::Error)->Self{Fault::Invalid}}

fn crc(raw:&[u8])->u32{
    static TABLE:std::sync::OnceLock<[u32;256]>=std::sync::OnceLock::new();
    let table=TABLE.get_or_init(||std::array::from_fn(|i|{
        let mut n=i as u32;for _ in 0..8{n=if n&1!=0{(n>>1)^0xedb88320}else{n>>1};}n
    }));
    !raw.iter().fold(!0u32,|n,b|(n>>8)^table[((n as u8)^b) as usize])
}

fn raster_png(b:&[u8])->Result<Vec<u8>>{
    if !b.starts_with(b"\x89PNG\r\n\x1a\n"){return Err(Fault::Invalid);}
    let mut out=b[..8].to_vec();
    let mut pos=8;
    for _ in 0..4096{
        let head=b.get(pos..pos+8).ok_or(Fault::Invalid)?;
        let len=u32::from_be_bytes(head[..4].try_into().unwrap()) as usize;
        let end=pos.checked_add(len+12).ok_or(Fault::Invalid)?;
        let chunk=b.get(pos..end).ok_or(Fault::Invalid)?;
        let tag=&head[4..];
        if crc(&chunk[4..8+len])!=u32::from_be_bytes(chunk[len+8..].try_into().unwrap())
            || (pos==8 && tag!=b"IHDR"){return Err(Fault::Invalid);}
        match tag{
            b"IHDR"=>{
                if pos!=8 || len!=13 || !valid_image_dimensions(
                    u32::from_be_bytes(chunk[8..12].try_into().unwrap()),u32::from_be_bytes(chunk[12..16].try_into().unwrap())){return Err(Fault::Invalid);}
                out.extend(chunk);
            }
            b"IEND"=>{if len!=0 || b[end..].iter().any(|&v|v!=0){return Err(Fault::Invalid);}out.extend(chunk);return Ok(out);}
            b"PLTE"|b"tRNS"|b"IDAT"=>out.extend(chunk),
            b"acTL"|b"fcTL"|b"fdAT"=>return Err(Fault::Invalid),
            _ if tag[0]&32==0=>return Err(Fault::Invalid),
            _=>()
        }
        pos=end;
    }
    Err(Fault::Invalid)
}

fn dib_file(b:&[u8])->Result<Vec<u8>>{
    if b.len()<40{return Err(Fault::Invalid);}
    let u=|i|u32::from_le_bytes(b[i..i+4].try_into().unwrap());
    let size=u(0) as usize;let w=u(4);let h=(u(8) as i32).unsigned_abs();
    let depth=u16::from_le_bytes(b[14..16].try_into().unwrap());
    let compression=u(16);
    if !matches!(size,40|52|56|108|124) || size>b.len() || !valid_image_dimensions(w,h) ||
        b[12..14]!=[1,0] || !matches!(depth,1|4|8|16|24|32) || !matches!(compression,0|3){return Err(Fault::Invalid);}
    if size>=108 && matches!(u(56),0x4c494e4b|0x4d424544) || size==124 && (u(112)!=0||u(116)!=0){return Err(Fault::Invalid);}
    let colors=if depth<=8 && u(32)==0 {1<<depth}else{u(32) as usize};
    let offset=size+if size==40&&compression==3{12}else{0}+colors.checked_mul(4).ok_or(Fault::Invalid)?;
    let stride=(w as usize*depth as usize).div_ceil(32)*4;
    if offset+stride*h as usize>b.len(){return Err(Fault::Invalid);}
    let mut v=b"BM".to_vec();
    v.extend(((14+b.len()) as u32).to_le_bytes());v.extend([0;4]);v.extend(((14+offset) as u32).to_le_bytes());v.extend(b);
    Ok(v)
}

pub struct Raster {pub width:u32,pub height:u32,pub bgra:Vec<u8>}
pub fn decode(fmt:Format,b:&[u8])->Result<Raster>{
    if b.is_empty() || b.len()>crate::MAX_IMAGE_PIXELS as usize*4+4096{return Err(Fault::Invalid);}
    let _apt=Apartment::enter()?;
    let tmp;
    let (id,bytes)=match fmt {
        Format::Png|Format::MimePng=>{tmp=raster_png(b)?;(BitmapDecoder::PngDecoderId()?,tmp.as_slice())}
        Format::Dib|Format::DibV5|Format::Bitmap=>{tmp=dib_file(b)?;(BitmapDecoder::BmpDecoderId()?,tmp.as_slice())}
        Format::MimeBmp=>{if b.len()<54||!b.starts_with(b"BM"){return Err(Fault::Invalid);}
            tmp=dib_file(&b[14..])?;if tmp[10..14]!=b[10..14]{return Err(Fault::Invalid);}
            (BitmapDecoder::BmpDecoderId()?,tmp.as_slice())}
        Format::Jpeg|Format::MimeJpeg|Format::Jfif=>(BitmapDecoder::JpegDecoderId()?,b),
        _=>return Err(Fault::Invalid)
    };
    let stream=InMemoryRandomAccessStream::new()?;
    let w=DataWriter::CreateDataWriter(&stream.GetOutputStreamAt(0)?)?;
    w.WriteBytes(bytes)?;
    if w.StoreAsync()?.join()? as usize!=bytes.len(){return Err(Fault::Invalid);}
    w.DetachStream()?;stream.Seek(0)?;
    let decoder=BitmapDecoder::CreateWithIdAsync(id,&stream)?.join()?;
    let (width,height)=(decoder.PixelWidth()?,decoder.PixelHeight()?);
    if decoder.FrameCount()?!=1 || !valid_image_dimensions(width,height){return Err(Fault::Invalid);}
    let data=decoder.GetPixelDataTransformedAsync(BitmapPixelFormat::Bgra8,BitmapAlphaMode::Straight,
        &BitmapTransform::new()?,ExifOrientationMode::IgnoreExifOrientation,ColorManagementMode::DoNotColorManage)?.join()?.DetachPixelData()?;
    if data.len()!=width as usize*height as usize*4{return Err(Fault::Invalid);}
    Ok(Raster{width,height,bgra:data.to_vec()})
}

impl Raster {
    pub fn label(&self)->String{format!("Image \u{b7} {} \u{d7} {}",self.width,self.height)}
    pub fn matches_label(&self,s:&str)->bool{
        let label=self.label();if s==label{return true;}
        let Some(v)=s.strip_prefix(&(label+" (from ")).and_then(|t|t.strip_suffix(')')).and_then(|t|t.split_once(" \u{d7} "))else{return false};
        let parse=|v:&str|v.parse::<u32>().ok().filter(|n|n.to_string()==v);
        let (Some(w),Some(h))=(parse(v.0),parse(v.1))else{return false};
        valid_image_dimensions(w,h)&&w>=self.width&&h>=self.height&&(w,h)!=(self.width,self.height)
            &&(w*self.height).abs_diff(h*self.width)<=w.max(h)
    }
    pub fn png(&self)->Result<Vec<u8>>{
        let _apt=Apartment::enter()?;
        let s=InMemoryRandomAccessStream::new()?;
        let enc=BitmapEncoder::CreateAsync(BitmapEncoder::PngEncoderId()?,&s)?.join()?;
        enc.SetPixelData(BitmapPixelFormat::Bgra8,BitmapAlphaMode::Straight,self.width,self.height,96.,96.,&self.bgra)?;
        enc.FlushAsync()?.join()?;
        let len=s.Size()?;
        if len==0 || len>MAX_PNG as u64{return Err(Fault::Invalid);}
        let rd=DataReader::CreateDataReader(&s.GetInputStreamAt(0)?)?;
        if rd.LoadAsync(len as u32)?.join()?!=len as u32{return Err(Fault::Invalid);}
        let mut v=vec![0;len as usize];rd.ReadBytes(&mut v)?;raster_png(&v)
    }
    pub fn dib(&self)->Vec<u8>{
        let stride=(self.width as usize*3+3)&!3;let size=stride*self.height as usize;
        let mut v=vec![0;40+size];
        v[..4].copy_from_slice(&40u32.to_le_bytes());v[4..8].copy_from_slice(&self.width.to_le_bytes());
        v[8..12].copy_from_slice(&self.height.to_le_bytes());v[12]=1;v[14]=24;v[20..24].copy_from_slice(&(size as u32).to_le_bytes());
        for(y,row)in self.bgra.chunks_exact(self.width as usize*4).enumerate(){
            let o=40+(self.height as usize-1-y)*stride;
            for (x,p) in row.chunks_exact(4).enumerate(){let a=u32::from(p[3]);
                for k in 0..3{v[o+3*x+k]=((u32::from(p[k])*a+255*(255-a)+127)/255) as u8;}
            }
        }v
    }

    /// Bound model input separately from full-fidelity clipboard restoration. Flatten transparency onto white.
    pub fn model_png(&self)->Result<Vec<u8>>{
        for side in [1024,720,512] {
            let maximum=self.width.max(self.height).max(side);
            let width=(self.width*side/maximum).max(1);
            let height=(self.height*side/maximum).max(1);
            let mut bgra=Vec::with_capacity(width as usize*height as usize*4);
            for y in 0..height {for x in 0..width {
                let i=((y*self.height/height*self.width+x*self.width/width) as usize)*4;
                let p=&self.bgra[i..i+4];let a=u32::from(p[3]);
                for &channel in &p[..3] {bgra.push(((u32::from(channel)*a+255*(255-a)+127)/255) as u8);}
                bgra.push(255);
            }}
            let png=Self{width,height,bgra}.png()?;
            if png.len()<=2*1024*1024{return Ok(png);}
        }
        Err(Fault::Invalid)
    }

    pub fn stored(mut self)->Result<Item>{
        let (w,h)=(self.width,self.height);
        let (png,label)=match self.png(){
            Ok(p)=>(p,self.label()),
            Err(Fault::Invalid) if self.bgra.len()>MAX_PNG=>{
                let scale=(MAX_PNG as f64*0.85/self.bgra.len() as f64).sqrt();
                let (ww,hh)=(((w as f64*scale) as u32).max(1),((h as f64*scale) as u32).max(1));
                let mut dst=Vec::with_capacity(ww as usize*hh as usize*4);
                for y in 0..hh {for x in 0..ww {let i=((y*h/hh*w+x*w/ww) as usize)*4;dst.extend(&self.bgra[i..i+4]);}}
                self=Self{width:ww,height:hh,bgra:dst};
                (self.png()?,format!("{} (from {w} \u{d7} {h})",self.label()))
            }
            Err(e)=>return Err(e)
        };
        Ok(Item{kind:Kind::Image,label,payload:Some(png)})
    }
}
