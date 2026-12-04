//! Read the user's memory file using its original base64 / no-entropy DPAPI format.
use super::{installed::{Installed,read_bounded},json,response};
use axum::{body::{Body,Bytes},http::StatusCode,response::Response};
use capy_storage::dpapi::Profile;
mod publish;
mod notes;
use serde_json::{json,Value};
use std::{io,path::Path,sync::Arc};
use tokio::sync::Semaphore;

static WRITER: std::sync::Mutex<()> = std::sync::Mutex::new(());
static READERS:Semaphore=Semaphore::const_new(2);
const LIMIT:u64=32*1024*1024;

#[link(name="crypt32",kind="raw-dylib")]
extern "system" {
    fn CryptStringToBinaryA(input:*const u8,length:u32,flags:u32,buffer:*mut u8,
        size:*mut u32,skipped:*mut u32,format:*mut u32)->i32;
}
fn invalid()->io::Error {io::Error::new(io::ErrorKind::InvalidData,"Unreadable memory file")}
fn locked()->io::Error {io::Error::new(io::ErrorKind::PermissionDenied,"Capy locked")}
fn decoded(armored:&[u8])->io::Result<Vec<u8>> {
    if armored.is_empty() || armored.len() as u64>LIMIT || armored.contains(&0) {return Err(invalid());}
    // BASE64 | STRICT accepts the original Python encoder and rejects truncated padding/trailing junk.
    let mut output=vec![0;armored.len()];
    let mut size=output.len() as u32;
    let ok=unsafe{CryptStringToBinaryA(armored.as_ptr(),armored.len() as u32,0x20000001,output.as_mut_ptr(),
        &mut size,std::ptr::null_mut(),std::ptr::null_mut())};
    if ok==0 || size==0 || size as usize>output.len() {return Err(invalid());}
    output.truncate(size as usize);Ok(output)
}
fn public(document:Value)->io::Result<Value>{
    let items=document["items"].as_array().ok_or_else(invalid)?;
    let profile=match document.get("profile") {
        None=>json!({}),Some(v) if v.is_object()=>v.clone(),_=>return Err(invalid())
    };
    let mut out=Vec::with_capacity(items.len());
    for item in items.iter().rev(){
        let mut row=serde_json::Map::new();
        for field in ["id","text","kind","source","created","updated"] {
            row.insert(field.into(),item.get(field).ok_or_else(invalid)?.clone());
        }
        out.push(Value::Object(row));
    }
    Ok(json!({"items":out,"profile":profile}))
}
fn read(path:&Path,valid:&impl Fn()->bool)->io::Result<Value> {
    if !valid(){return Err(locked());}
    let armored=match read_bounded(path,LIMIT){
        Ok(v)=>v,Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(json!({"profile":{},"items":[]})),
        Err(e)=>return Err(e)
    };
    let encrypted=decoded(&armored)?;
    if !valid(){return Err(locked());}
    let content=Profile::MemoryAndSim.unprotect(&encrypted)?;
    Ok(serde_json::from_slice(&content)?)
}
pub(super) async fn change(host:Arc<Installed>,req:axum::extract::Request)->Response {
    let h=host.clone();
    let Some(id)=tokio::task::spawn_blocking(move||h.capture()).await.ok().flatten() else {
        return json(StatusCode::LOCKED,json!({"locked":true}));
    };
    let text = if req.uri().path().ends_with("/add") {
        let read=tokio::time::timeout(std::time::Duration::from_secs(3),axum::body::to_bytes(req.into_body(),16384)).await;
        let Some(text)=read.ok().and_then(Result::ok)
            .and_then(|bytes|serde_json::from_slice::<Value>(&bytes).ok())
            .and_then(|body|body["text"].as_str().map(str::to_owned)) else {
            return json(StatusCode::BAD_REQUEST,json!({"error":"Provide the note text."}));
        };
        Some(text)
    } else {
        if !super::empty_command(req).await {return json(StatusCode::BAD_REQUEST,json!({"error":"Expected an empty command."}));}
        None
    };
    let writer=host.clone();
    match tokio::task::spawn_blocking(move||{
        let _writer=WRITER.lock().map_err(|_| io::Error::other("Memory unavailable"))?;
        let path=writer.root().join("data/capy_memory.dat");
        let valid=||writer.valid(&id);
        if !valid(){return Err(locked());}
        if let Some(text)=text {return notes::add(&path,&text,&valid);}
        publish::save(&path,&json!({"items":[],"profile":{}}),&valid)?;
        Ok(json!({"ok":true}))
    }).await {
        Ok(Ok(value))=>{
            let mut reply=response(StatusCode::OK,"application/json",Bytes::new());
            *reply.body_mut()=Body::from_stream(futures_util::stream::once(async move {
                if !tokio::task::spawn_blocking(move||host.valid(&id)).await.unwrap_or(false){return Err(locked());}
                Ok::<_,io::Error>(value.to_string())
            }));
            reply
        },
        Ok(Err(e)) if e.kind()==io::ErrorKind::PermissionDenied=>json(StatusCode::LOCKED,json!({"locked":true})),
        _=>json(StatusCode::SERVICE_UNAVAILABLE,json!({"error":"Could not save the memory change."}))
    }
}

pub(super) async fn handle(host:Arc<Installed>)->Response {
    let Ok(permit)=READERS.try_acquire() else {
        return json(StatusCode::TOO_MANY_REQUESTS,json!({"error":"Memory is busy."}));
    };
    let h=host.clone();
    let result=tokio::task::spawn_blocking(move||{
        let id=h.capture().ok_or_else(locked)?;
        let data=read(&h.root().join("data/capy_memory.dat"),&||h.valid(&id)).and_then(public);
        if !h.valid(&id){return Err(locked());}
        Ok((id,Bytes::from(serde_json::to_vec(&data?)?)))
    }).await;
    let (id,data)=match result{
        Ok(Ok(v))=>v,
        Ok(Err(e)) if e.kind()==io::ErrorKind::PermissionDenied=>return json(StatusCode::LOCKED,json!({"locked":true})),
        _=>return json(StatusCode::SERVICE_UNAVAILABLE,json!({"error":"Capy could not read the saved memory."}))
    };
    let mut out=response(StatusCode::OK,"application/json",Bytes::new());
    // A slow reader must retain its original grant through the final block.
    *out.body_mut()=Body::from_stream(futures_util::stream::try_unfold((data,host,permit),move|(mut bytes,h,p)|async move{
        if bytes.is_empty(){return Ok::<_,io::Error>(None);}
        let host=h.clone();
        if !tokio::task::spawn_blocking(move||host.valid(&id)).await.unwrap_or(false){return Err(locked());}
        let chunk=bytes.split_to(bytes.len().min(64*1024));Ok(Some((chunk,(bytes,h,p))))
    }));
    out
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn internal_vectors_stay_private_and_order_matches_the_ui(){
        let note=|id:i32|json!({"id":id,"text":"fixture","kind":"note","source":"you","created":1,"updated":2,"vec":[42],"uses":1});
        let result=public(json!({"profile":{"city":"Example"},"items":[note(1),note(2)]})).unwrap();
        assert_eq!(result["items"][0]["id"],2);
        assert_eq!(result["profile"]["city"],"Example");assert_eq!(result["items"][0].as_object().unwrap().len(),6);
        assert!(result["items"][0].get("vec").is_none());
        assert!(public(json!({"profile":{},"items":[{"text":"x"}]})).is_err());
    }
    #[test]fn armor_is_checked_before_decryption(){
        assert_eq!(decoded(b"YWJj").unwrap(),b"abc");
        for bad in [b"".as_slice(),b"^^^^",b"YQ==garbage",b"YQ==\0"]{assert!(decoded(bad).is_err());}
    }
}
