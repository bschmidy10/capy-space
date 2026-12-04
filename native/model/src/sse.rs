use crate::{expected, http::invalid};
use serde_json::Value;
use std::io;

const FRAME: usize = 32 * 1024;

pub(crate) struct Events<F> {
    emit: F,
    line: Vec<u8>,
    data: Vec<u8>,
    first_line: bool,
    after_cr: bool,
    identity: bool,
    done: bool,
    frames: usize,
    output: usize,
    has_answer: bool,
}

impl<F: FnMut(&str) -> io::Result<()>> Events<F> {
    pub fn new(emit: F) -> Self {
        Self { emit, line: Vec::new(), data: Vec::new(), first_line: true, after_cr: false,
            identity: false, done: false, frames: 0, output: 0, has_answer: false }
    }

    pub fn feed(&mut self, part: &[u8]) -> io::Result<bool> {
        for &byte in part {
            if self.done { break; }
            if self.after_cr && byte == b'\n' {
                self.after_cr = false;
                continue;
            }
            self.after_cr = byte == b'\r';
            if byte == b'\r' || byte == b'\n' {
                self.end_line()?;
            } else {
                if self.line.len() >= FRAME { return Err(invalid("SSE line too large")); }
                self.line.push(byte);
            }
        }
        Ok(self.done)
    }

    fn end_line(&mut self) -> io::Result<()> {
        // Decode JSON only after a whole SSE event. A UTF-8 character may span
        // socket reads, HTTP chunks, or both.
        let mut field = self.line.as_slice();
        if self.first_line {
            field = field.strip_prefix(b"\xef\xbb\xbf").unwrap_or(field);
            self.first_line = false;
        }
        if field.is_empty() {
            if !self.data.is_empty() {
                self.data.pop(); // final SSE data-field newline
                self.event()?;
                self.data.clear();
            }
        } else if field == b"data" || field.starts_with(b"data:") {
            let value = field.get(5..).unwrap_or_default();
            let value = value.strip_prefix(b" ").unwrap_or(value);
            if self.data.len() + value.len() + 1 > FRAME { return Err(invalid("SSE event too large")); }
            self.data.extend_from_slice(value);
            self.data.push(b'\n');
        }
        self.line.clear();
        Ok(())
    }

    fn event(&mut self) -> io::Result<()> {
        self.frames += 1;
        if self.frames > 2048 { return Err(invalid("too many SSE events")); }
        if self.data == b"[DONE]" {
            self.done = true;
            return Ok(());
        }
        let packet: Value = serde_json::from_slice(&self.data).map_err(|_| invalid("invalid model event"))?;
        if !packet.is_object() || packet.get("error").is_some() {
            return Err(invalid("model stream failed"));
        }
        if let Some(model) = packet.get("model") {
            if !model.as_str().is_some_and(expected) {
                return Err(invalid("unexpected streaming model identity"));
            }
            self.identity = true;
        }
        let choices = packet["choices"].as_array().ok_or_else(|| invalid("invalid model choices"))?;
        if choices.is_empty() { return Ok(()); } // usage-only event
        let choice = &choices[0];
        if choices.len() != 1 || choice.get("index").is_some_and(|i| i.as_u64() != Some(0)) {
            return Err(invalid("unexpected model choice"));
        }
        if let Some(value) = choice["delta"].get("content").filter(|v| !v.is_null()) {
            if !self.identity { return Err(invalid("unidentified model stream")); }
            let text = value.as_str().ok_or_else(|| invalid("invalid model answer delta"))?;
            self.output += text.len();
            if self.output > 32 * 1024 { return Err(invalid("model answer too large")); }
            if !text.is_empty() {
                (self.emit)(text)?;
                self.has_answer |= !text.trim().is_empty();
            }
        }
        Ok(())
    }

    pub fn finish(self) -> io::Result<()> {
        if self.done && self.has_answer { Ok(()) } else { Err(invalid("incomplete or empty model answer")) }
    }
}
