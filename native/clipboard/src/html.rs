//! Bounded CF_HTML. Only allowlisted tags and escaped visible text are serialized.
use crate::transfer::{allowed_text,sensitive,Fault,Result};

const MAX_RICH:usize=128*1024;
const START:&str="<!--StartFragment-->";
const END:&str="<!--EndFragment-->";

fn unescape(s:&str)->Result<String>{
    let mut out=String::new();
    let mut tail=s;
    while let Some((prefix,rest))=tail.split_once('&') {
        out.push_str(prefix);
        let Some((name,next))=rest.split_once(';').filter(|(n,_)|n.len()<=16 && !n.contains([' ','<','&','\n'])) else {
            // An ambiguous browser entity must not hide a sensitive word.
            if rest.starts_with('#') || rest.chars().next().is_some_and(|c|c.is_ascii_alphabetic()) {return Err(Fault::Denied);}
            out.push('&');tail=rest;continue;
        };
        let c=match name {
            "amp"=>"&","lt"=>"<","gt"=>">","quot"=>"\"","apos"=>"'","nbsp"=>"\u{a0}",
            _=>{
                let num=if let Some(n)=name.strip_prefix("#x").or_else(||name.strip_prefix("#X")){
                    u32::from_str_radix(n,16).ok()
                }else{name.strip_prefix('#').and_then(|n|n.parse().ok())};
                out.push(num.and_then(char::from_u32).filter(|c|*c!='\0').ok_or(Fault::Denied)?);
                tail=next;continue;
            }
        };
        out.push_str(c);tail=next;
    }
    out.push_str(tail);
    Ok(out)
}

fn clean(fragment:&str,plain:Option<&str>)->Result<(String,Vec<u8>)>{
    if sensitive(&unescape(fragment)?) {return Err(Fault::Denied);}
    let mut rest=fragment;
    let mut out=String::new();
    let mut words=String::new();
    let mut stack=Vec::new();
    while !rest.is_empty(){
        if let Some(tag)=rest.strip_prefix('<'){
            let (raw,after)=tag.split_once('>').ok_or(Fault::Invalid)?;
            let raw=raw.trim();
            let close=raw.starts_with('/');
            let tag=raw.trim_start_matches('/').trim_end_matches('/').trim().to_ascii_lowercase();
            if !matches!(tag.as_str(),"b"|"strong"|"em"|"i"|"u"|"s"|"sub"|"sup"|"code"|"pre"|"div"|"p"|"ul"|"ol"|"li"|"br"|"span"|"html"|"body"){
                return Err(Fault::Invalid);
            }
            if matches!(tag.as_str(),"div"|"p"|"ul"|"ol"|"li"|"pre"|"br"){words.push('\n');}
            if tag!="br" {
                if close {if stack.pop().as_ref()!=Some(&tag){return Err(Fault::Invalid);}}
                else {if stack.len()>=64{return Err(Fault::Invalid);}stack.push(tag.clone());}
            }
            if !matches!(tag.as_str(),"html"|"body"|"span"){
                out.push('<');if close{out.push('/');}out.push_str(&tag);out.push('>');
            }
            rest=after;
        }else{
            let end=rest.find('<').unwrap_or(rest.len());
            let data=unescape(&rest[..end])?;
            words.push_str(&data);
            out.push_str(&data.replace('&',"&amp;").replace('<',"&lt;").replace('>',"&gt;"));
            rest=&rest[end..];
        }
        if out.len()>MAX_RICH{return Err(Fault::Invalid);}
    }
    let visible=words.trim();
    if !stack.is_empty() || !allowed_text(visible) {return Err(Fault::Invalid);}
    if plain.is_some_and(|t|!visible.split_whitespace().eq(t.split_whitespace())){return Err(Fault::Invalid);}
    Ok((plain.unwrap_or(visible).to_owned(),out.into_bytes()))
}

pub fn stored(raw:&[u8],label:&str)->Result<Vec<u8>>{
    if raw.is_empty()||raw.len()>MAX_RICH{return Err(Fault::Invalid);}
    Ok(clean(std::str::from_utf8(raw).map_err(|_|Fault::Invalid)?,Some(label))?.1)
}

pub fn capture(raw:&[u8],plain:Option<&str>)->Result<(String,Vec<u8>)>{
    if raw.len()>512*1024{return Err(Fault::Invalid);}
    let whole=std::str::from_utf8(raw).map_err(|_|Fault::Invalid)?.trim_end_matches('\0');
    if whole.contains('\0') || sensitive(&unescape(whole)?) {return Err(Fault::Denied);}
    let split=whole.find('<').ok_or(Fault::Invalid)?;
    if split>8192{return Err(Fault::Invalid);}
    let field=|key:&str|->Result<Option<usize>>{
        let mut vals=whole[..split].lines().filter_map(|l|l.split_once(':')).filter(|(k,_)|k.eq_ignore_ascii_case(key));
        let Some((_,v))=vals.next() else{return Ok(None)};
        if vals.next().is_some(){return Err(Fault::Invalid);}
        if v.trim()=="-1" {return Ok(None);}
        Ok(Some(v.trim().parse().map_err(|_|Fault::Invalid)?))
    };
    let (start,end)=match (field("StartFragment")?,field("EndFragment")?){
        (Some(a),Some(b))=>(a,b),
        (None,None)=>{let a=whole.find(START).ok_or(Fault::Invalid)?+START.len();(a,a+whole[a..].find(END).ok_or(Fault::Invalid)?)},
        _=>return Err(Fault::Invalid)
    };
    if start<split || end<=start || end>whole.len() || field("StartHTML")?.is_some_and(|n|n<split||n>start)
        || field("EndHTML")?.is_some_and(|n|n<end||n>whole.len()){return Err(Fault::Invalid);}
    let fragment=whole.get(start..end).ok_or(Fault::Invalid)?;
    if plain.is_none(){
        let head=whole[split..start].trim().to_ascii_lowercase();
        let tail=whole[end..].trim().to_ascii_lowercase();
        if !head.trim_start_matches("<html>").trim().trim_start_matches("<body>").trim().trim_start_matches("<!--startfragment-->").trim().is_empty()
            || !tail.trim_start_matches("<!--endfragment-->").trim().trim_start_matches("</body>").trim().trim_start_matches("</html>").trim().is_empty(){
            return Err(Fault::Invalid);
        }
    }
    clean(fragment,plain)
}

pub fn windows_html(fragment:&[u8])->Vec<u8>{
    let header=|h,s,e,end|format!("Version:1.0\r\nStartHTML:{h:010}\r\nEndHTML:{end:010}\r\nStartFragment:{s:010}\r\nEndFragment:{e:010}\r\n");
    let h=header(0,0,0,0).len();let front=format!("<html><body>{START}");let back=format!("{END}</body></html>");
    let s=h+front.len();let e=s+fragment.len();
    [header(h,s,e,e+back.len()).as_bytes(),front.as_bytes(),fragment,back.as_bytes(),&[0]].concat()
}
