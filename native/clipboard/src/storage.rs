//! Pure equivalent of the record preparation before clipstore.record opens its transaction.
use std::borrow::Cow;
use crate::{formats::{Clip, Error, safe_text}, storage_digest, Kind, MAX_PAYLOAD, MAX_PNG};

pub struct Record<'a> {
    pub kind: Kind,
    /// Use for lookup/embedding. Includes only basenames for file-list items.
    pub text: Cow<'a, str>,
    pub title: Option<&'a str>,
    pub digest: [u8; 32],
    /// Protect these exact bytes before storage. The digest is over the unencrypted original.
    pub payload: Option<&'a [u8]>,
}

/// Accepts capture output, not arbitrary native HTML or compressed image input. For rich or
/// image entries the caller must already have run its sanitizer or raster decoder/re-encoder.
/// This layer checks the database envelope, including the same image signature as clipstore.
pub fn prepare<'a>(
    kind: Kind, text: &'a str, payload: Option<&'a [u8]>, title: Option<&'a str>,
    granted: bool, mut permitted: impl FnMut(&str) -> bool,
) -> Result<Record<'a>, Error> {
    if !granted { return Err(Error::Disabled); }
    safe_text(text, &mut permitted)?;
    let mut stored = Cow::Borrowed(text);
    match (kind, payload) {
        (Kind::Text, None) => {}
        (Kind::Files, Some(bytes)) if !bytes.is_empty() && bytes.len() <= MAX_PAYLOAD => {
            let paths = serde_json::from_slice(bytes).map_err(|_| Error::InvalidDrop)?;
            stored = Cow::Owned(Clip::from_paths(paths, &mut permitted)?.storage_text());
        }
        (Kind::Rich, Some(bytes)) if !bytes.is_empty() && bytes.len() <= MAX_PAYLOAD => {}
        (Kind::Image, Some(bytes)) if bytes.len() <= MAX_PNG && bytes.starts_with(b"\x89PNG\r\n\x1a\n") => {}
        _ => return Err(Error::InvalidPayload),
    }
    let digest = storage_digest(kind, &stored, payload.unwrap_or_default()).ok_or(Error::TooLong)?;
    let title = if kind == Kind::Text { title } else { None };
    Ok(Record {kind, text:stored, title, digest, payload})
}
