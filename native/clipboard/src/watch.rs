use crate::{formats::{self,Consent,Format,HistoryFlag,Markers},image,transfer::{self,allowed_text,Fault,Item,Result},Kind,MAX_TEXT};
use serde_json::Value;
use std::time::Duration;

#[derive(Default)]
pub struct SkipNext { after:Option<u32>, ignored:Option<u32> }
impl SkipNext {
    pub fn arm(&mut self, seq:u32)->Result<()> {
        if seq==0{return Err(Fault::Unavailable);} self.after=Some(seq);Ok(())
    }
    pub fn consume(&mut self,seq:u32)->bool {
        if let Some(before)=self.after {
            if seq!=before && seq!=0 {self.after=None;self.ignored=Some(seq);}
            true
        } else {self.ignored==Some(seq)}
    }
}

#[derive(Debug,Clone,PartialEq,Eq)]
pub struct Foreground {
    pub hwnd:usize,pub pid:u32,pub tid:u32,pub birth:u64,pub exe:String,pub title:String,
}
impl Foreground {
    pub fn app(&self)->&str{self.exe.rsplit(['\\','/']).next().unwrap_or("")}
}
#[derive(Clone,PartialEq,Eq)]
pub struct Policy {
    pub history:bool,pub media:bool,pub images:bool,pub paused:bool,
    private:bool, apps:Vec<String>,titles:Vec<String>,sites:Vec<String>,
}
impl Policy {
    pub fn parse(config:&Value,state:&Value)->Result<Self>{
        if !config.is_object() || !state.is_object(){return Err(Fault::Denied);}
        let flag=|obj:&Value,k:&str,default:bool|obj.get(k).map_or(Ok(default),|v|v.as_bool().ok_or(Fault::Denied));
        let list=|k:&str,default:&[&str]|->Result<Vec<String>>{
            if let Some(v)=config.get(k){
                let a=v.as_array().filter(|a|a.len()<=4096).ok_or(Fault::Denied)?;
                a.iter().map(|s|s.as_str().filter(|s|s.len()<=4096).map(str::to_lowercase).ok_or(Fault::Denied)).collect()
            }else{Ok(default.iter().map(|s|s.to_lowercase()).collect())}
        };
        let media=flag(config,"clipboard_media",false)?;
        Ok(Self{history:flag(config,"clipboard_history",true)?,media,images:flag(config,"clipboard_images",media)?,
            paused:flag(state,"paused",false)?,private:flag(config,"exclude_private",true)?,
            apps:list("exclude_processes",&["ProtonPass.exe","Proton Pass.exe","KeePass.exe","KeePassXC.exe","1Password.exe","Bitwarden.exe",
                "LockApp.exe","CredentialUIBroker.exe","consent.exe","LogonUI.exe"])?,
            titles:list("exclude_title_keywords",&["InPrivate","Incognito","Private Browsing","Private window","Proton Pass","Bitwarden","1Password","KeePass","MyRecall"])?,
            sites:list("exclude_sites",&[])?})
    }
    pub fn admits(&self,fg:&Foreground)->bool{
        let app=fg.app().to_lowercase();let title=fg.title.to_lowercase();
        if !self.history||self.paused||fg.hwnd==0||fg.pid==0||fg.tid==0||fg.birth==0||app.is_empty()||title.trim().is_empty()||
            self.apps.contains(&app)||self.titles.iter().any(|s|title.contains(s))||
            ["capy space","capy here","myrecall"].iter().any(|s|title.contains(s))||
            ["lockapp.exe","credentialuibroker.exe","consent.exe","logonui.exe","capy-hub.exe","capy-overlay.exe"].contains(&app.as_str())||
            transfer::sensitive(&fg.title){return false;}
        let browser=["msedge.exe","chrome.exe","brave.exe","vivaldi.exe","opera.exe","opera_gx.exe","arc.exe","firefox.exe","thorium.exe",
            "chromium.exe","msedgewebview2.exe","iexplore.exe","waterfox.exe","librewolf.exe","floorp.exe","zen.exe"].contains(&app.as_str());
        !(browser && (self.private||!self.sites.is_empty()))
    }
    pub fn consent(&self)->Consent{Consent{text:self.history&&!self.paused,media:self.history&&!self.paused&&self.media,images:self.history&&!self.paused&&self.images}}
}

pub fn owner_is_source(fg:&Foreground,owner:(usize,u32))->bool {
    owner.0!=0 && owner.1!=0 && owner.1==fg.pid
}

pub trait Reader {
    fn open(&mut self)->bool;
    fn close(&mut self)->bool;
    fn permission(&self)->Result<()>;
    fn offered(&self,f:Format)->Result<bool>;
    fn bytes(&self,f:Format,max:usize)->Result<Vec<u8>>;
}
pub fn marker(excluded:bool,ignore:bool,data:Option<&[u8]>)->Result<()>{
    Markers{exclude_monitor:excluded,viewer_ignore:ignore,history:data.map_or(HistoryFlag::Absent,HistoryFlag::Data)}
        .check().map_err(|_|Fault::Denied)
}
enum Read { Final(Item), Image(Format,Vec<u8>), Rich(Vec<u8>,Option<String>) }

/// Caller binds current to the same grant, settings, foreground, owner and sequence for all representations.
pub fn snapshot(port:&mut impl Reader,consent:Consent,current:impl Fn()->bool)->Result<Item>{
    if !(consent.text||consent.media||consent.images){return Err(Fault::Denied);}
    let mut failed=Vec::new();
    loop {
        transfer::acquire(||port.open(),&current)?;
        let bytes=(||{
            if !current(){return Err(Fault::Changed);}port.permission()?;
            let mut offered=Vec::new();
            for f in [Format::FileDrop,Format::Html,Format::UnicodeText].into_iter().chain(formats::IMAGE_ORDER) {
                if !failed.contains(&f)&&port.offered(f)?{offered.push(f);}
            }
            let fmt=formats::preferred(consent,Markers::default(),&offered).map_err(|_|Fault::Invalid)?;
            if !failed.is_empty()&&!formats::IMAGE_ORDER.contains(&fmt){return Err(Fault::Invalid);}
            let plain=if offered.contains(&Format::UnicodeText){
                if !current(){return Err(Fault::Changed);}
                let raw=port.bytes(Format::UnicodeText,2*(MAX_TEXT+1))?;
                let s=formats::unicode_text(&raw).map_err(|_|Fault::Invalid)?;
                if s.trim().is_empty(){None}else if allowed_text(&s){Some(s)}else{return Err(Fault::Denied);}
            }else{None};
            if !current(){return Err(Fault::Changed);}
            match fmt{
                Format::FileDrop=>{
                    let raw=port.bytes(fmt,2*MAX_TEXT+1024)?;
                    let c=formats::capture_drop(&raw,&mut allowed_text).map_err(|_|Fault::Denied)?;
                    Ok(Read::Final(Item::from_clip(c)))
                }
                Format::UnicodeText=>Ok(Read::Final(Item{kind:Kind::Text,label:plain.ok_or(Fault::Invalid)?,payload:None})),
                Format::Html=>Ok(Read::Rich(port.bytes(fmt,512*1024)?,plain)),
                _=>{
                    let max=if matches!(fmt,Format::Bitmap|Format::Dib|Format::DibV5){crate::MAX_IMAGE_PIXELS as usize*4+4096}else{64*1024*1024};
                    // A malformed image representation can have a valid DIB/PNG sibling on the same publication.
                    Ok(Read::Image(fmt,port.bytes(fmt,max).unwrap_or_default()))
                }
            }
        })();
        if !port.close(){return Err(Fault::Unavailable);}
        if !current(){return Err(Fault::Changed);}
        let result=match bytes? {
            Read::Final(v)=>v,
            Read::Image(fmt,raw)=>match image::decode(fmt,&raw).and_then(|r|r.stored()){
                Ok(item)=>item,Err(_)=>{failed.push(fmt);continue;}
            },
            Read::Rich(raw,plain)=>match crate::html::capture(&raw,plain.as_deref()){
                Ok((label,payload))=>Item{kind:Kind::Rich,label,payload:Some(payload)},
                Err(Fault::Invalid) if consent.text && plain.is_some()=>Item{kind:Kind::Text,label:plain.unwrap(),payload:None},
                Err(e)=>return Err(e),
            }
        };
        return if current(){Ok(result)}else{Err(Fault::Changed)};
    }
}

pub const WAIT:Duration=Duration::from_millis(150);
