//! Per-recording ASR assembly. The host owns the model, clock and destinations.
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

mod ffi;

const MAX_PENDING: usize = 16_384;
const MAX_TEXT: usize = 16 * 1024 * 1024;
const MAX_ROWS: usize = 65_536;

#[derive(Clone, Copy, Debug, PartialEq, Deserialize)]
#[serde(rename_all="lowercase")]
enum Source { Mic, System }

#[derive(Deserialize)]
#[serde(tag="op", rename_all="snake_case", deny_unknown_fields)]
enum Event {
    Ingest { source: Source, frames: u32, now: u64, gap: bool },
    Token { source: Source, text: String, now: u64 },
    Tick { source: Source, now: u64 },
    Finish { source: Source, now: u64 },
    Snapshot { metadata: Value },
}

#[derive(Default)]
struct Track {
    fed: u64,
    first: Option<u64>,
    buffer: String,
    last_word: u64,
    last_lang: Option<String>,
    since_rotation: u64,
}

#[derive(Clone, Serialize)]
struct Row { who: &'static str, t: f64, text: String }

#[derive(Default, Serialize)]
struct Update {
    partial: String,
    finals: Vec<(String, Option<String>)>,
    edits: Vec<(usize, bool, Option<Row>)>,
    rotate: bool,
}

struct Task {
    caption: bool,
    sources: u32,
    tracks: [Track; 2],
    rows: Vec<Row>,
    bytes: usize,
}

fn tag(text: &str) -> Option<(usize, usize, String)> {
    for (start, _) in text.match_indices('<') {
        let tail = &text[start + 1..];
        let Some(end) = tail.get(..tail.len().min(8)).and_then(|s| s.find('>'))
            .or_else(|| tail.as_bytes().iter().take(8).position(|&c| c == b'>')) else { continue };
        let name = &tail[..end];
        let (lang, region) = name.split_once('-').map_or((name, None), |(l,r)| (l,Some(r)));
        if (2..=3).contains(&lang.len()) && lang.bytes().all(|c| c.is_ascii_lowercase())
            && region.is_none_or(|r| (2..=4).contains(&r.len()) && r.bytes().all(|c| c.is_ascii_alphanumeric())) {
            return Some((start, start + end + 2, lang.to_owned()));
        }
    }
    None
}

impl Track {
    fn finish(&mut self, parts: &mut Vec<(u64,String,Option<String>)>) {
        let text = self.buffer.split_whitespace().collect::<Vec<_>>().join(" ");
        if text.chars().any(char::is_alphabetic) {
            parts.push((self.first.unwrap_or(0), text, self.last_lang.clone()));
        }
        self.buffer.clear();
        self.first = None;
    }

    fn token(&mut self, text: String, now: u64, caption: bool, parts: &mut Vec<(u64,String,Option<String>)>) -> Result<(), ()> {
        if self.buffer.len() + text.len() > MAX_PENDING { return Err(()); }
        let start_frame = self.fed.saturating_sub(16_000);
        self.first.get_or_insert(start_frame);
        self.last_word = now;
        self.buffer.push_str(&text);
        while let Some((start,end,language)) = tag(&self.buffer) {
            let rest = self.buffer.split_off(end);
            self.buffer.truncate(start);
            self.last_lang = Some(language);
            self.finish(parts);
            self.buffer = rest;
            if !self.buffer.trim().is_empty() { self.first = Some(start_frame); }
        }
        if caption && self.buffer.chars().count() > 240 {
            if let Some(cut) = [". ", "? ", "! "].iter().filter_map(|s| self.buffer.rfind(s)).max() {
                if self.buffer[..cut].chars().count() > 40 {
                    let rest = self.buffer.split_off(cut+2);
                    self.finish(parts);
                    self.buffer = rest;
                    self.first = Some(start_frame);
                }
            }
        }
        Ok(())
    }
}

// Match Python SequenceMatcher's longest contiguous blocks, including its frequent-character
// rule for long strings. Meetings compare only the last twelve nearby opposite-speaker rows.
fn echo(a: &str, b: &str) -> bool {
    use std::collections::HashMap;
    let a: Vec<_> = a.to_lowercase().chars().collect();
    let b: Vec<_> = b.to_lowercase().chars().collect();
    if a == b { return true; }
    let needed = (a.len() + b.len()) * 3;
    if a.len().min(b.len()) * 10 <= needed { return false; }
    let mut positions = HashMap::<char,Vec<usize>>::new();
    for (i,c) in b.iter().enumerate() { positions.entry(*c).or_default().push(i); }
    if b.len() >= 200 { positions.retain(|_, v| v.len() <= 1 + b.len()/100); }
    let mut ranges = vec![(0,a.len(),0,b.len())];
    let mut matches = 0;
    while let Some((lo,hi,left,right)) = ranges.pop() {
        let (mut ai,mut bi,mut best) = (lo,left,0);
        let mut prev = HashMap::<usize,usize>::new();
        for (i,c) in a.iter().enumerate().take(hi).skip(lo) {
            let mut next = HashMap::new();
            if let Some(js) = positions.get(c) {
                for &j in &js[js.partition_point(|&j| j < left)..] {
                    if j >= right { break; }
                    let k = 1 + j.checked_sub(1).and_then(|n| prev.get(&n)).copied().unwrap_or(0);
                    next.insert(j,k);
                    if k > best { (ai,bi,best) = (i+1-k,j+1-k,k); }
                }
            }
            prev = next;
        }
        while ai>lo && bi>left && a[ai-1]==b[bi-1] { ai-=1;bi-=1;best+=1; }
        while ai+best<hi && bi+best<right && a[ai+best]==b[bi+best] {best+=1;}
        if best == 0 { continue; }
        matches += best;
        if matches*10 > needed { return true; }
        if ai>lo && bi>left { ranges.push((lo,ai,left,bi)); }
        if ai+best<hi && bi+best<right {ranges.push((ai+best,hi,bi+best,right));}
    }
    false
}

enum Reply { Json(Value), Encrypted(Vec<u8>) }

impl Task {
    fn new(caption: bool, sources: u32) -> Result<Self, ()> {
        if !(1..=3).contains(&sources) || (caption && sources==3) {return Err(());}
        Ok(Self { caption, sources, tracks: Default::default(), rows: vec![], bytes: 0 })
    }

    fn add(&mut self, row: Row, update: &mut Update) -> Result<(), ()> {
        if self.sources == 3 {
            for i in (self.rows.len().saturating_sub(12)..self.rows.len()).rev() {
                let old = &self.rows[i];
                if old.who != row.who && (old.t-row.t).abs()<12.0 && echo(&old.text,&row.text) {
                    if row.who=="You" {return Ok(());}
                    self.bytes -= self.rows.remove(i).text.len();
                    update.edits.push((i,true,None));
                    break;
                }
            }
        }
        if self.rows.len()>=MAX_ROWS || self.bytes+row.text.len()>MAX_TEXT {return Err(());}
        let i = self.rows.partition_point(|r| r.t <= row.t);
        self.bytes += row.text.len();
        update.edits.push((i,false,Some(row.clone())));
        self.rows.insert(i,row);
        Ok(())
    }

    fn apply(&mut self, event: Event) -> Result<Reply, ()> {
        let (source,now) = match &event {
            Event::Snapshot { metadata } => {
                if self.caption {return Err(());}
                let mut m = metadata.as_object().ok_or(())?.clone();
                if m.contains_key("segments") { return Err(()); }
                m.insert("segments".into(), json!(self.rows));
                let raw=serde_json::to_vec(&m).map_err(|_| ())?;
                return Ok(Reply::Encrypted(capy_storage::dpapi::protect(&raw).map_err(|_| ())?));
            }
            Event::Token{source,now,..} | Event::Tick{source,now} | Event::Ingest{source,now,..}
                | Event::Finish{source,now} => (*source,*now)
        };
        let i=usize::from(source==Source::System);
        if self.sources & (1 << i)==0 {return Err(());}
        let track=&mut self.tracks[i];
        let mut update=Update::default();
        let mut parts=Vec::new();
        match event {
            Event::Token{text,..} => track.token(text,now,self.caption,&mut parts)?,
            Event::Finish{..} => track.finish(&mut parts),
            Event::Tick{..} | Event::Ingest{..} => {
                if let Event::Ingest{frames,gap,..}=event {
                    if !(1..=16000).contains(&frames) {return Err(());}
                    if gap {track.finish(&mut parts);}
                    track.fed=track.fed.checked_add(u64::from(frames)).ok_or(())?;
                }
                if now.saturating_sub(track.last_word)>1500 {
                    track.finish(&mut parts);
                    if !self.caption && now.saturating_sub(track.since_rotation)>600_000 {
                        update.rotate=true; track.since_rotation=now;
                    }
                }
            }
            Event::Snapshot{..} => unreachable!()
        }
        update.partial=track.buffer.trim().to_owned();
        for (frame,text,lang) in parts {
            if self.caption {update.finals.push((text,lang));}
            else {
                let who=if i==1 {"Others"} else if self.sources==3 {"You"} else {"Speaker"};
                let t=((frame as f64/1600.0).round_ties_even())/10.0;
                self.add(Row{who,t,text},&mut update)?;
            }
        }
        Ok(Reply::Json(json!(update)))
    }
}
