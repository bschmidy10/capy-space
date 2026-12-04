use super::{matcher::{self, anchored, find, hits, Budget}, rules as r, Detection, Kind};
use crate::Error;
use std::net::{Ipv4Addr, Ipv6Addr};

fn detection(start:usize,end:usize,kind:Kind)->Detection { Detection {start,end,kind} }
fn slice(s:&[char], a:usize,b:usize)->String { s[a..b].iter().collect() }

fn name_end(s:&[char], start:usize, budget:&mut Budget)->Result<usize,Error>{
    let (mut pos,mut end,mut names)=(start,start,0);
    for _ in 0..6 {
        let Some(w)=anchored(r::NAME_WORD,s,pos,budget)? else {break};
        let mut after=w.end;
        if matcher::in_table(s[pos],r::UPPER) {
            if after==pos+1 && s.get(after)==Some(&'.') {after+=1;} else {names+=1;}
            end=after;
        } else if names==0 || !matches!(slice(s,pos,after).as_str(),"da"|"de"|"del"|"der"|"di"|"la"|"van"|"von") {break;}
        let Some(gap)=anchored(r::NAME_GAP,s,after,budget)? else {break};
        if s[after..gap.end].contains(&'\n') && (names>=2 || anchored(r::NEXT_FIELD,s,gap.end,budget)?.is_some()) {break;}
        pos=gap.end;
    }
    Ok(if names>=2 {end} else {start})
}

fn contacts(s:&[char],b:&mut Budget,out:&mut Vec<Detection>)->Result<(),Error>{
    for label in hits(r::NAME_FIELD,s,b)? {
        let end=name_end(s,label.end,b)?;
        if end>label.end {out.push(detection(label.end,end,Kind::Name));}
    }
    for label in hits(r::ADDRESS_FIELD,s,b)? {
        if let Some(street)=anchored(r::STREET,s,label.end,b)? {
            let end=anchored(r::UNIT,s,street.end,b)?.map_or(street.end,|u|u.end);
            let end=anchored(r::LOCALITY,s,end,b)?.map_or(end,|l|l.end);
            out.push(detection(street.start,end,Kind::Address));
        }
    }
    for h in hits(r::SPOKEN_EMAIL,s,b)? {
        let [a,z,x,y]=h.groups;
        let cue=find(r::CONTACT_CUE,&s[h.start.saturating_sub(80)..h.start],0,b)?.is_some();
        if cue || (s[a..z].iter().any(|&c| c=='_' || !super::word(c)) &&
            anchored(r::SUFFIX,&s[x..y],0,b)?.is_some() &&
            find(r::SPOKEN_JOIN,&s[h.start..h.end],0,b)?.is_some()) {
            out.push(detection(h.start,h.end,Kind::SpokenEmail));
        }
    }
    Ok(())
}

fn private4(ip:Ipv4Addr)->bool {
    let n=u32::from(ip);
    r::PRIVATE_V4.iter().any(|&(a,b)|a<=n && n<=b)
}
fn ipv6(host:&str)->Option<Ipv6Addr> {
    let address=match host.split_once('%') {
        Some((addr,scope)) if !scope.is_empty() && !scope.contains('%') => addr,
        Some(_) => return None,
        None=>host
    };
    address.parse().ok()
}

fn internal_url(value:&str)->bool {
    let Some((scheme,after))=value.split_once("://") else {return true};
    if !scheme.is_ascii() || scheme.eq_ignore_ascii_case("file") {return true;}
    let netloc=after.split(['/', '?', '#']).next().unwrap_or("");
    if netloc.contains('@') || netloc.chars().any(|c|matcher::in_table(c,r::NETLOC_DELIMITER)) {return true;}
    let host=if let Some((_,rest))=netloc.split_once('[') {
        let Some((h,_))=rest.split_once(']') else{return true};
        if let Some(v)=h.strip_prefix('v') {
            if !v.split_once('.').is_some_and(|(ver,tail)|!ver.is_empty() && ver.bytes().all(|c|c.is_ascii_hexdigit()) && !tail.is_empty()) {return true;}
        } else if ipv6(h).is_none(){return true;}
        h
    } else {
        if netloc.contains(']'){return true;}
        netloc.split(':').next().unwrap_or("")
    };
    let host=host.trim_end_matches('.').to_lowercase();
    if !host.contains('.') || [".local",".lan",".internal",".corp",".localhost",".invalid",".test"].iter().any(|t|host.ends_with(t)) {return true;}
    if let Ok(ip)=host.parse::<Ipv4Addr>() {
        return private4(ip) || u32::from(ip)>>22==0x191; // 100.64.0.0/10
    }
    if let Some(ip)=ipv6(&host) {
        if let Some(v4)=ip.to_ipv4_mapped(){return private4(v4);}
        let n=u128::from(ip);
        return r::PRIVATE_V6.iter().any(|&(a,b)|a<=n && n<=b);
    }
    false
}

fn networks(s:&[char],b:&mut Budget,out:&mut Vec<Detection>)->Result<(),Error>{
    for h in hits(r::PHONE,s,b)? {out.push(detection(h.start,h.end,Kind::Phone));}
    for h in hits(r::URL,s,b)? {
        let mut end=h.end;
        while end>h.start && matches!(s[end-1],'.'|','|';'|'!'){end-=1;}
        let start=if internal_url(&slice(s,h.start,end)){Some(h.start)}
            else {(h.start..end).find(|&i|matches!(s[i],'?'|'#'))};
        if let Some(a)=start{out.push(detection(a,end,Kind::Url));}
    }
    for h in hits(r::IPV4,s,b)? {
        let valid=s[h.start..h.end].split(|&c|c=='.').all(|octet|
            octet.iter().fold(0,|acc,&c|acc*10+matcher::decimal(c).expect("decimal IP pattern"))<256);
        if valid && find(r::VERSION_CUE,&s[h.start.saturating_sub(40)..h.start],0,b)?.is_none(){
            out.push(detection(h.start,h.end,Kind::Ip));
        }
    }
    Ok(())
}
fn card(raw:&[char])->bool {
    let mut first=None;
    let mut varied=false;
    let mut sum=0;
    let mut digits=0;
    for &c in raw.iter().rev().filter(|&&c|matcher::decimal(c).is_some()){
        varied |= first.is_some_and(|v|v!=c);
        first.get_or_insert(c);
        // Match redact._luhn's ord(ch)-48 behavior, including non-ASCII decimals.
        let mut n=c as u32 - 48;
        if digits%2==1 {n*=2;if n>9 {n-=9;}}
        sum+=n;
        digits+=1;
    }
    (13..=19).contains(&digits) && varied && sum%10==0
}
fn iban(raw:&[char])->bool {
    let s:Vec<_>=raw.iter().copied().filter(|&c|c!=' ').collect();
    if !(15..=34).contains(&s.len()){return false;}
    let mut remainder=0;
    for &c in s[4..].iter().chain(&s[..4]){
        let n=matcher::decimal(c).unwrap_or_else(||u32::from(c)-u32::from('A')+10);
        remainder=(remainder*(if n>=10{100}else{10})+n)%97;
    }
    remainder==1
}
pub(super) fn remaining(s:&[char])->Result<Vec<Detection>,Error>{
    let mut b=Budget::new();
    let mut out=Vec::new();
    for (rule,kind) in [(r::CARD,Kind::Card),(r::IBAN,Kind::Iban),(r::SSN,Kind::Id),(r::TOKENS,Kind::Key),(r::PASSWORD,Kind::Password)]{
        for h in hits(rule,s,&mut b)? {
            let (a,z)=if kind==Kind::Password {(h.groups[0],h.groups[1])}else{(h.start,h.end)};
            let val=&s[a..z];
            let keep=match kind {
                Kind::Card=>card(val), Kind::Iban=>iban(val),
                Kind::Password=>val.len()>=4 && val.iter().any(|c|!"•●*·.".contains(*c)),
                _=>true
            };
            if keep {out.push(detection(a,z,kind));}
        }
    }
    for h in hits(r::APP_LABEL,s,&mut b)? {
        let (mut a,mut z,mut kind)=(h.start,h.end,Kind::AppName);
        out.retain(|d|{
            if d.start<z && a<d.end {
                a=a.min(d.start); z=z.max(d.end); kind=d.kind; false
            }else{true}
        });
        out.push(detection(a,z,kind));
    }
    contacts(s,&mut b,&mut out)?;
    networks(s,&mut b,&mut out)?;
    Ok(out)
}
