//! Count real foreground work through stream completion and client disconnect.
use axum::{body::Body, http::Method, response::Response};
use futures_util::{stream, StreamExt};
use serde_json::{json,Value};
use std::{sync::{Arc,Mutex},time::Instant};

pub(super) struct Activity(Mutex<(usize,Instant)>);
impl Default for Activity {fn default()->Self{Self(Mutex::new((0,Instant::now())))}}
pub(super) struct RequestLease(Arc<Activity>);
impl Activity {
    pub(super) fn enter(self:&Arc<Self>,method:&Method,path:&str)->Option<RequestLease> {
        if matches!(path,"/api/utilities/send/status"|"/api/utilities/find/status"|
            "/api/utilities/plugins/sports-status"|"/api/utilities/plugins/sports-games") {return None;}
        let interactive=matches!(path,"/api/search"|"/api/files"|"/api/files/passages"|"/api/files/similar"|
            "/api/life/sources"|"/api/settings/search"|"/api/briefing"|"/api/rewind"|"/api/timeline"|"/api/clips")
            || (method==Method::POST && path.starts_with("/api/"));
        if !interactive{return None;}
        let mut state=self.0.lock().unwrap_or_else(|e|e.into_inner());
        state.0+=1;state.1=Instant::now();
        Some(RequestLease(self.clone()))
    }
    pub(super) fn snapshot(&self)->Value {
        let state=self.0.lock().unwrap_or_else(|e|e.into_inner());
        json!({"active":state.0>0,"idle_seconds":if state.0==0{state.1.elapsed().as_secs_f64()}else{0.0}})
    }
}
impl Drop for RequestLease {
    fn drop(&mut self){
        let mut state=self.0.0.lock().unwrap_or_else(|e|e.into_inner());
        state.0-=1;state.1=Instant::now();
    }
}
impl RequestLease {
    pub(super) fn through_body(self,reply:Response)->Response {
        let (parts,body)=reply.into_parts();
        let stream=stream::unfold((body.into_data_stream(),self),|(mut stream,lease)|async move {
            stream.next().await.map(|chunk|(chunk,(stream,lease)))
        });
        Response::from_parts(parts,Body::from_stream(stream))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]async fn disconnect_nested_requests_and_polling(){
        let a=Arc::new(Activity::default());
        assert!(a.enter(&Method::POST,"/api/utilities/send/status").is_none());
        assert!(a.enter(&Method::GET,"/api/hub/inbox").is_none());
        let first=a.enter(&Method::GET,"/api/timeline").unwrap();
        let other=a.enter(&Method::POST,"/api/webchat").unwrap();
        let r=other.through_body(Response::new(Body::from("test")));
        drop(first);assert_eq!(a.snapshot()["active"],true);
        drop(r);assert_eq!(a.snapshot()["active"],false);
        let s=a.enter(&Method::POST,"/api/chat").unwrap().through_body(Response::new(Body::from("ok")));
        assert_eq!(axum::body::to_bytes(s.into_body(),10).await.unwrap().as_ref(),b"ok");
        assert_eq!(a.snapshot()["active"],false);
    }
}
