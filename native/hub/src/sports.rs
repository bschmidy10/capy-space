//! Installed, read-only scoreboard plugin routes. The authenticated router selects the query.
use crate::{installed::Installed, json, response};
use axum::{body::{to_bytes, Body, Bytes}, extract::Request, http::{header, HeaderValue, Method, StatusCode},response::Response};
use capy_scorefeed::{Day, Query};
use serde_json::{json as object,Value};
use std::{io,path::Path,sync::Arc,time::{Duration,SystemTime,UNIX_EPOCH}};
use tokio::sync::Semaphore;

trait Access: Send+Sync+'static {
    fn root(&self)->&Path;
    fn capture(&self)->Option<capy_session::GrantId>;
    fn valid(&self,id:&capy_session::GrantId)->bool;
}
impl Access for Installed {
    fn root(&self)->&Path {Installed::root(self)}
    fn capture(&self)->Option<capy_session::GrantId>{Installed::capture(self)}
    fn valid(&self,id:&capy_session::GrantId)->bool{Installed::valid(self,id)}
}
static READERS: Semaphore=Semaphore::const_new(4);
const MAX_BODY:usize=128*1024;
fn problem(code:StatusCode,text:&str)->Response {json(code,object!({"error":text}))}
fn locked(text:&str)->Response {json(StatusCode::LOCKED,object!({"locked":true,"error":text}))}
fn clock()->Option<(Day,f64)>{
    let now=SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs_f64();
    Some((capy_scorefeed::local_day(now.floor() as i64)?,now))
}

pub(super) async fn handle(installed:Arc<Installed>,request:Request,query:Query)->Response {
    serve(installed,request,query).await
}
async fn serve<A:Access>(auth:Arc<A>,request:Request,query:Query)->Response {
    if request.method()!=Method::POST || crate::header_text(request.headers(),"x-myrecall")!=Some("1"){
        return crate::forbidden();
    }
    let a=auth.clone();
    let Some(id)=tokio::task::spawn_blocking(move||a.capture()).await.ok().flatten() else{return locked("Unlock Capy to use this tool.");};
    let headers=request.headers();
    let Some(n)=crate::header_text(headers,"content-length").and_then(|s|s.trim().parse::<i64>().ok()) else {
        return problem(StatusCode::BAD_REQUEST,"A valid content length is required.");};
    if headers.contains_key(header::TRANSFER_ENCODING) || !(1..=MAX_BODY as i64).contains(&n) {
        return problem(StatusCode::PAYLOAD_TOO_LARGE,"Request size is outside the permitted range.");}
    let is_json=crate::header_text(headers,"content-type").and_then(|s|s.split(';').next())
        .is_some_and(|s|s.trim().eq_ignore_ascii_case("application/json"));
    let Ok(Ok(raw))=tokio::time::timeout(Duration::from_secs(8),to_bytes(request.into_body(),MAX_BODY)).await else {
        return problem(StatusCode::BAD_REQUEST,"Incomplete request.");};
    if raw.len()!=n as usize {return problem(StatusCode::BAD_REQUEST,"Incomplete request.");}
    if !is_json {return problem(StatusCode::UNSUPPORTED_MEDIA_TYPE,"Unsupported content type.");}
    let Ok(value)=serde_json::from_slice::<Value>(raw.strip_prefix(&[0xef,0xbb,0xbf]).unwrap_or(&raw)) else{
        return problem(StatusCode::BAD_REQUEST,"Invalid JSON request.");};
    match value.as_object(){
        None=>return problem(StatusCode::BAD_REQUEST,"Expected a JSON object."),
        Some(v) if !v.is_empty()=>return problem(StatusCode::BAD_REQUEST,"Unexpected or missing Shield request fields."),
        _=>()
    }
    let Ok(permit)=READERS.try_acquire() else{return problem(StatusCode::TOO_MANY_REQUESTS,"Other scoreboard reads are in progress.");};
    let a=auth.clone();
    let reply=tokio::task::spawn_blocking(move||{
        let current=||a.valid(&id);
        if !current(){return Err(capy_scorefeed::Error::Locked);}
        let (day,now)=clock().ok_or(capy_scorefeed::Error::Storage)?;
        let v=capy_scorefeed::read(&a.root().join("data"),query,day,now,current)?;
        let bytes=Bytes::from(serde_json::to_vec(&v).map_err(|_|capy_scorefeed::Error::Storage)?);
        if !current(){return Err(capy_scorefeed::Error::Locked);}
        Ok(bytes)
    }).await;
    let bytes=match reply {
        Ok(Ok(b))=>b,Ok(Err(capy_scorefeed::Error::Locked))=>return locked("Capy locked during the operation."),
        _=>return problem(StatusCode::SERVICE_UNAVAILABLE,"Scoreboard storage is unavailable.")
    };
    let mut reply=response(StatusCode::OK,"application/json",Bytes::new());
    reply.headers_mut().insert(header::CONTENT_LENGTH,HeaderValue::from(bytes.len() as u64));
    *reply.body_mut()=Body::from_stream(futures_util::stream::try_unfold((bytes,permit),move |(mut b,p)|{
        let a=auth.clone();
        async move{
            if b.is_empty(){return Ok(None);}
            if !tokio::task::spawn_blocking(move||a.valid(&id)).await.unwrap_or(false){
                return Err(io::Error::new(io::ErrorKind::PermissionDenied,"Scoreboard locked"));
            }
            let chunk=b.split_to(b.len().min(64*1024));
            Ok(Some((chunk,(b,p))))
        }
    }));
    reply
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{path::PathBuf,sync::atomic::{AtomicU8,Ordering}};
    struct Fixture(PathBuf,AtomicU8);
    impl Access for Fixture {
        fn root(&self)->&Path{&self.0}
        fn capture(&self)->Option<[u8;16]> {let n=self.1.load(Ordering::SeqCst);(n!=0).then_some([n;16])}
        fn valid(&self,id:&[u8;16])->bool{self.capture().as_ref()==Some(id)}
    }
    fn request(s:&str,csrf:&str)->Request {
        Request::builder().method("POST").uri("/api/utilities/plugins/sports-games")
            .header("x-myrecall",csrf).header("content-type","application/json").header("content-length",s.len())
            .body(Body::from(s.to_owned())).unwrap()
    }
    #[tokio::test]
    async fn routes_fields_grant_rotation_and_unconfigured_local_cache() {
        let tmp=std::env::temp_dir().join(format!("capy-score-route-{}-{}",std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
        assert!(!tmp.exists());
        let a=Arc::new(Fixture(tmp.clone(),AtomicU8::new(0)));
        assert_eq!(serve(a.clone(),request("{}","1"),Query::Games).await.status(),423);
        a.1.store(1,Ordering::SeqCst);
        assert_eq!(serve(a.clone(),request("{}",""),Query::Games).await.status(),403);
        assert_eq!(serve(a.clone(),request(r#"{"leagues":["nfl"]}"#,"1"),Query::Status).await.status(),400);
        assert!(Query::route("/api/utilities/plugins/sports-settings").is_none());
        for mode in [Query::Status,Query::Games] {
            let r=serve(a.clone(),request("{}","1"),mode).await;
            assert_eq!(r.status(),200);
            let b=to_bytes(r.into_body(),4096).await.unwrap();
            let value:Value=serde_json::from_slice(&b).unwrap();
            assert_eq!(value["healthy"],true);assert_eq!(value["leagues"],object!([]));
            assert_eq!(value.get("games").is_some(),mode==Query::Games);
        }
        let r=serve(a.clone(),request("{}","1"),Query::Games).await;
        a.1.store(2,Ordering::SeqCst);
        assert!(to_bytes(r.into_body(),4096).await.is_err());
        assert!(!tmp.exists());
    }
}
