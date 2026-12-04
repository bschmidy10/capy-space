//! Capture items and explicit publication. All native handles stay owned by the port.
use crate::{formats::{self, Block, Clip, Format, WindowsFormat}, Kind, MAX_TEXT};
use serde::Deserialize;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault { Changed, Denied, Invalid, Unavailable, Busy }

pub type Result<T> = std::result::Result<T,Fault>;

#[derive(Debug, PartialEq)]
pub struct Item {
    pub kind: Kind,
    pub label: String,
    pub payload: Option<Vec<u8>>,
}

pub fn allowed_text(s:&str) -> bool {
    if s.trim().is_empty() || s.contains('\0') || s.encode_utf16().count()>MAX_TEXT { return false; }
    !sensitive(s)
}

// Conservatively screen a whole representation, including non-visible HTML fields and paths.
pub fn sensitive(s:&str) -> bool {
    let folded=s.to_lowercase();
    let compact:String=folded.chars().filter(|c|!c.is_whitespace()).collect();
    if ["capyspace","capyhere","privatekey-----","sk-","ghp_","gho_","ghu_","ghs_","ghr_","github_pat_",
        "akia","xoxa-","xoxb-","xoxp-","xoxr-","xoxs-","aiza","glpat-","eyj"].iter().any(|k|compact.contains(k)) {return true;}
    for (end,_) in compact.match_indices([':', '=']) {
        if ["password","passwd","pwd","passcode","passphrase","secret","apikey","api_key","api-key",
            "accesstoken","access_token","access-token"].iter().any(|k|compact[..end].ends_with(k)){return true;}
    }
    for run in s.split(|c:char|!(c.is_numeric() || c=='-' || c==' ')) {
        let n=run.chars().filter(|c|c.is_numeric()).count();
        if n>=13 || (n>=9 && run.contains('-')) {return true;}
    }
    compact.as_bytes().windows(15).any(|v|v[..2].iter().all(u8::is_ascii_alphabetic)
        && v[2..4].iter().all(u8::is_ascii_digit) && v[4..].iter().all(u8::is_ascii_alphanumeric))
}

pub fn markers() -> Vec<Block> {
    formats::PRIVACY_FLAGS.iter().map(|&(name,value)|Block{
        format:WindowsFormat::Registered(name),bytes:value.to_le_bytes().to_vec()
    }).collect()
}

fn text_block(s:&str)->Block{
    Block{format:WindowsFormat::Standard(13),bytes:s.encode_utf16().chain([0]).flat_map(u16::to_le_bytes).collect()}
}

impl Item {
    pub fn from_clip(c:Clip)->Self {
        Self{kind:c.kind(),label:c.storage_text(),payload:c.payload()}
    }

    #[cfg(windows)]
    pub fn blocks(&self,plain:bool)->Result<Vec<Block>> {
        if !allowed_text(&self.label) {return Err(Fault::Denied);}
        let raw=self.payload.as_deref();
        match self.kind {
            Kind::Text|Kind::Files=>{
                let full=if self.kind==Kind::Files {
                    let paths:Vec<String>=serde_json::from_slice(raw.ok_or(Fault::Invalid)?).map_err(|_|Fault::Invalid)?;
                    paths.join("\n")
                }else{self.label.clone()};
                let c=Clip::from_entry(self.kind,&full,raw,true,allowed_text).map_err(|_|Fault::Invalid)?;
                if c.storage_text()!=self.label {return Err(Fault::Invalid);}
                c.restore(plain,true,allowed_text).map_err(|_|Fault::Invalid)
            }
            Kind::Rich=>{
                let clean=crate::html::stored(raw.ok_or(Fault::Invalid)?,&self.label)?;
                let mut out=markers();
                if !plain {out.push(Block{format:WindowsFormat::Registered("HTML Format"),bytes:crate::html::windows_html(&clean)});}
                out.push(text_block(&self.label));
                Ok(out)
            }
            Kind::Image=>{
                let raster=crate::image::decode(Format::Png,raw.ok_or(Fault::Invalid)?)?;
                if !raster.matches_label(&self.label) {return Err(Fault::Invalid);}
                let mut out=markers();
                if plain {out.push(text_block(&self.label));} else {
                    out.push(Block{format:WindowsFormat::Registered("PNG"),bytes:raster.png()?});
                    out.push(Block{format:WindowsFormat::Standard(8),bytes:raster.dib()});
                }
                Ok(out)
            }
        }
    }
}

pub trait Publisher {
    type Allocation;
    fn allocate(&self, block:Block) -> Result<Self::Allocation>;
    fn open(&mut self) -> bool;
    fn empty(&mut self) -> bool;
    fn put(&mut self, buffer:&mut Self::Allocation) -> bool;
    fn close(&mut self) -> bool;
    fn owner_matches(&self) -> bool;
    fn sequence(&self) -> u32;
    fn retire(&mut self);
}

pub(crate) fn acquire(mut open:impl FnMut()->bool, current:&impl Fn()->bool)->Result<()> {
    for delay in [0,10,25,50,100,200,300,400,500,500,500] {
        if delay!=0 {std::thread::sleep(Duration::from_millis(delay));}
        if !current(){return Err(Fault::Changed);}
        if open(){return Ok(());}
    }
    Err(Fault::Busy)
}

#[cfg(windows)]
pub fn publish(port:&mut impl Publisher,item:&Item,plain:bool,current:impl Fn()->bool)->Result<u32> {
    if !current(){return Err(Fault::Changed);}
    let mut prepared=item.blocks(plain)?.into_iter().map(|b|port.allocate(b)).collect::<Result<Vec<_>>>()?;
    acquire(||port.open(),&current)?;
    let sent=(||{
        if !current(){return Err(Fault::Changed);}
        if !port.empty(){return Err(Fault::Unavailable);}
        for block in &mut prepared {
            if !current() || !port.put(block) {port.empty();return Err(Fault::Changed);}
        }
        if !current(){port.empty();return Err(Fault::Changed);}
        Ok(())
    })();
    let closed=port.close();
    sent?;
    if !closed{return Err(Fault::Unavailable);}
    let seq=port.sequence();
    if seq==0 || !port.owner_matches() || port.sequence()!=seq {return Err(Fault::Changed);}
    port.retire();
    if port.sequence()!=seq || !current(){return Err(Fault::Changed);}
    Ok(seq)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Copy { #[serde(default)] plain:bool }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CopyResult { text:String }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Empty {}

pub enum Request { Copy(i64,bool), CopyResult(i64,String), Skip }
pub fn route(path:&str)->bool{
    path=="/api/clips/skip-next" || path.strip_prefix("/api/clips/").and_then(|v|v.split_once('/')).is_some_and(|(id,op)|
        !id.is_empty() && id.bytes().all(|b|b.is_ascii_digit()) && matches!(op,"copy"|"copy-result"))
}
pub fn parse(path:&str,bytes:&[u8])->Result<Request>{
    if !route(path) || bytes.iter().find(|c|!c.is_ascii_whitespace())!=Some(&b'{'){return Err(Fault::Invalid);}
    if path=="/api/clips/skip-next" {serde_json::from_slice::<Empty>(bytes).map_err(|_|Fault::Invalid)?;return Ok(Request::Skip);}
    let (id,op)=path.trim_start_matches("/api/clips/").split_once('/').ok_or(Fault::Invalid)?;
    let id=crate::query::number(id,1,i64::MAX).map_err(|_|Fault::Invalid)?;
    if op=="copy" {
        let b:Copy=serde_json::from_slice(bytes).map_err(|_|Fault::Invalid)?;
        Ok(Request::Copy(id,b.plain))
    }else{
        let b:CopyResult=serde_json::from_slice(bytes).map_err(|_|Fault::Invalid)?;
        if !allowed_text(&b.text){return Err(Fault::Invalid);}
        Ok(Request::CopyResult(id,b.text))
    }
}
