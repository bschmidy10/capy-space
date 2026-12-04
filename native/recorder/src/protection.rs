use crate::{raster::Raster, Result, Skip};
use serde_json::Value;

fn iban(text: &str) -> bool {
    let bytes = text.as_bytes();
    for (i, &first) in bytes.iter().enumerate() {
        if !first.is_ascii_alphabetic() ||
                i > 0 && bytes[i - 1].is_ascii_alphanumeric() {
            continue;
        }
        let candidate = &bytes[i..];
        if candidate.len() < 15 || !candidate[1].is_ascii_alphabetic() ||
                !candidate[2..4].iter().all(u8::is_ascii_digit) {
            continue;
        }
        let mut account = Vec::with_capacity(34);
        for (n, &c) in candidate.iter().enumerate() {
            if c == b' ' { continue; }
            if !c.is_ascii_alphanumeric() || account.len() == 34 { break; }
            account.push(c.to_ascii_uppercase());
            if account.len() < 15 ||
                    candidate.get(n + 1).is_some_and(u8::is_ascii_alphanumeric)
                {
                continue;
            }
            let mut rem = 0u32;
            for &c in account[4..].iter().chain(&account[..4]) {
                if c.is_ascii_digit() {
                    rem = (rem * 10 + u32::from(c - b'0')) % 97;
                } else { rem = (rem * 100 + u32::from(c - b'A' + 10)) % 97; }
            }
            if rem == 1 { return true; }
        }
    }
    false
}
const LABELS: &[&str] =
    &["password", "passwd", "pwd", "passcode", "passphrase", "secret",
                "apikey", "api-key", "api_key", "accesstoken", "access-token",
                "access_token"];
fn is_label(part: &str) -> bool {
    LABELS.iter().any(|name| part.ends_with(name))
}
fn dangling_label(line: &str) -> bool {
    let compact: String =
        line.chars().filter(|c|
                        !c.is_whitespace()).flat_map(char::to_lowercase).collect();
    compact.strip_suffix([':', '=']).is_some_and(is_label)
}
pub(crate) fn sensitive(text: &str) -> bool {
    let lower = text.to_lowercase();
    let compact: String =
        lower.chars().filter(|c| !c.is_whitespace()).collect();
    if ["capyspace", "capyhere",
                        "privatekey-----"].iter().any(|prefix|
                compact.contains(prefix)) {
        return true;
    }
    for (prefix, min) in
        [("sk-", 20), ("ghp_", 30), ("gho_", 30), ("ghu_", 30), ("ghs_", 30),
                ("ghr_", 30), ("github_pat_", 40), ("akia", 16),
                ("xoxa-", 10), ("xoxb-", 10), ("xoxp-", 10), ("xoxr-", 10),
                ("xoxs-", 10), ("aiza", 35), ("glpat-", 20), ("eyj", 10)] {
        for (at, _) in lower.match_indices(prefix) {
            let before = &lower.as_bytes()[..at];
            if before.last().is_some_and(|c|
                        c.is_ascii_alphanumeric() || *c == b'_') {
                continue;
            }
            let tail = &lower.as_bytes()[at + prefix.len()..];
            if tail.iter().take_while(|c|
                                c.is_ascii_alphanumeric() ||
                                    matches!(c,b'-'|b'_'|b'.')).count() >= min {
                return true;
            }
        }
    }
    if lower.as_bytes().windows(11).any(|s|
                s[3] == b'-' && s[6] == b'-' &&
                    s[..3].iter().chain(&s[4..6]).chain(&s[7..]).all(u8::is_ascii_digit))
        {
        return true;
    }
    if compact.split_inclusive([':',
                        '=']).any(|p|
                p.strip_suffix([':', '=']).is_some_and(is_label)) {
        return true;
    }
    if lower.split(|c: char|
                    !(c.is_ascii_digit() || c.is_whitespace() ||
                                c ==
                                    '-')).any(|part|
                {
                    let digits =
                        part.bytes().filter(u8::is_ascii_digit).count();
                    digits >= 13 || (digits == 9 && part.contains('-'))
                }) {
        return true;
    }
    iban(text)
}

pub(crate) fn redact(raster: &mut Raster, lines: &Value) -> Result<String> {
    let mut output = Vec::new();
    for line in lines.as_array().ok_or(Skip::Ocr)? {
        let text = line["text"].as_str().ok_or(Skip::Ocr)?;
        if !sensitive(text) { output.push(text.to_owned()); continue; }
        // A PEM body or a credential on the following line cannot be localized
        // by the geometry of its label. Drop the entire image in that case.
        if text.contains("-----") || dangling_label(text) {
            return Err(Skip::Sensitive);
        }
        let words = line["words"].as_array().ok_or(Skip::Sensitive)?;
        let mut joined = String::new();
        let (mut top, mut bottom) = (raster.height(), 0);
        for w in words {
            let word = w["text"].as_str().ok_or(Skip::Sensitive)?;
            joined.extend(word.chars().filter(|c| !c.is_whitespace()));
            let val =
                |k: &str|
                    w[k].as_f64().filter(|n|
                                n.is_finite()).ok_or(Skip::Sensitive);
            let (x, y, width, height) =
                (val("x")?, val("y")?, val("w")?, val("h")?);
            if x < 0. || y < 0. || width <= 0. || height <= 0. ||
                        x + width > f64::from(raster.width()) ||
                    y + height > f64::from(raster.height()) {
                return Err(Skip::Sensitive);
            }
            let padding = (height * 0.2).ceil().max(3.);
            top = top.min((y - padding).floor().max(0.) as u32);
            bottom =
                bottom.max((y + height +
                                        padding).ceil().min(f64::from(raster.height())) as u32);
        }
        if top >= bottom ||
                !text.chars().filter(|c|
                                !c.is_whitespace()).eq(joined.chars()) {
            return Err(Skip::Sensitive);
        }
        // Cover the entire horizontal band so punctuation and spacing between OCR
        // words cannot expose credential fragments. The thumbnail uses this raster.
        raster.cover([0, top, raster.width(), bottom]);
        output.push("[redacted]".to_owned());
    }
    let public = output.join("\n");
    if sensitive(&public) || sensitive(&output.join("")) {
        return Err(Skip::Sensitive);
    }
    Ok(public)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn complete_word_geometry_hides_pixels_and_keeps_public_text() {
        let mut r = Raster::new(50, 28, vec![255;50*28*4]).unwrap();
        let line =
            json!({"text":"password: fake","words":[{"text":"password:","x":1,"y":10,"w":24,"h":5},
                    {"text":"fake","x":28,"y":10,"w":10,"h":5}]});
        let v = json!([{"text":"Orchard schedule"},line]);
        assert_eq!(redact(&mut r,&v).unwrap(),"Orchard schedule\n[redacted]");
        for x in 0..50 {
            assert_eq!(&r.bgra()[(12*50+x)*4..(12*50+x)*4+4],&[40,34,32,255]);
        }
        assert_eq!(r.bgra()[0],255);
        for v in
            [json!([{"text":"password: fake","words":[]}]),
                    json!([{"text":"password:"},{"text":"fake"}]),
                    json!([{"text":"-----BEGIN PRIVATE KEY-----"},{"text":"fake"}])]
            {
            assert_eq!(redact(&mut r,&v),Err(Skip::Sensitive));
        }
    }
    #[test]
    fn routine_versions_dates_and_words_survive() {
        for public in
            ["Version 1.24.630", "Slovakia opened on 26 November 2026",
                    "Phase 24 begins Monday"] {
            assert!(!sensitive(public));
        }
    }
}
