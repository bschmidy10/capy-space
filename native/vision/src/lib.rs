//! On-device image recognition using the Windows inbox engines. The inputs are
//! decoded raster data in memory; neither operation takes a filename or URL.
#[cfg(windows)]
mod windows_vision;
#[cfg(windows)]
pub use windows_vision::{face_boxes, recognize};
#[cfg(windows)]
mod ffi;
