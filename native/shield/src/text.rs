//! Deterministic typed-text rules from shieldredaction.py. Offsets count Unicode
//! scalar values, as Python str does for the validated input. These five rules
//! complement the caller's other detectors. A result is local review material.
mod detectors;
mod matcher;
mod rules;

use crate::{word_ranges::WORD_RANGES, Error};
use serde::Serialize;

pub const MAX_CHARS: usize = 12_000;
pub const MAX_EXTRA_SPANS: usize = MAX_CHARS * 4;
const MARK: &str = "[redacted]";

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind { Email, PrivateKey, Authorization, HomePath, QuotedSecret,
    Name, Address, SpokenEmail, Phone, Url, Ip, Card, Iban, Id, Key, Password, AppName }

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct Detection {
    pub start: usize,
    pub end: usize,
    pub kind: Kind,
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct RedactedText {
    pub text: String,
    pub count: usize,
}

fn word(c: char) -> bool {
    if c.is_ascii() { return c.is_ascii_alphanumeric() || c == '_'; }
    let n = c as u32;
    let i = WORD_RANGES.partition_point(|&(_, last)| last < n);
    WORD_RANGES.get(i).is_some_and(|&(first, _)| first <= n)
}

// Python re.I folds these four extra codepoints into ASCII letter classes.
fn ascii_fold(c: char) -> char {
    match c {
        'İ' | 'ı' => 'i',
        'ſ' => 's',
        'K' => 'k',
        _ => c.to_ascii_lowercase(),
    }
}

fn at(s: &[char], pos: usize, literal: &str, insensitive: bool) -> bool {
    debug_assert!(literal.is_ascii());
    let Some(part) = s.get(pos..pos + literal.len()) else { return false };
    part.iter().zip(literal.bytes()).all(|(&c, b)| {
        (if insensitive { ascii_fold(c) } else { c }) == char::from(b)
    })
}

fn boundary(s: &[char], start: usize) -> bool {
    start == 0 || !word(s[start - 1])
}

fn take(s: &[char], mut p: usize, accept: impl Fn(char) -> bool) -> usize {
    while s.get(p).is_some_and(|&c| accept(c)) { p += 1; }
    p
}

fn has_data_prefix(s: &[char]) -> bool {
    let mime = |c| word(c) || matches!(c, '.' | '+' | '/' | '-');
    for i in 0..s.len() {
        if !at(s, i, "data:", true) || !boundary(s, i) { continue; }
        let mut p = take(s, i + 5, mime);
        while s.get(p) == Some(&';') {
            let end = take(s, p + 1, |c| mime(c) || c == '=');
            if end == p + 1 { break; }
            p = end;
        }
        if s.get(p) == Some(&',') { return true; }
    }
    false
}

fn checked_chars(text: &str) -> Result<Vec<char>, Error> {
    if text.len() > MAX_CHARS * 4 { return Err(Error::InvalidRequest); }
    let chars: Vec<_> = text.chars().collect();
    if chars.len() > MAX_CHARS || chars.iter().any(|&c| matches!(c,
        '\0'..='\x08' | '\x0b'..='\x0c' | '\x0e'..='\x1f' | '\x7f'..='\u{9f}' |
        '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}' | '\u{200b}' | '\u{2060}' | '\u{feff}'
    )) || has_data_prefix(&chars) { return Err(Error::InvalidRequest); }
    Ok(chars)
}

fn emails(s: &[char], hits: &mut Vec<Detection>) {
    let local = |c| word(c) || ".!#$%&'*+/=?^{}|~-".contains(c);
    let label = |c| word(c) || c == '-';
    let mut cursor = 0;
    let mut i = 0;
    while i < s.len() {
        if s[i] != '@' { i += 1; continue; }
        let mut start = i;
        let floor = cursor.max(i.saturating_sub(72));
        while start > floor && local(s[start - 1]) { start -= 1; }
        let first = take(s, i + 1, label);
        if start < i && first > i + 1 {
            let mut end = first;
            while s.get(end) == Some(&'.') && s.get(end + 1).is_some_and(|&c| label(c)) {
                end = take(s, end + 1, label);
            }
            if end > first {
                hits.push(Detection { start, end, kind: Kind::Email });
                cursor = end;
                i = end;
                continue;
            }
        }
        i += 1;
    }
}

// Return (sensitive start, match end). Quoted secrets keep their public label.
fn private_key(s: &[char], start: usize) -> Option<(usize, usize)> {
    const OPEN: &str = "-----BEGIN ";
    const KEY: &str = "PRIVATE KEY";
    if !at(s, start, OPEN, false) { return None; }
    let label = start + OPEN.len();
    let dash = take(s, label, |c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == ' ');
    if dash < label + KEY.len() || !at(s, dash - KEY.len(), KEY, false) || !at(s, dash, "-----", false) {
        return None;
    }
    let body = dash + 5;
    let mut close: Vec<_> = "-----END ".chars().collect();
    close.extend_from_slice(&s[label..dash]);
    close.extend(['-'; 5]);
    let end = match s[body..].windows(close.len()).position(|w| w == close) {
        Some(i) => body + i + close.len(),
        // Python's $ can match immediately before a single terminal LF.
        None if s.last() == Some(&'\n') => s.len() - 1,
        None => s.len(),
    };
    Some((start, end))
}

fn authorization(s: &[char], start: usize) -> Option<(usize, usize)> {
    if !boundary(s, start) { return None; }
    let keyword = ["bearer", "basic"].into_iter().find(|k| at(s, start, k, true))?;
    let after = start + keyword.len();
    let token = take(s, after, char::is_whitespace);
    if after == token { return None; }
    let end = take(s, token, |c| ascii_fold(c).is_ascii_alphanumeric() || ".+/_=~-".contains(c));
    (end - token >= 6).then_some((start, end))
}

fn home(s: &[char], start: usize) -> Option<(usize, usize)> {
    let slash = |c: &char| matches!(c, '/' | '\\');
    let user = if at(s, start, "/users/", true) { start + 7 }
        else if at(s, start, "/home/", true) { start + 6 }
        else {
            if !ascii_fold(s[start]).is_ascii_alphabetic() || s.get(start + 1) != Some(&':') ||
                !s.get(start + 2).is_some_and(slash) || !boundary(s, start) { return None; }
            let folder = start + 3;
            let name = ["users", "documents and settings"].into_iter().find(|n| at(s, folder, n, true))?;
            let sep = folder + name.len();
            if !s.get(sep).is_some_and(slash) { return None; }
            sep + 1
        };
    let end = take(s, user, |c| !c.is_whitespace() && !"/\\\"'<>".contains(c));
    (end > user).then_some((start, end))
}

fn secret_label(s: &[char], start: usize) -> Option<usize> {
    for name in ["password", "passwd", "pwd", "passphrase", "secret"] {
        if at(s, start, name, true) { return Some(start + name.len()); }
    }
    for (prefix, suffix) in [("api", "key"), ("access", "token")] {
        if at(s, start, prefix, true) {
            let mut p = start + prefix.len();
            if matches!(s.get(p), Some(' ' | '_' | '-')) { p += 1; }
            if at(s, p, suffix, true) { return Some(p + suffix.len()); }
        }
    }
    None
}

fn quoted_secret(s: &[char], start: usize) -> Option<(usize, usize)> {
    if !boundary(s, start) { return None; }
    let separator = take(s, secret_label(s, start)?, char::is_whitespace);
    if !matches!(s.get(separator), Some(':' | '=')) { return None; }
    let open = take(s, separator + 1, char::is_whitespace);
    let &quote = s.get(open)?;
    if !matches!(quote, '"' | '\'') { return None; }
    let close = take(s, open + 1, |c| c != quote && c != '\r' && c != '\n');
    (s.get(close) == Some(&quote)).then_some((open, close + 1))
}

fn structured(s: &[char]) -> Vec<Detection> {
    let mut hits = Vec::new();
    emails(s, &mut hits);
    type Matcher = fn(&[char], usize) -> Option<(usize, usize)>;
    let rules: [(Kind, Matcher); 4] = [(Kind::PrivateKey, private_key), (Kind::Authorization, authorization),
                                       (Kind::HomePath, home), (Kind::QuotedSecret, quoted_secret)];
    for (kind, rule) in rules {
        let mut i = 0;
        while i < s.len() {
            if let Some((start, end)) = rule(s, i) {
                hits.push(Detection { start, end, kind });
                i = end;
            } else {
                i += 1;
            }
        }
    }
    hits
}

/// The ported structured detectors only. The caller supplies remaining rule
/// spans to redact_for_review before displaying an editable local draft.
pub fn detect_structured(text: &str) -> Result<Vec<Detection>, Error> {
    Ok(structured(&checked_chars(text)?))
}

pub fn redact_for_review(text: &str, extra: &[(usize, usize)]) -> Result<RedactedText, Error> {
    if extra.len() > MAX_EXTRA_SPANS { return Err(Error::InvalidRequest); }
    let s = checked_chars(text)?;
    mask_detections(text, &s, structured(&s), extra)
}

/// Run all deterministic typed-review rules. Contextual model findings and
/// final human review remain separate steps.
pub fn detect_all(text: &str) -> Result<Vec<Detection>, Error> {
    let chars = checked_chars(text)?;
    all(&chars)
}

fn all(chars: &[char]) -> Result<Vec<Detection>, Error> {
    let mut detections = detectors::remaining(chars)?;
    detections.extend(structured(chars));
    Ok(detections)
}

pub fn review_text(text: &str) -> Result<RedactedText, Error> {
    let chars = checked_chars(text)?;
    mask_detections(text, &chars, all(&chars)?, &[])
}

fn mask_detections(text: &str, s: &[char], detections: Vec<Detection>, extra: &[(usize,usize)]) -> Result<RedactedText,Error> {
    let mut spans = extra.to_vec();
    spans.extend(detections.into_iter().map(|d| (d.start, d.end)));
    spans.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::new();
    for (start, end) in spans {
        if start > end || end > s.len() { return Err(Error::InvalidRequest); }
        let mut trim = end;
        while trim > start && ".,;:!?".contains(s[trim - 1]) { trim -= 1; }
        if end == start || (trim - start == MARK.len() && at(&s, start, MARK, false)) { continue; }
        if let Some(last) = merged.last_mut() {
            if start <= last.1 {
                last.1 = last.1.max(end);
                continue;
            }
        }
        merged.push((start, end));
    }
    let mut result = String::with_capacity(text.len());
    let mut pos = 0;
    for &(start, end) in &merged {
        result.extend(&s[pos..start]);
        result.push_str(MARK);
        pos = end;
    }
    result.extend(&s[pos..]);
    Ok(RedactedText { text: result, count: merged.len() })
}
