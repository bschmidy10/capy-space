//! Authenticated GET routes for the installed History store.
use super::{decoded, installed::Installed, json, response};
use axum::{body::{Body, Bytes}, extract::Request, http::{header, HeaderValue, StatusCode}, response::Response};
use capy_history::store::{AccessError, HistoryStore};
use futures_util::stream;
use serde_json::json;
use std::{collections::HashMap, io, sync::Arc, time::{SystemTime,UNIX_EPOCH}};

fn decimal(s:&str)->bool { !s.is_empty() && s.bytes().all(|b|b.is_ascii_digit()) }

pub(super) fn matches(path:&str)->bool {
    matches!(path,"/api/timeline"|"/api/search"|"/api/rewind")
        || path.strip_prefix("/api/frame/").is_some_and(decimal)
        || path.strip_prefix("/img/").is_some_and(|id|decimal(id.strip_suffix("_t").unwrap_or(id)))
}

fn fields(query:&str)->Result<HashMap<String,Vec<String>>,AccessError> {
    let mut values=HashMap::<String,Vec<String>>::new();
    for field in query.split('&') {
        let (k,v)=field.split_once('=').unwrap_or((field,""));
        if v.is_empty() {continue;}
        let key=decoded(k).ok_or(AccessError::Invalid)?;
        let value=decoded(v).ok_or(AccessError::Invalid)?;
        values.entry(key).or_default().push(value);
    }
    Ok(values)
}

fn parse<T:std::str::FromStr>(value:Option<&String>)->Result<Option<T>,AccessError> {
    value.map(|s|s.parse().map_err(|_|AccessError::Invalid)).transpose()
}

fn payload(store:&HistoryStore,path:&str,query:&str,current:&dyn Fn()->bool)
    ->Result<(&'static str,Bytes),AccessError> {
    let params=fields(query)?;
    let get=|key:&str|params.get(key).and_then(|values|values.first());
    let value=match path {
        "/api/timeline"=>{
            let now=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|AccessError::Unavailable)?.as_secs_f64();
            store.timeline(parse(get("before"))?.unwrap_or(now+1.),parse(get("before_id"))?,
                           parse(get("limit"))?.unwrap_or(60),current)?
        }
        "/api/rewind"=>store.rewind(current)?,
        "/api/search"=>{
            // This host has no attested embedding-model service. It can serve the same keyword branch as Python.
            store.search(get("q").map(String::as_str).unwrap_or(""),parse(get("since"))?,None,current)?
        }
        _=>{
            if let Some(s)=path.strip_prefix("/api/frame/") {
                store.detail(s.parse().map_err(|_|AccessError::Missing)?,current)?
            } else {
                let suffix=path.strip_prefix("/img/").ok_or(AccessError::Missing)?;
                let (s,thumbnail)=suffix.strip_suffix("_t").map_or((suffix,false),|s|(s,true));
                let id=s.parse().map_err(|_|AccessError::Missing)?;
                if params.get("captured_at").is_some_and(|vals|vals.len()!=1) {return Err(AccessError::Changed);}
                let stamp=parse(get("captured_at")).map_err(|_|AccessError::Changed)?;
                return Ok(("image/webp",Bytes::from(store.image(id,thumbnail,stamp,current)?)));
            }
        }
    };
    Ok(("application/json",Bytes::from(serde_json::to_vec(&value).map_err(|_|AccessError::Unavailable)?)))
}

fn problem(error:AccessError,image:bool)->Response {
    let (status,message)=match error {
        AccessError::Locked=>return json(StatusCode::LOCKED,json!({"locked":true,"error":"Capy Space is locked"})),
        AccessError::Changed=>(StatusCode::CONFLICT,"This snapshot changed."),
        AccessError::Invalid=>(StatusCode::BAD_REQUEST,"Invalid History request."),
        AccessError::Missing=>(StatusCode::NOT_FOUND,"not found"),
        AccessError::Unavailable=>(StatusCode::SERVICE_UNAVAILABLE,"History is temporarily unavailable."),
    };
    if image {response(status,"text/plain",Bytes::new())} else {json(status,json!({"error":message}))}
}

// The original grant must remain valid when hyper polls each body chunk. Once
// headers have gone out, revocation terminates the stream with an incomplete body.
fn guarded_body(bytes:Bytes, valid:Arc<dyn Fn()->bool + Send + Sync>)->Body {
    Body::from_stream(stream::try_unfold((bytes,valid),|(mut bytes,valid)|async move {
        if bytes.is_empty() {return Ok::<_,io::Error>(None);}
        let check=valid.clone();
        if !tokio::task::spawn_blocking(move||check()).await.unwrap_or(false) {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        let part=bytes.split_to(bytes.len().min(64*1024));
        Ok(Some((part,(bytes,valid))))
    }))
}

pub(super) async fn handle(installed: Arc<Installed>,request:Request)->Response {
    let path=request.uri().path().to_owned();
    let is_image=path.starts_with("/img/");
    let query=request.uri().query().unwrap_or("").to_owned();
    let result=tokio::task::spawn_blocking(move || {
        let id=installed.capture().ok_or(AccessError::Locked)?;
        let valid:Arc<dyn Fn()->bool+Send+Sync>=Arc::new({
            let installed=installed.clone();
            move||installed.valid(&id)
        });
        let store=HistoryStore::new(installed.root().join("data"));
        let result=payload(&store,&path,&query,&*valid);
        if !valid() {return Err(AccessError::Locked);}
        result.map(|(mime,bytes)|(mime,bytes,valid))
    }).await.unwrap_or(Err(AccessError::Unavailable));
    match result {
        Err(e)=>problem(e,is_image),
        Ok((mime,bytes,valid))=>{
            let length=HeaderValue::from(bytes.len() as u64);
            let mut out=response(StatusCode::OK,mime,Bytes::new());
            out.headers_mut().insert(header::CONTENT_LENGTH,length);
            *out.body_mut()=guarded_body(bytes,valid);
            out
        }
    }
}


#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    #[tokio::test]
    async fn grant_is_checked_on_each_body_poll() {
        use futures_util::StreamExt;
        let count = Arc::new(AtomicUsize::new(0));
        let captures = count.clone();
        let grant = Arc::new(move || captures.fetch_add(1, Ordering::SeqCst) == 0);
        let mut stream = guarded_body(Bytes::from(vec![1; 200_000]), grant).into_data_stream();
        assert_eq!(stream.next().await.unwrap().unwrap().len(), 64 * 1024);
        assert!(stream.next().await.unwrap().is_err());
        assert!(stream.next().await.is_none());
        assert_eq!(count.load(Ordering::SeqCst), 2);
    }
}

