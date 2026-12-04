//! Bounded local GenieX inference. The CLI uses only public synthetic cases.
//! On Windows private chat requires the host's live process handle and original grant.
mod http;
mod sse;
#[cfg(windows)]
mod ffi;
#[cfg(windows)]
mod private;
#[cfg(windows)]
mod raster;
#[cfg(windows)]
pub use raster::normalize_inline_image;
#[cfg(windows)]
pub use private::{stream_hub_chat, stream_private, wait_private_ready, ChatMessage, ChatPart, PrivateEngine, Role};

use http::{invalid, Guard, Route};
use serde_json::{json, Value};
use std::io;
use std::time::{Duration, Instant};

pub const DEFAULT_PORT: u16 = 18181;
pub const MODEL: &str = "local/capy-chat-vl:Q4_0";
pub const ARTIFACT: &str = "capy-chat-Q4_0.gguf";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Example {
    Sentence,
    Picture,
    Pair,
}

fn expected(model: &str) -> bool {
    // These are model labels. Private dispatch separately attests the connected OS process.
    if matches!(model, MODEL | ARTIFACT) {
        return true;
    }
    let id = model.replace('\\', "/");
    let relative = format!(".cache/geniex/models/local/capy-chat-vl/{ARTIFACT}");
    if id == relative {
        return true;
    }
    std::env::home_dir()
        .filter(|home| home.is_absolute())
        .and_then(|home| home.join(relative).into_os_string().into_string().ok())
        .is_some_and(|installed| id == installed.replace('\\', "/"))
}

fn payload(example: Example) -> io::Result<Vec<u8>> {
    const SENTENCE: &str = "The blue canoe is ready for the clipboard test.";
    const QUESTION: &str = "Identify the objects, their colors and the background color. Which way does the straight line slope from left to right?";
    let content = match example {
        Example::Sentence => json!(format!("Repeat this sentence exactly: {SENTENCE}")),
        Example::Picture | Example::Pair => {
            let question = if example == Example::Pair {
                format!("Sentence: {SENTENCE}\nRepeat the sentence exactly. Then answer about the picture: {QUESTION}")
            } else { QUESTION.to_owned() };
            json!([{"type":"text", "text":question}, {"type":"image_url", "image_url":{
                "url":include_str!("../fixtures/picture.data-url").trim_end()}}])
        }
    };
    let data = serde_json::to_vec(&json!({
        "model": MODEL, "messages": [{"role":"user","content":content}],
        "stream":true, "max_tokens":128, "temperature":0
    }))?;
    if data.len() > 256 * 1024 { return Err(invalid("example exceeds input limit")); }
    Ok(data)
}

/// Stream only answer deltas. Returning an error from the sink drops the
/// connection. The cancellation predicate is also polled during idle reads.
pub fn stream_example(
    port: u16, example: Example, cancelled: impl Fn() -> bool,
    emit: impl FnMut(&str) -> io::Result<()>,
) -> io::Result<()> {
    if port == 0 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid model port"));
    }
    let guard = Guard { deadline: Instant::now() + Duration::from_secs(90), cancelled: &cancelled, authorize: &|| Ok(()) };
    let mut metadata = Vec::new();
    http::request(port, Route::Models, &guard, |_| Ok(()), |part| {
        metadata.extend_from_slice(part);
        Ok(false)
    })?;
    let models: Value = serde_json::from_slice(&metadata).map_err(|_| invalid("invalid local model list"))?;
    if !models["data"].as_array().is_some_and(|entries| entries.iter().any(|entry| {
        entry["id"].as_str().is_some_and(expected)
    })) {
        return Err(invalid("expected GenieX model is unavailable"));
    }
    chat(port, &payload(example)?, &guard, |_| Ok(()), emit)
}

fn chat(port: u16, request: &[u8], guard: &Guard<'_>,
        verify_peer: impl FnOnce(&std::net::TcpStream) -> io::Result<()>,
        mut emit: impl FnMut(&str) -> io::Result<()>) -> io::Result<()> {
    let mut stream = sse::Events::new(|delta: &str| {
        guard.check()?;
        emit(delta)?;
        guard.check()
    });
    http::request(port, Route::Chat(request), guard, verify_peer, |part| {
        guard.check()?;
        stream.feed(part)
    })?;
    guard.check()?;
    stream.finish()
}
