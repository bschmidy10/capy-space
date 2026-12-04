//! Snapshot for the embedded app. Private counts are released only under the original grant.
use super::{installed::Installed,response};
use axum::{body::{Body,Bytes},http::StatusCode,response::Response};
use capy_history::store::HistoryStore;
use sha2::{Digest,Sha256};
use serde_json::{json,Value};
use std::{io,sync::{Arc,OnceLock}};

fn ui_revision()->&'static str {
    static REV:OnceLock<String>=OnceLock::new();
    REV.get_or_init(||{
        let mut hash=Sha256::new();
        // Use the same allow-list that serves the embedded app.
        for path in super::ASSET_PATHS {if let Some((_,bytes))=super::asset(path){hash.update(bytes);}}
        format!("{:x}",hash.finalize())
    })
}

fn base(host:&Installed,lock:Value)->Value {
    let mut value=host.presentation().clone();
    value["ui_version"]=json!(ui_revision());
    value["lock"]=lock;
    value["capture_available"]=json!(false);
    value["paused"]=json!(true);
    value["runtime"]=json!("rust");
    value["frames"]=Value::Null;
    value
}

pub(super) async fn handle(host:Arc<Installed>)->Response {
    let mut out=response(StatusCode::OK,"application/json",Bytes::new());
    *out.body_mut()=Body::from_stream(futures_util::stream::once(async move{
        let value=tokio::task::spawn_blocking(move||{
            let grant=host.capture();
            let mut status=base(&host,host.lock_details(grant.as_ref()));
            if let Some(id)=grant {
                let store=HistoryStore::new(host.root().join("data"));
                let stats=store.stats(&||host.valid(&id));
                if !host.valid(&id) {return base(&host,host.lock_details(None));}
                if let Ok(Value::Object(counts))=stats {status.as_object_mut().unwrap().extend(counts);}
            }
            status
        }).await.map_err(io::Error::other)?;
        Ok::<_,io::Error>(value.to_string())
    }));
    out
}
