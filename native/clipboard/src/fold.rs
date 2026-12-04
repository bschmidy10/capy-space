//! Match the Unicode 14 NFKC then full casefold keys already stored by Python 3.11.
use std::{collections::HashMap, sync::OnceLock};

#[derive(Default)]
struct Tables {
    decomposition: HashMap<char, String>,
    class: HashMap<char, u8>,
    fold: HashMap<char, String>,
    compose: HashMap<(char,char),char>,
}
fn tables() -> &'static Tables {
    static TABLE: OnceLock<Tables> = OnceLock::new();
    TABLE.get_or_init(|| {
        fn scalar(s: &str) -> char { char::from_u32(u32::from_str_radix(s,16).unwrap()).unwrap() }
        let mut result = Tables::default();
        for line in include_str!("unicode14.tsv").lines() {
            let mut cols = line.split('\t');
            let c = scalar(cols.next().unwrap());
            let sequence = |s:&str| s.split(',').map(scalar).collect::<String>();
            if let Some(v) = cols.next().filter(|s| !s.is_empty()) { result.decomposition.insert(c,sequence(v)); }
            if let Some(v) = cols.next().filter(|s| !s.is_empty()) { result.class.insert(c,v.parse().unwrap()); }
            if let Some(v) = cols.next().filter(|s| !s.is_empty()) { result.fold.insert(c,sequence(v)); }
            if let Some((a,b)) = cols.next().and_then(|s| s.split_once(',')) { result.compose.insert((scalar(a),scalar(b)),c); }
        }
        result
    })
}

const S: u32 = 0xac00;
const L: u32 = 0x1100;
const V: u32 = 0x1161;
const T: u32 = 0x11a7;

fn compose(a: char,b: char,tables: &Tables) -> Option<char> {
    let (x,y) = (a as u32,b as u32);
    if (L..L+19).contains(&x) && (V..V+21).contains(&y) {
        char::from_u32(S+((x-L)*21+y-V)*28)
    } else if (S..S+11172).contains(&x) && (x-S)%28 == 0 && (T+1..T+28).contains(&y) {
        char::from_u32(x+y-T)
    } else { tables.compose.get(&(a,b)).copied() }
}

pub(crate) fn whitespace(c: char) -> bool { c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c) }

pub(crate) fn key(input:&str) -> String {
    if input.is_ascii() { return input.to_ascii_lowercase(); }
    let tables = tables();
    let class = |c:char| tables.class.get(&c).copied().unwrap_or(0);
    let mut parts = Vec::new();
    for c in input.chars() {
        let n = c as u32;
        if (S..S+11172).contains(&n) {
            let s = n-S;
            parts.push(char::from_u32(L+s/588).unwrap());
            parts.push(char::from_u32(V+s%588/28).unwrap());
            if s%28 != 0 { parts.push(char::from_u32(T+s%28).unwrap()); }
        } else if let Some(seq) = tables.decomposition.get(&c) { parts.extend(seq.chars()); }
        else { parts.push(c); }
    }
    for segment in parts.split_mut(|c| class(*c)==0) { segment.sort_by_key(|c| class(*c)); }
    let mut normalized = Vec::new();
    let mut starter: Option<usize> = None;
    let mut last = 0;
    for c in parts {
        let cc = class(c);
        if let Some(i) = starter {
            if last==0 || last<cc {
                if let Some(joined) = compose(normalized[i],c,tables) { normalized[i]=joined; continue; }
            }
        }
        if cc==0 { starter = Some(normalized.len()); }
        normalized.push(c);
        last = cc;
    }
    let mut result = String::new();
    for c in normalized {
        if let Some(seq) = tables.fold.get(&c) { result.push_str(seq); } else { result.push(c); }
    }
    result
}
