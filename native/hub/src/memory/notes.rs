//! Explicit notes written from Settings. Embeddings may be absent on a new install.
use super::{invalid, publish};
use capy_shield::text::{detect_all,Kind};
use serde_json::{json,Value};
use std::{io,path::Path,time::{SystemTime,UNIX_EPOCH}};

fn key(note:&str)->String {
    note.to_lowercase().chars().filter(|c|c.is_alphanumeric() || *c==' ').collect::<String>().trim().into()
}

fn safe_note(raw:&str)->Option<String>{
    let compact=raw.split(|ch:char|ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch))
        .filter(|s|!s.is_empty()).collect::<Vec<_>>().join(" ");
    let core=compact.trim_end_matches('.');
    if !(3..=300).contains(&core.chars().count()){return None;}
    // Match the existing memory-specific words and shared secret detector. A complete
    // private-key header is sensitive even when there is no end marker in this note.
    let words=core.to_lowercase();
    let normalized=words.split(|c:char|!c.is_alphanumeric() && c!='_').filter(|v|!v.is_empty()).collect::<Vec<_>>();
    if normalized.iter().any(|v|matches!(*v,"password"|"passcode"|"ssn")) ||
        normalized.windows(2).any(|w|matches!(w,["pin","code"]|["social","security"])) ||
        core.contains("-----BEGIN ") && core.contains("PRIVATE KEY-----") {return None;}
    let spans=detect_all(core).ok()?;
    if spans.iter().any(|s|matches!(s.kind,Kind::PrivateKey|Kind::Key|Kind::Password|Kind::Card|Kind::Iban|Kind::Id|Kind::AppName)){return None;}
    let mut chars=core.chars();
    Some(format!("{}{}.",chars.next()?.to_uppercase(),chars.as_str()))
}

pub(super) fn add(path:&Path,text:&str,valid:&impl Fn()->bool)->io::Result<Value>{
    let Some(note)=safe_note(text) else {return Ok(json!({"ok":false,"item":null}));};
    let mut doc=super::read(path,valid)?;
    let items=doc["items"].as_array_mut().ok_or_else(invalid)?;
    let wanted=key(&note);
    let now=SystemTime::now().duration_since(UNIX_EPOCH).map_err(io::Error::other)?.as_secs_f64();
    let id=if let Some(existing)=items.iter_mut().find(|row|row["text"].as_str().is_some_and(|s|
        if wanted.is_empty(){s==note} else {key(s)==wanted})) {
        let id=existing["id"].as_str().ok_or_else(invalid)?.to_owned();
        existing["text"]=json!(note);
        existing["updated"]=json!(now);
        existing["source"]=json!("you");
        id
    }else{
        let id=loop {
            let bytes=super::super::installed::random_id()?;
            let id=bytes[..5].iter().map(|b|format!("{b:02x}")).collect::<String>();
            if !items.iter().any(|row|row["id"].as_str()==Some(&id)){break id;}
        };
        items.push(json!({"id":id,"text":note,"kind":"note","source":"you","created":now,"updated":now,"uses":0,"vec":null}));
        if items.len()>400{items.drain(..items.len()-400);}
        id
    };
    publish::save(path,&doc,valid)?;
    Ok(json!({"ok":true,"item":{"id":id,"text":note}}))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]fn private_note_rejection_precedes_storage(){
        for text in ["123-45-6789","my password is private","pin code 42","-----BEGIN RSA PRIVATE KEY-----",
            "My ID card has 4111 1111 1111 1111","api_key: fixture-value"] {
            assert!(safe_note(text).is_none(),"{text}");
        }
        assert_eq!(safe_note(" uses  metric units... ").as_deref(),Some("Uses metric units."));
        assert_ne!(key("Lives in 大阪."),key("Lives in 東京."));
    }
}
