use crate::Kind;
use sha2::{Digest, Sha256};

/// Match clipstore._digest. For files, supply the stored basenames and exact original
/// unencrypted JSON bytes. Incremental updates avoid duplicating large image payloads.
pub fn storage_digest(kind: Kind, text: &str, payload: &[u8]) -> Option<[u8; 32]> {
    let size = u32::try_from(text.len()).ok()?;
    let mut hash = Sha256::new();
    hash.update(kind.name().as_bytes());
    hash.update([0]);
    hash.update(size.to_be_bytes());
    hash.update(text.as_bytes());
    hash.update(payload);
    Some(hash.finalize().into())
}
