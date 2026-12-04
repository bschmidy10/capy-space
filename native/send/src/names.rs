//! Windows component validation and Python-compatible NFC followed by full case folding.
use crate::unicode14 as u;
use std::cmp::Ordering;

fn in_ranges(ch: char, ranges: &[(u32,u32)]) -> bool {
    let cp = ch as u32;
    ranges.binary_search_by(|&(lo,hi)| {
        if cp < lo { Ordering::Greater } else if cp > hi { Ordering::Less } else { Ordering::Equal }
    }).is_ok()
}

pub(crate) fn other(ch: char) -> bool { in_ranges(ch,u::OTHER) }
pub(crate) fn decimal(ch: char) -> bool { in_ranges(ch,u::DECIMAL) }

fn mapping<K: Ord, V: Copy>(table: &[(K,V)], key: K) -> Option<V> {
    table.binary_search_by(|(k,_)| k.cmp(&key)).ok().map(|i| table[i].1)
}

pub fn safe_name(name: &str) -> bool {
    if name.is_empty() || name.len() > 200 || name.starts_with('.') || name.ends_with(['.', ' '])
        || name.chars().any(|c| "<>:\"/\\|?*".contains(c) || other(c)) { return false; }
    let stem = name.split('.').next().unwrap_or("").trim_end_matches(' ').to_uppercase();
    if matches!(stem.as_str(),"CON"|"AUX"|"PRN"|"NUL"|"CONIN$"|"CONOUT$") { return false; }
    !matches!(stem.strip_prefix("COM").or_else(||stem.strip_prefix("LPT")),
              Some("1"|"2"|"3"|"4"|"5"|"6"|"7"|"8"|"9"|"¹"|"²"|"³"))
}

const S: u32 = 0xac00;
const L: u32 = 0x1100;
const V: u32 = 0x1161;
const T: u32 = 0x11a7;
const N: u32 = 21*28;
const COUNT: u32 = 19*N;

fn decompose(c: char, out: &mut Vec<char>) {
    let cp = c as u32;
    if (S..S+COUNT).contains(&cp) {
        let s = cp-S;
        out.push(char::from_u32(L+s/N).unwrap());
        out.push(char::from_u32(V+(s%N)/28).unwrap());
        if s%28 != 0 { out.push(char::from_u32(T+s%28).unwrap()); }
    } else if let Some(seq) = mapping(u::DECOMP,cp) {
        for part in seq.chars() { decompose(part,out); }
    } else { out.push(c); }
}

fn compose(a: char,b: char) -> Option<char> {
    let (a,b) = (a as u32,b as u32);
    if (L..L+19).contains(&a) && (V..V+21).contains(&b) {
        return char::from_u32(S+(a-L)*N+(b-V)*28);
    }
    if (S..S+COUNT).contains(&a) && (a-S)%28==0 && (T+1..T+28).contains(&b) {
        return char::from_u32(a+b-T);
    }
    char::from_u32(mapping(u::COMPOSE,(u64::from(a)<<21)|u64::from(b))?)
}

/// Equivalent to unicodedata.normalize("NFC", name).casefold() for accepted filenames.
pub fn name_key(name: &str) -> Option<String> {
    if !safe_name(name) { return None; }
    if name.is_ascii() { return Some(name.to_ascii_lowercase()); }
    let mut parts = Vec::new();
    for ch in name.chars() { decompose(ch,&mut parts); }
    let class = |c:char| mapping(u::CCC,c as u32).unwrap_or(0);
    // Stable canonical ordering within each starter segment, including initial non-starters.
    for i in 1..parts.len() {
        let cc = class(parts[i]);
        if cc == 0 {continue;}
        let mut j=i;
        while j>0 && class(parts[j-1])>cc { parts.swap(j,j-1); j-=1; }
    }
    let mut nfc = Vec::new();
    let mut starter: Option<usize> = None;
    let mut last = 0;
    for ch in parts {
        let cc = class(ch);
        if let Some(i) = starter {
            if last == 0 || last < cc {
                if let Some(c) = compose(nfc[i],ch) { nfc[i]=c; continue; }
            }
        }
        if cc==0 { starter=Some(nfc.len()); }
        nfc.push(ch);
        last=cc;
    }
    let mut key=String::new();
    for ch in nfc {
        if let Some(s) = mapping(u::FOLD,ch as u32) { key.push_str(s); } else { key.push(ch); }
    }
    Some(key)
}
