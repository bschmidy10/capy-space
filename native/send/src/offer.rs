use crate::names::{decimal, name_key, other};
use serde_json::Value;
use std::collections::{BTreeMap,BTreeSet};
use std::net::Ipv4Addr;

pub const MAX_BODY: usize = 128 * 1024;
pub const MAX_FILE: u64 = 256 * 1024 * 1024;
pub const MAX_BATCH: usize = 32;
pub const MAX_INBOX: u64 = 1024 * 1024 * 1024;
pub const MAX_COUNT: usize = 512;
pub const FREE_RESERVE: u64 = 8 * 1024 * 1024;

/// Host snapshot of this inbox under its receive lock. Include partial files and other entries.
#[derive(Clone,Copy)]
pub struct InboxUsage {
    pub bytes: u64,
    pub count: usize,
    pub free: u64,
}

pub fn fits_inbox(files: &Files, usage: InboxUsage) -> bool {
    let proposed: u64 = files.values().map(FileSpec::size).sum();
    usage.count.checked_add(files.len()).is_some_and(|n| n <= MAX_COUNT)
        && usage.bytes.checked_add(proposed).is_some_and(|n| n <= MAX_INBOX)
        && proposed.checked_add(FREE_RESERVE).is_some_and(|n| n <= usage.free)
}

#[derive(Debug,Clone,Copy,PartialEq,Eq)]
pub enum Invalid { Address, Scope, Port, Json, Info, Count, Id, Name, Size, Digest, Duplicate }

pub fn address(text: &str) -> Result<Ipv4Addr,Invalid> {
    let ip: Ipv4Addr = text.parse().map_err(|_| Invalid::Address)?;
    match ip.octets() {
        [10|127,..] | [172,16..=31,..] | [192,168,..] => Ok(ip),
        _ => Err(Invalid::Scope),
    }
}

pub fn port(text: &str) -> Result<u16,Invalid> {
    if text.is_empty() || text.len()>5 || !text.bytes().all(|b| b.is_ascii_digit()) {
        return Err(Invalid::Port);
    }
    text.parse::<u16>().ok().filter(|p| *p != 0).ok_or(Invalid::Port)
}

pub fn digest_hex(text: &str) -> Result<[u8;32],Invalid> {
    if text.len()!=64 || !text.bytes().all(|b|b.is_ascii_hexdigit()) {return Err(Invalid::Digest);}
    let mut bytes=[0;32];
    for (i,b) in bytes.iter_mut().enumerate() {
        *b=u8::from_str_radix(&text[2*i..2*i+2],16).map_err(|_|Invalid::Digest)?;
    }
    Ok(bytes)
}

#[derive(Clone,Debug)]
pub struct FileSpec { pub(crate) name: String, size:u64, sha256:Option<[u8;32]> }
impl FileSpec {
    pub fn name(&self) -> &str { &self.name }
    pub fn size(&self) -> u64 { self.size }
    pub fn sha256(&self) -> Option<[u8;32]> { self.sha256 }
}

pub type Files = BTreeMap<String,FileSpec>;

/// An additional host exclusion can only reject a candidate. It never overrides Windows rules.
pub fn file_specs(value:&Value, mut excluded:impl FnMut(&str)->bool) -> Result<Files,Invalid> {
    let items=value.as_object().ok_or(Invalid::Count)?;
    if !(1..=MAX_BATCH).contains(&items.len()) {return Err(Invalid::Count);}
    let mut seen=BTreeSet::new();
    let mut total=0;
    let mut files=Files::new();
    for (id,item) in items {
        if id.is_empty() || id.chars().count()>256 || item.get("id").and_then(Value::as_str)!=Some(id) {
            return Err(Invalid::Id);
        }
        let name=item.get("fileName").and_then(Value::as_str).ok_or(Invalid::Name)?;
        let key=name_key(name).ok_or(Invalid::Name)?;
        if excluded(name) {return Err(Invalid::Name);}
        let size=item.get("size").and_then(Value::as_u64).filter(|s| *s<=MAX_FILE).ok_or(Invalid::Size)?;
        let digest=match item.get("sha256") {
            None|Some(Value::Null) => None,
            Some(value) => Some(digest_hex(value.as_str().ok_or(Invalid::Digest)?)?),
        };
        total+=size;
        if total>MAX_FILE {return Err(Invalid::Size);}
        if !seen.insert(key) {return Err(Invalid::Duplicate);}
        files.insert(id.clone(),FileSpec{name:name.into(),size,sha256:digest});
    }
    Ok(files)
}

/// serde_json has already validated the grammar. Inspect each object key before accepting its
/// map, including escaped spellings and nested metadata which the protocol otherwise ignores.
fn unique_keys(raw:&[u8]) -> Result<(),Invalid> {
    let mut objects: Vec<BTreeSet<String>>=Vec::new();
    let mut i=0;
    while i<raw.len() {
        match raw[i] {
            b'{' => objects.push(BTreeSet::new()),
            b'}' => {objects.pop();}
            b'"' => {
                let start=i;
                i+=1;
                while raw[i]!=b'"' { if raw[i]==b'\\' {i+=1;} i+=1; }
                let mut next=i+1;
                while next<raw.len() && raw[next].is_ascii_whitespace() {next+=1;}
                if raw.get(next)==Some(&b':') {
                    let key=serde_json::from_slice(&raw[start..=i]).map_err(|_|Invalid::Json)?;
                    if !objects.last_mut().ok_or(Invalid::Json)?.insert(key) {return Err(Invalid::Json);}
                }
            }
            _ => {}
        }
        i+=1;
    }
    Ok(())
}

pub struct Offer { pub alias:String, pub files:Files }

pub fn parse_offer(raw:&[u8], excluded:impl FnMut(&str)->bool) -> Result<Offer,Invalid> {
    if raw.len()>MAX_BODY {return Err(Invalid::Json);}
    let body:Value=serde_json::from_slice(raw).map_err(|_|Invalid::Json)?;
    unique_keys(raw)?;
    let info=body.get("info").and_then(Value::as_object).ok_or(Invalid::Info)?;
    if info.get("protocol").is_some_and(|v| v.as_str()!=Some("https")) {return Err(Invalid::Info);}
    let version=match info.get("version") {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        _ => return Err(Invalid::Info),
    };
    let minor=version.strip_prefix("2.").ok_or(Invalid::Info)?;
    if !(1..=3).contains(&minor.chars().count()) || !minor.chars().all(decimal) {return Err(Invalid::Info);}
    let alias=info.get("alias").and_then(Value::as_str).ok_or(Invalid::Info)?;
    if alias.is_empty() || alias.chars().count()>100 || alias.chars().any(other) {return Err(Invalid::Info);}
    Ok(Offer{alias:alias.into(),files:file_specs(body.get("files").ok_or(Invalid::Count)?,excluded)?})
}
