//! Short-lived messages from local shortcuts and voice input to the active overlay.
use super::{installed::Installed, json, response};
use axum::{body::{Body, Bytes}, extract::Request, http::StatusCode, response::Response};
use capy_session::GrantId;
use serde_json::{json, Value};
use std::{collections::VecDeque, io, sync::{Arc, Mutex}, time::{Duration, Instant, SystemTime, UNIX_EPOCH}};

struct Entry { grant: GrantId, created: Instant, message: Value }
#[derive(Default)]
pub(super) struct Inbox(Mutex<VecDeque<Entry>>);

impl Inbox {
    fn put(&self, grant: GrantId, now: Instant, message: Value) -> bool {
        let Ok(mut entries) = self.0.lock() else {return false};
        entries.retain(|e| now.saturating_duration_since(e.created)<Duration::from_secs(60));
        if entries.len()==10 { entries.pop_front(); }
        entries.push_back(Entry {grant,created:now,message});
        true
    }
    fn take(&self, grant: Option<GrantId>, now:Instant) -> Vec<Value> {
        let mut messages=Vec::new();
        if let Ok(mut entries)=self.0.lock() {
            entries.retain_mut(|e| {
                if now.saturating_duration_since(e.created)>=Duration::from_secs(60) {return false;}
                if Some(e.grant)==grant { messages.push(e.message.take());return false; }
                true
            });
        }
        messages
    }
}

fn message(value:Value) -> Option<Value> {
    let obj=value.as_object()?;
    let string=|k:&str|->Option<String>{match obj.get(k){
        Some(v)=>Some(v.as_str()?.chars().take(1000).collect()),None=>Some(String::new())
    }};
    let flag=|k:&str|->Option<bool>{obj.get(k).map_or(Some(false),Value::as_bool)};
    let mut out=json!({"text":string("text")?,"voice":flag("voice")?,"link":flag("link")?,
        "t":SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs_f64()});
    if let Some(nav@("meetings"|"similar"|"clipboard"))=obj.get("nav").and_then(Value::as_str) {
        out["nav"]=json!(nav);
        out["path"]=json!(string("path")?);
    }
    Some(out)
}

pub(super) async fn handle(host:Arc<Installed>,queue:Arc<Inbox>,req:Request,inject:bool)->Response {
    let h=host.clone();
    let grant=tokio::task::spawn_blocking(move||h.capture()).await.ok().flatten();
    if inject {
        let Some(grant)=grant else{return json(StatusCode::LOCKED,json!({"locked":true}));};
        let data=tokio::time::timeout(Duration::from_secs(3),axum::body::to_bytes(req.into_body(),16384)).await;
        let msg=match data {Ok(Ok(b))=>serde_json::from_slice(&b).ok().and_then(message),_=>None};
        let Some(msg)=msg else{return json(StatusCode::BAD_REQUEST,json!({"error":"Invalid overlay message."}));};
        return match tokio::task::spawn_blocking(move||host.valid(&grant) && queue.put(grant,Instant::now(),msg)).await {
            Ok(true)=>json(StatusCode::OK,json!({"ok":true})),_=>json(StatusCode::LOCKED,json!({"locked":true}))
        };
    }
    let messages=queue.take(grant,Instant::now());
    if messages.is_empty() {return json(StatusCode::OK,json!([]));}
    let Some(grant)=grant else{return json(StatusCode::OK,json!([]));};
    let mut out=response(StatusCode::OK,"application/json",Bytes::new());
    *out.body_mut()=Body::from_stream(futures_util::stream::once(async move {
        let valid=tokio::task::spawn_blocking(move||host.valid(&grant)).await.unwrap_or(false);
        Ok::<_,io::Error>(if valid {json!(messages).to_string()} else {"[]".into()})
    }));
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn messages_expire_are_bounded_and_never_cross_grants() {
        let q=Inbox::default();let now=Instant::now();let a=[1;16];let b=[2;16];
        for n in 0..12 {assert!(q.put(a,now,json!(n)));}
        assert_eq!(q.take(Some(a),now),(2..12).map(|n|json!(n)).collect::<Vec<_>>());
        assert!(q.take(Some(a),now).is_empty());
        q.put(a,now,json!("expired"));assert!(q.take(Some(a),now+Duration::from_secs(60)).is_empty());
        q.put(a,now,json!("old"));q.put(b,now,json!("new"));
        assert_eq!(q.take(Some(b),now),vec![json!("new")]);
        q.put(b,now,json!("private"));assert!(q.take(None,now).is_empty());assert_eq!(q.take(Some(b),now),vec![json!("private")]);
    }
    #[test]
    fn link_provenance_survives_delivery() {
        let m=message(json!({"link":true,"text":"test","nav":"agent"})).unwrap();
        assert_eq!(m["link"],true);assert!(m.get("nav").is_none());
        assert!(message(json!({"link":"no"})).is_none());
        let m=message(json!({"nav":"similar","path":"λ".repeat(1500)})).unwrap();
        assert_eq!(m["path"].as_str().unwrap().chars().count(),1000);
    }
}
