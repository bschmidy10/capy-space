//! Clipboard normalization, identity, retention and transaction-scoped storage operations.
mod ffi;
mod fold;
pub mod query;
pub mod writer;
pub mod manager;
pub mod transfer;
#[cfg(windows)] pub mod selected;
pub mod html;
#[cfg(windows)] pub mod image;
#[cfg(windows)] pub mod win32;
#[cfg(windows)] pub mod watch;
mod digest;
pub mod formats;
pub mod retention;
pub mod storage;

pub use digest::storage_digest;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind { Text, Rich, Files, Image }

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Self::Text => "text",
            Self::Rich => "rich",
            Self::Files => "files",
            Self::Image => "image",
        }
    }
}

pub const MAX_TEXT: usize = 20_000; // UTF-16 units
pub const MAX_FILES: usize = 128;
pub const MAX_PAYLOAD: usize = 4 * 1024 * 1024;
pub const MAX_PNG: usize = 32 * 1024 * 1024;
pub const MAX_IMAGE_SIDE: u32 = 16_384;
pub const MAX_IMAGE_PIXELS: u32 = 24 * 1024 * 1024;

pub fn valid_image_dimensions(width: u32, height: u32) -> bool {
    width > 0 && height > 0 && width <= MAX_IMAGE_SIDE && height <= MAX_IMAGE_SIDE
        && width * height <= MAX_IMAGE_PIXELS
}
