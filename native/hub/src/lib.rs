//! Local app server with embedded UI assets. Installed mode binds access to one profile
//! and checks the original Windows session grant when releasing private data.
use axum::{body::{Body, Bytes}, extract::{Request, State}, http::{header, HeaderMap, HeaderValue, Method, StatusCode},
           response::{IntoResponse, Response}, Router};
use sha2::{Digest, Sha256};
use std::sync::Arc;
use subtle::ConstantTimeEq;
use tokio::sync::watch;
mod activity;

#[cfg(windows)]
mod chat;
#[cfg(windows)]
pub mod installed;
#[cfg(windows)]
mod clips;
#[cfg(windows)]
mod history;
#[cfg(windows)]
mod inbox;
#[cfg(windows)]
mod memory;
#[cfg(windows)]
mod status;

fn valid_token_format(token: &str) -> bool {
    (32..=128).contains(&token.len()) && token.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b,b'_' | b'-'))
}

pub struct Session {
    port: u16,
    cookie: String,
    token: String,
    digest: [u8;32],
    activity: Arc<activity::Activity>,
    stop: watch::Sender<bool>,
    #[cfg(windows)]
    local_chat: Option<Arc<chat::LocalChat>>,
    #[cfg(windows)]
    inbox: Arc<inbox::Inbox>,
    #[cfg(windows)]
    installed: Option<Arc<installed::Installed>>,
}

impl Session {
    pub fn new(port: u16, token: String, stop: watch::Sender<bool>) -> Option<Self> {
        if port == 0 || !valid_token_format(&token) { return None; }
        let digest = Sha256::digest(token.as_bytes()).into();
        Some(Self { port, cookie: format!("capy_native_{port}"), token, digest, activity: Arc::default(), stop, #[cfg(windows)] local_chat: None, #[cfg(windows)] inbox: Arc::default(), #[cfg(windows)] installed: None })
    }
    /// Install the host's shared Hello policy and trusted Capy installation for explicit local chat.
    #[cfg(windows)]
    pub fn with_installation(mut self, installed: Arc<installed::Installed>) -> Self {
        self.local_chat = Some(Arc::new(chat::LocalChat::installed(installed.clone())));
        self.installed = Some(installed);
        self
    }

    fn valid(&self, value: &str) -> bool {
        value.len() <= 128 && self.digest.ct_eq(&Sha256::digest(value.as_bytes())).into()
    }
}

fn header_text<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let first = values.next()?.to_str().ok()?;
    values.next().is_none().then_some(first)
}

fn hex(ch: u8) -> Option<u8> {
    (ch as char).to_digit(16).map(|n|n as u8)
}

fn decoded(s: &str) -> Option<String> {
    let mut bytes = s.bytes();
    let mut output = Vec::with_capacity(s.len());
    while let Some(ch) = bytes.next() {
        output.push(match ch {
            b'%' => hex(bytes.next()?)? * 16 + hex(bytes.next()?)?,
            b'+' => b' ', n=>n,
        });
    }
    String::from_utf8(output).ok()
}

fn token_fields(query: &str) -> (Option<String>, Vec<&str>, bool) {
    let mut token = None;
    let mut keep = Vec::new();
    let mut has_field = false;
    for field in query.split('&') {
        let (key, val) = field.split_once('=').unwrap_or((field,""));
        if decoded(key).as_deref() == Some("t") {
            if !has_field { token = decoded(val); }
            has_field = true;
        } else if !field.is_empty() { keep.push(field); }
    }
    (token,keep,has_field)
}

const CSP: &str = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'";

fn response(status: StatusCode, mime: &'static str, bytes: Bytes) -> Response {
    let mut reply = (status, Body::from(bytes)).into_response();
    let h=reply.headers_mut();
    h.insert(header::CONTENT_TYPE,HeaderValue::from_static(mime));
    for (name,value) in [("cache-control","no-store"),("referrer-policy","no-referrer"),
        ("x-dns-prefetch-control","off"),("x-frame-options","DENY"),("x-content-type-options","nosniff"),
        ("content-security-policy",CSP)] {
        h.insert(name,HeaderValue::from_static(value));
    }
    reply
}

fn json(status: StatusCode, value: serde_json::Value) -> Response {
    response(status, "application/json", Bytes::from(value.to_string()))
}

macro_rules! assets {
    ($($url:literal => ($name:literal,$mime:expr)),+ $(,)?) => {
        #[cfg(windows)]
        const ASSET_PATHS: &[&str]=&[$($url),+];
        fn asset(path: &str) -> Option<(&'static str, &'static [u8])> {
            match path {
                $($url => Some(($mime,include_bytes!(concat!("../../../app/web/",$name)) as &'static [u8])),)+
                _ => None
            }
        }
    };
}
const JS: &str="text/javascript; charset=utf-8";
    const CSS: &str="text/css; charset=utf-8";
    assets! {
        "/" => ("index.html","text/html; charset=utf-8"), "/app.js"=>("app.js",JS),
        "/app-images.js"=>("app-images.js",JS), "/app-status.js"=>("app-status.js",JS),
        "/markdown.js"=>("markdown.js",JS), "/hub.js"=>("hub.js",JS), "/hub-voice.js"=>("hub-voice.js",JS), "/hub-conversation.js"=>("hub-conversation.js",JS),
        "/hub-web.js"=>("hub-web.js",JS), "/hub-routing.js"=>("hub-routing.js",JS),
        "/settings.js"=>("settings.js",JS), "/ui.js"=>("ui.js",JS), "/i18n.js"=>("i18n.js",JS),
        "/translations.js"=>("translations.js",JS), "/features.js"=>("features.js",JS),
        "/toolsview.js"=>("toolsview.js",JS), "/capyfind.js"=>("capyfind.js",JS),
        "/capyplugins.js"=>("capyplugins.js",JS), "/capysend.js"=>("capysend.js",JS),
        "/capyshield.js"=>("capyshield.js",JS), "/devicechecks.js"=>("devicechecks.js",JS),
        "/meetings.js"=>("meetings.js",JS), "/scoreboard.js"=>("scoreboard.js",JS),
        "/shieldclient.js"=>("shieldclient.js",JS), "/shieldimage.js"=>("shieldimage.js",JS),
        "/liquid.css"=>("liquid.css",CSS), "/clipboard-workspace.css"=>("clipboard-workspace.css",CSS),
        "/tools-workspace.css"=>("tools-workspace.css",CSS), "/settings-workspace.css"=>("settings-workspace.css",CSS),
        "/plugins-workspace.css"=>("plugins-workspace.css",CSS), "/workspace.css"=>("workspace.css",CSS),
        "/navigation.css"=>("navigation.css",CSS), "/theme.css"=>("theme.css",CSS), "/favicon.ico"=>("favicon-32.png","image/png"),
        "/favicon-32.png"=>("favicon-32.png","image/png"), "/icon-192.png"=>("icon-192.png","image/png"),
    }

async fn handle(State(s): State<Arc<Session>>, request: Request) -> Response {
    let h=request.headers();
    let Some(host)=header_text(h,"host") else { return forbidden(); };
    if host != format!("127.0.0.1:{}",s.port) && host != format!("localhost:{}",s.port) { return forbidden(); }
    if h.contains_key("origin") && header_text(h,"origin") != Some(format!("http://{host}").as_str()) { return forbidden(); }
    if matches!(header_text(h,"sec-fetch-site"),Some("cross-site"|"same-site")) { return forbidden(); }
    let path=request.uri().path();
    let (query_token,kept,has_token)=token_fields(request.uri().query().unwrap_or(""));
    let cookie=header_text(h,"cookie").and_then(|cookies| cookies.split(';').map(str::trim).filter_map(|c| c.split_once('=')).find(|(key,_)| *key==s.cookie).map(|(_,v)|v));
    let launch = request.method()==Method::GET && path=="/";
    let authorized = (launch && query_token.as_deref().is_some_and(|v|s.valid(v))) ||
        cookie.or(header_text(h,"x-myrecall-token")).is_some_and(|v|s.valid(v));
    if !authorized {return forbidden();}
    if launch && has_token {
            let query=kept.join("&");
            let location=if query.is_empty(){"/".to_owned()}else{format!("/?{query}")};
            let Ok(location)=HeaderValue::from_str(&location) else{return forbidden();};
            let mut reply=response(StatusCode::SEE_OTHER,"text/plain",Bytes::new());
            reply.headers_mut().insert(header::LOCATION,location);
            let cookie=format!("{}={}; HttpOnly; SameSite=Strict; Path=/",s.cookie,s.token);
            reply.headers_mut().insert(header::SET_COOKIE,HeaderValue::from_str(&cookie).expect("token alphabet validated"));
            return reply;
        }
    let lease=s.activity.enter(request.method(),path);
    let reply=dispatch(s,request).await;
    match lease {Some(lease)=>lease.through_body(reply),None=>reply}
}

async fn dispatch(s:Arc<Session>,request:Request)->Response {
    let path=request.uri().path();
    let h=request.headers();
    if request.method()==Method::GET {
        if path=="/api/foreground" {return json(StatusCode::OK,s.activity.snapshot());}
        if let Some((mime,body))=asset(path) { return response(StatusCode::OK,mime,Bytes::from_static(body)); }
        #[cfg(windows)]
        if path == "/api/status" {
            if let Some(i)=s.installed.clone() {return status::handle(i).await;}
        }
        if path == "/api/native/status" {
            #[cfg(windows)]
            let installed = s.installed.is_some();
            #[cfg(not(windows))]
            let installed = false;
            return json(StatusCode::OK,serde_json::json!({
                "runtime":"rust","mode":if installed {"installed"} else {"side-by-side"},
                "installed_profile":installed
            }));
        }
        #[cfg(windows)]
        if path == "/api/memory" {
            let Some(installed)=s.installed.clone() else {
                return json(StatusCode::LOCKED,serde_json::json!({"locked":true}));
            };
            return memory::handle(installed).await;
        }
        #[cfg(windows)]
        if history::matches(path) || clips::matches(path) {
            let Some(installed) = s.installed.clone() else {
                return json(StatusCode::LOCKED,serde_json::json!({"locked":true}));
            };
            if history::matches(path) { return history::handle(installed,request).await; }
            return clips::handle(installed,request).await;
        }
        if path == "/api/lock/status" {
            #[cfg(windows)]
            if let Some(i) = s.installed.clone() {
                let status = tokio::task::spawn_blocking(move || i.status()).await
                    .unwrap_or_else(|_| serde_json::json!({"locked":true}));
                return json(StatusCode::OK, status);
            }
            return json(StatusCode::OK,serde_json::json!({"locked":true}));
        }
    }
    #[cfg(windows)]
    if request.method()==Method::POST && path=="/api/utilities/shield/custom-redact" {
        if header_text(h,"x-myrecall")!=Some("1") {return forbidden();}
        return chat::shieldreview::handle(&s,request).await;
    }
    #[cfg(windows)]
    if request.method()==Method::POST && matches!(path,"/api/memory/add"|"/api/memory/clear") {
        if header_text(h,"x-myrecall")!=Some("1") {return forbidden();}
        if let Some(i)=s.installed.clone(){return memory::change(i,request).await;}
        return json(StatusCode::LOCKED,serde_json::json!({"locked":true}));
    }
    #[cfg(windows)]
    if request.method()==Method::POST && clips::matches_write(path) {
        if header_text(h,"x-myrecall")!=Some("1") {return forbidden();}
        if let Some(i)=s.installed.clone() {return clips::handle(i,request).await;}
        return json(StatusCode::LOCKED,serde_json::json!({"locked":true}));
    }
    #[cfg(windows)]
    if (request.method()==Method::GET && path=="/api/hub/inbox") ||
       (request.method()==Method::POST && path=="/api/hub/inject") {
        let inject=path=="/api/hub/inject";
        if inject && header_text(h,"x-myrecall")!=Some("1") {return forbidden();}
        if let Some(i)=s.installed.clone() {return inbox::handle(i,s.inbox.clone(),request,inject).await;}
        if !inject {return json(StatusCode::OK,serde_json::json!([]));}
        return json(StatusCode::LOCKED,serde_json::json!({"locked":true}));
    }
    if request.method() == Method::POST && matches!(path, "/api/lock" | "/api/unlock") {
        if header_text(h,"x-myrecall") != Some("1") { return forbidden(); }
        #[cfg(windows)]
        if let Some(i) = s.installed.clone() {
            let unlock = path == "/api/unlock";
            if !empty_command(request).await { return json(StatusCode::BAD_REQUEST,serde_json::json!({"error":"Expected an empty command."})); }
            return match tokio::task::spawn_blocking(move || if unlock {i.unlock()} else {i.lock()}).await {
                Ok(value) => json(StatusCode::OK,value),
                Err(_) => json(StatusCode::SERVICE_UNAVAILABLE,serde_json::json!({"error":"Windows Hello unavailable."})),
            };
        }
        return json(StatusCode::LOCKED,serde_json::json!({"locked":true}));
    }
    if request.method() == Method::POST && matches!(path, "/api/chat" | "/api/webchat") {
        if header_text(h, "x-myrecall") != Some("1") { return forbidden(); }
        #[cfg(windows)]
        { let events = path == "/api/webchat"; return chat::handle(&s, request, events).await; }
        #[cfg(not(windows))]
        return json(StatusCode::LOCKED, serde_json::json!({"locked":true}));
    }
    if request.method()==Method::POST && path=="/api/shutdown" {
        if header_text(h,"x-myrecall")!=Some("1") {return forbidden();}
        if !empty_command(request).await {
            return json(StatusCode::BAD_REQUEST,serde_json::json!({"error":"Invalid shutdown request."}));
        }
        #[cfg(windows)]
        if let Some(i) = &s.installed { i.close(); }
        let _=s.stop.send(true);
        return json(StatusCode::OK,serde_json::json!({"ok":true}));
    }
    if path.starts_with("/api/") {return json(StatusCode::NOT_IMPLEMENTED,serde_json::json!({"error":"This route is available in the installed Capy service."}));}
    response(StatusCode::NOT_FOUND,"text/plain",Bytes::from_static(b"Not found"))
}
async fn empty_command(request: Request) -> bool {
    let body = tokio::time::timeout(std::time::Duration::from_secs(3), axum::body::to_bytes(request.into_body(),256)).await;
    matches!(body, Ok(Ok(ref b)) if b.is_empty() || serde_json::from_slice::<serde_json::Value>(b).ok() == Some(serde_json::json!({})))
}
fn forbidden()->Response { response(StatusCode::FORBIDDEN,"text/plain",Bytes::from_static(b"Forbidden")) }

pub fn router(session:Session)->Router {
    Router::new().fallback(handle).with_state(Arc::new(session))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn launch_token_is_stripped_without_reencoding_view() {
        let (token,rest,found)=token_fields("q=blue%20canoe&%74=valid&t=duplicate&view=home");
        assert!(found);assert_eq!(token.as_deref(),Some("valid"));assert_eq!(rest.join("&"),"q=blue%20canoe&view=home");
    }
    #[test]
    fn only_shipped_ui_assets_are_readable() {
        assert!(asset("/").unwrap().1.starts_with(b"<!"));
        assert!(asset("/app.js").is_some());
        assert!(asset("/app-images.js").is_some() && asset("/app-status.js").is_some());
        for path in ["/../config.json","/data/token.txt","/app.js/../token.txt","/%2e%2e", "/Cargo.lock"] {
            assert!(asset(path).is_none());
        }
    }
}
