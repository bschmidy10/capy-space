//! Typed-text review for Capy Shield. It runs locally and exposes no network transport.

mod ffi;
mod word_ranges;
pub mod text;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    InvalidRequest,
    Unavailable,
}
