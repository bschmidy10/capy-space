//! Buffer-only Windows clipboard adapter. The host owns the open/close and delayed render loop.
use crate::{Kind, MAX_FILES, MAX_TEXT};

pub const PRIVACY_FLAGS: [(&str, u32); 4] = [
    ("ExcludeClipboardContentFromMonitorProcessing", 1),
    ("Clipboard Viewer Ignore", 1),
    ("CanIncludeInClipboardHistory", 0),
    ("CanUploadToCloudClipboard", 0),
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Format {
    UnicodeText, FileDrop, Html, Png, MimePng, DibV5, Dib, MimeBmp, Jfif, Jpeg, MimeJpeg, Bitmap,
}

pub const IMAGE_ORDER: [Format; 9] = [
    Format::Png, Format::MimePng, Format::DibV5, Format::Dib, Format::MimeBmp,
    Format::Jfif, Format::Jpeg, Format::MimeJpeg, Format::Bitmap,
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    Disabled, Excluded, UnreadablePermission, NoFormat, Changed, InvalidText, TooLong, Sensitive,
    InvalidDrop, InvalidPath, InvalidPayload, Unreadable, NeedsWindowsAnsi, NeedsCodec(Format),
}

/// Effective user consent for the active sinks. The default grants nothing.
#[derive(Default, Clone, Copy)]
pub struct Consent { pub text: bool, pub media: bool, pub images: bool }

/// Callback presence and opt-ins used by Python ClipWatcher. None means the gate was omitted.
#[derive(Default, Clone, Copy)]
pub struct Sinks {
    pub on_text: bool,
    pub on_item: bool,
    pub on_image: bool,
    pub allow_text: Option<bool>,
    pub allow_media: bool,
    pub allow_images: Option<bool>,
}

pub struct Delivery {
    pub consent: Consent,
    pub image_to_item: bool,
    pub image_to_image_sink: bool,
    pub companion_to_text: bool,
}

impl Sinks {
    /// Recompute these routes at dispatch as well as before the read; never enable a route
    /// that was absent at capture. Each sink still requires its own current origin check.
    pub fn delivery(self) -> Delivery {
        let text = self.on_text && self.allow_text.unwrap_or(true);
        let media = self.on_item && self.allow_media;
        let independent = (self.on_image || self.on_item) && self.allow_images == Some(true);
        let legacy = media && (self.allow_images.is_none() || self.on_image);
        Delivery {
            consent: Consent { text, media, images: independent || legacy },
            image_to_item: legacy || (independent && !self.on_image),
            image_to_image_sink: independent && self.on_image,
            companion_to_text: self.on_image && independent && text && !media,
        }
    }
}

#[derive(Default, Clone, Copy)]
pub enum HistoryFlag<'a> {
    #[default]
    Absent,
    Unreadable,
    Data(&'a [u8]),
}

/// Only history permission affects local capture. Cloud permission is a separate Windows policy.
#[derive(Default, Clone, Copy)]
pub struct Markers<'a> {
    pub exclude_monitor: bool,
    pub viewer_ignore: bool,
    pub history: HistoryFlag<'a>,
}

impl Markers<'_> {
    pub fn check(self) -> Result<(), Error> {
        if self.exclude_monitor || self.viewer_ignore { return Err(Error::Excluded); }
        match self.history {
            HistoryFlag::Absent => Ok(()),
            HistoryFlag::Unreadable => Err(Error::UnreadablePermission),
            HistoryFlag::Data(bytes) => match bytes.get(..4) {
                Some([1, 0, 0, 0]) => Ok(()),
                Some(_) => Err(Error::Excluded),
                None => Err(Error::UnreadablePermission),
            },
        }
    }
}

pub fn preferred(consent: Consent, markers: Markers<'_>, formats: &[Format]) -> Result<Format, Error> {
    if !(consent.text || consent.media || consent.images) { return Err(Error::Disabled); }
    markers.check()?;
    if formats.contains(&Format::FileDrop) {
        if consent.media { return Ok(Format::FileDrop); }
    } else if consent.images {
        if let Some(best) = IMAGE_ORDER.iter().find(|f| formats.contains(f)) { return Ok(*best); }
    }
    if consent.media && formats.contains(&Format::Html) { return Ok(Format::Html); }
    if consent.text && formats.contains(&Format::UnicodeText) { return Ok(Format::UnicodeText); }
    Err(Error::NoFormat)
}

fn blank(s: &str) -> bool {
    s.chars().all(|c| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

pub(crate) fn safe_text(s: &str, permitted: &mut impl FnMut(&str) -> bool) -> Result<(), Error> {
    if s.len() > MAX_TEXT * 4 || s.contains('\0') || s.chars().count() > MAX_TEXT || blank(s) {
        return Err(Error::InvalidText);
    }
    if s.encode_utf16().count() > MAX_TEXT { return Err(Error::TooLong); }
    if !permitted(s) { return Err(Error::Sensitive); }
    Ok(())
}

pub(crate) fn unicode_text(data: &[u8]) -> Result<String, Error> {
    let mut units = Vec::new();
    for pair in data.chunks_exact(2).take(MAX_TEXT + 1) {
        let unit = u16::from_le_bytes([pair[0], pair[1]]);
        if unit == 0 { return String::from_utf16(&units).map_err(|_| Error::InvalidText); }
        units.push(unit);
    }
    Err(Error::TooLong)
}

fn windows_text(s: &str) -> Vec<u8> {
    s.encode_utf16().chain([0]).flat_map(u16::to_le_bytes).collect()
}

fn validate_path(name: &str) -> bool {
    if name.is_empty() || name.len() > 4 * MAX_TEXT || name.chars().any(|c| c < ' ') { return false; }
    let normalized = name.replace('/', "\\");
    let bytes = normalized.as_bytes();
    let tail = if let Some(unc) = normalized.strip_prefix("\\\\") {
        let mut parts = unc.splitn(3, '\\');
        let server = parts.next().unwrap_or("");
        let share = parts.next().unwrap_or("");
        if [server,share].iter().any(|s| s.is_empty() || matches!(*s, "." | "..") || s.contains([':', '*', '?', '"', '<', '>', '|'])) {
            return false;
        }
        parts.next().unwrap_or("")
    } else if bytes.len() >= 3 && bytes[0].is_ascii_alphabetic() && &bytes[1..3] == b":\\" {
        &normalized[3..]
    } else { return false; };
    !tail.contains([':', '*', '?', '"', '<', '>', '|']) && !tail.split('\\').any(|part| part == "..")
}

#[cfg(windows)]
fn ansi_text(data: &[u8]) -> Result<String, Error> {
    // mbcs from Python uses the Windows ANSI code page; this function never resolves a path.
    #[link(name = "kernel32")]
    extern "system" {
        fn MultiByteToWideChar(page: u32, flags: u32, src: *const u8, n: i32, dst: *mut u16, cap: i32) -> i32;
    }
    let len = i32::try_from(data.len()).map_err(|_| Error::InvalidDrop)?;
    // SAFETY: bounded input and output slices remain live for each synchronous Win32 call.
    let count = unsafe { MultiByteToWideChar(0, 8, data.as_ptr(), len, std::ptr::null_mut(), 0) };
    if count <= 0 { return Err(Error::InvalidDrop); }
    let mut units = vec![0u16; count as usize];
    let written = unsafe { MultiByteToWideChar(0, 8, data.as_ptr(), len, units.as_mut_ptr(), count) };
    if written != count { return Err(Error::InvalidDrop); }
    String::from_utf16(&units).map_err(|_| Error::InvalidDrop)
}

#[cfg(not(windows))]
fn ansi_text(data: &[u8]) -> Result<String, Error> {
    if !data.is_ascii() { return Err(Error::NeedsWindowsAnsi); }
    Ok(String::from_utf8(data.to_vec()).unwrap())
}

pub(crate) fn capture_drop(data: &[u8], permitted: &mut impl FnMut(&str) -> bool) -> Result<Clip, Error> {
    if !(20..=MAX_TEXT * 2 + 1024).contains(&data.len()) { return Err(Error::InvalidDrop); }
    let offset = u32::from_le_bytes(data[..4].try_into().unwrap()) as usize;
    let wide = data[16..20] != [0; 4];
    if !(20..data.len()).contains(&offset) || (wide && offset % 2 != 0) { return Err(Error::InvalidDrop); }
    let buf = &data[offset..];
    let decoded = if wide {
        if buf.len() % 2 != 0 { return Err(Error::InvalidDrop); }
        let units: Vec<_> = buf.chunks_exact(2).map(|p| u16::from_le_bytes([p[0],p[1]])).collect();
        String::from_utf16(&units).map_err(|_| Error::InvalidDrop)?
    } else { ansi_text(buf)? };
    let (names, pad) = decoded.split_once("\0\0").ok_or(Error::InvalidDrop)?;
    if pad.chars().any(|c| c != '\0') { return Err(Error::InvalidDrop); }
    let paths: Vec<_> = names.split('\0').take(MAX_FILES + 1).map(str::to_owned).collect();
    Clip::from_paths(paths, permitted)
}

/// The full paths and payload are sensitive. Only storage_text belongs in the file search index.
pub struct Clip { text: String, paths: Vec<String> }

impl Clip {
    pub(crate) fn from_paths(paths: Vec<String>, permitted: &mut impl FnMut(&str) -> bool) -> Result<Self, Error> {
        if paths.is_empty() || paths.len() > MAX_FILES || paths.iter().any(|name| !validate_path(name)) {
            return Err(Error::InvalidPath);
        }
        let text = paths.join("\n");
        safe_text(&text, permitted)?;
        Ok(Self {text, paths})
    }

    /// Revalidate the (kind, full display text, decrypted payload) returned by clipstore.entry.
    /// Legacy file payloads may contain escaped Unicode or different JSON spacing.
    pub fn from_entry(kind: Kind, text: &str, payload: Option<&[u8]>, granted: bool,
                      mut permitted: impl FnMut(&str) -> bool) -> Result<Self, Error> {
        if !granted { return Err(Error::Disabled); }
        safe_text(text, &mut permitted)?;
        match kind {
            Kind::Text if payload.unwrap_or_default().is_empty() => Ok(Self {text:text.to_owned(), paths:Vec::new()}),
            Kind::Text => Err(Error::InvalidText),
            Kind::Files => {
                let raw = payload.filter(|p| !p.is_empty() && p.len() <= 128 * 1024).ok_or(Error::InvalidDrop)?;
                let paths = serde_json::from_slice(raw).map_err(|_| Error::InvalidDrop)?;
                let clip = Self::from_paths(paths, &mut permitted)?;
                if clip.text != text { return Err(Error::InvalidDrop); }
                Ok(clip)
            }
            Kind::Rich => Err(Error::NeedsCodec(Format::Html)),
            Kind::Image => Err(Error::NeedsCodec(Format::Png)),
        }
    }

    pub fn kind(&self) -> Kind { if self.paths.is_empty() { Kind::Text } else { Kind::Files } }
    pub fn text(&self) -> &str { &self.text }
    pub fn storage_text(&self) -> String {
        if self.paths.is_empty() { return self.text.clone(); }
        self.paths.iter().map(|p| p.trim_end_matches(['\\','/']).rsplit(['\\','/']).next().unwrap_or(""))
            .collect::<Vec<_>>().join("\n")
    }

    /// Python json.dumps(paths, ensure_ascii=False), with its default ", " separator.
    pub fn payload(&self) -> Option<Vec<u8>> {
        if self.paths.is_empty() { return None; }
        let mut json = String::from("[");
        for (i, path) in self.paths.iter().enumerate() {
            if i != 0 { json.push_str(", "); }
            json.push_str(&serde_json::to_string(path).expect("UTF-8 path serializes to a JSON string"));
        }
        json.push(']');
        Some(json.into_bytes())
    }

    /// Prepare blocks in publication order. The host must recheck its grant *inside* OpenClipboard
    /// before EmptyClipboard, publish markers first, and clear any partial publication on error.
    pub fn restore(&self, plain: bool, granted: bool, mut permitted: impl FnMut(&str) -> bool)
        -> Result<Vec<Block>, Error> {
        if !granted { return Err(Error::Disabled); }
        safe_text(&self.text, &mut permitted)?;
        let mut blocks: Vec<_> = PRIVACY_FLAGS.iter().map(|&(name,value)| Block {
            format: WindowsFormat::Registered(name), bytes: value.to_le_bytes().to_vec(),
        }).collect();
        if !plain && !self.paths.is_empty() {
            let mut bytes = vec![0; 20];
            bytes[..4].copy_from_slice(&20u32.to_le_bytes());
            bytes[16..20].copy_from_slice(&1u32.to_le_bytes());
            for path in &self.paths { bytes.extend(windows_text(path)); }
            bytes.extend([0,0]);
            blocks.push(Block {format: WindowsFormat::Standard(15), bytes});
        }
        blocks.push(Block {format: WindowsFormat::Standard(13), bytes: windows_text(&self.text)});
        Ok(blocks)
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum WindowsFormat { Standard(u32), Registered(&'static str) }
pub struct Block { pub format: WindowsFormat, pub bytes: Vec<u8> }

/// Normalize a single publication. read receives an HGLOBAL byte limit (bounded prefix for
/// Unicode, whole block for HDROP). current must re-evaluate source/sequence and consent.
/// permitted must run the production sensitive-content screen and return false on failure.
/// NeedsCodec transfers the entire publication back to the existing rich/image capture path.
pub fn capture(
    consent: Consent, markers: Markers<'_>, formats: &[Format],
    mut read: impl FnMut(Format, usize) -> Result<Vec<u8>, Error>,
    mut current: impl FnMut() -> bool, mut permitted: impl FnMut(&str) -> bool,
) -> Result<Clip, Error> {
    let format = preferred(consent, markers, formats)?;
    if !current() { return Err(Error::Changed); }
    if !matches!(format, Format::UnicodeText | Format::FileDrop) { return Err(Error::NeedsCodec(format)); }
    let plain = if formats.contains(&Format::UnicodeText) {
        let s = unicode_text(&read(Format::UnicodeText, 2 * (MAX_TEXT + 1))?)?;
        if !blank(&s) { safe_text(&s, &mut permitted)?; }
        Some(s)
    } else { None };
    if !current() { return Err(Error::Changed); }
    let clip = if format == Format::FileDrop {
        capture_drop(&read(format, MAX_TEXT * 2 + 1024)?, &mut permitted)?
    } else {
        let text = plain.filter(|s| !blank(s)).ok_or(Error::InvalidText)?;
        Clip {text, paths: Vec::new()}
    };
    if !current() { return Err(Error::Changed); }
    Ok(clip)
}
