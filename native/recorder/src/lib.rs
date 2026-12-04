//! One recording attempt. The trusted host supplies live settings, session state and the
//! commit fence. The crate never starts a background thread or opens a default profile.
#![cfg(windows)]
pub mod policy;
pub mod host;
pub mod surface;
mod protection;
pub mod raster;
pub mod storage;

use std::{
    collections::{hash_map::RandomState, HashSet},
    hash::BuildHasher, time::Duration,
};
use policy::{Policy, State, Subject};
use raster::Raster;
use storage::Writer;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Skip {
    Locked,
    Paused,
    Idle,
    Battery,
    Unknown,
    Excluded,
    Changed,
    NoVisualChange,
    NoTextChange,
    Sensitive,
    Capture,
    Ocr,
    Encoding,
    Storage,
    Collision,
}
pub type Result<T> = std::result::Result<T, Skip>;

/// All methods are local trusted-host calls, independent of UI requests. State must
/// revoke the original epoch on pause, lock, exclusion edits and session replacement.
pub trait Authority {
    fn state(&self) -> Result<State>;
    /// Called only after the state/idle/battery checks. Include fresh browser evidence.
    fn subject(&self) -> Result<Subject>;
    /// Serialize this closure with grant, pause and settings revocation. The recorder
    /// repeats its own state/subject checks inside the fence immediately before COMMIT.
    fn with_commit_fence<T>(&self, commit: impl FnOnce() -> Result<T>) -> Result<T>;
}

/// Short-lived, constructed only after a live grant/subject/policy check.
pub struct CapturePermit<'a> {
    subject: &'a Subject,
    check: &'a dyn Fn() -> Result<()>,
}
impl CapturePermit<'_> {
    pub fn subject(&self) -> Result<&Subject> {
        (self.check)()?;
        Ok(self.subject)
    }
}

pub trait Source {
    fn capture(&self, permit: &CapturePermit<'_>) -> Result<Raster>;
}
pub trait Recognizer {
    fn text(&self, raster: &Raster) -> Result<String>;
    fn filtered(&self, raster: &mut Raster, protect: bool) -> Result<String> {
        let text = self.text(raster)?;
        if protect && protection::sensitive(&text) {
            return Err(Skip::Sensitive);
        }
        Ok(text)
    }
}
pub struct WindowsOcr;
impl Recognizer for WindowsOcr {
    fn text(&self, raster: &Raster) -> Result<String> {
        let lines = recognize_lines(raster)?;
        lines.as_array().ok_or(Skip::Ocr)?.iter().map(|l|
                        {
                            l.get("text").and_then(|t| t.as_str()).ok_or(Skip::Ocr)
                        }).collect::<Result<Vec<_>>>().map(|lines| lines.join("\n"))
    }
    fn filtered(&self, raster: &mut Raster, protect: bool) -> Result<String> {
        if !protect { return self.text(raster); }
        let lines = recognize_lines(raster)?;
        protection::redact(raster, &lines)
    }
}
fn recognize_lines(raster: &Raster) -> Result<serde_json::Value> {
    let bytes =
        capy_vision::recognize(raster.width(), raster.height(),
                    raster.bgra()).map_err(|_| Skip::Ocr)?;
    serde_json::from_slice(&bytes).map_err(|_| Skip::Ocr)
}

/// A trusted WebP codec. Called only with an admitted raster. Respect the supplied
/// legacy quality; do not persist intermediate plaintext or follow user-supplied paths.
pub trait WebpEncoder {
    fn encode(&self, raster: &Raster, quality: u8) -> Result<Vec<u8>>;
}

struct Baseline {
    subject: u64,
    gray: Vec<u8>,
    words: HashSet<u64>,
}

#[derive(Default)]
pub struct Recorder {
    salt: RandomState,
    last: Option<Baseline>,
}

impl Recorder {
    /// Also call from the host's lock/pause notification while its recorder is idle.
    pub fn clear(&mut self) { self.last = None; }

    /// Schedule from the configured interval and the current power mode. Stop waits
    /// should remain interruptible by the owning worker.
    pub fn interval(policy: &Policy, state: &State) -> Result<Duration> {
        policy.validate()?;
        let multiplier =
            if state.power == policy::Power::Full { 1 } else { 2 };
        Ok(Duration::from_secs(policy.interval_seconds * multiplier))
    }

    pub fn tick(&mut self, host: &impl Authority, source: &impl Source,
        ocr: &impl Recognizer, encoder: &impl WebpEncoder, writer: &Writer)
        -> Result<i64> {
        let result = self.attempt(host, source, ocr, encoder, writer);
        if !matches!(result, Ok(_) |
                    Err(Skip::NoVisualChange | Skip::NoTextChange)) {
            self.clear();
        }
        result
    }

    fn attempt(&mut self, host: &impl Authority, source: &impl Source,
        ocr: &impl Recognizer, encoder: &impl WebpEncoder, writer: &Writer)
        -> Result<i64> {
        let state = host.state()?;
        let policy = &state.policy;
        state.admit()?;
        let subject = host.subject()?;
        policy.admit(&subject)?;
        let check =
            ||
                {
                    let now = host.state()?;
                    now.admit()?;
                    if state.grant != now.grant || state.epoch != now.epoch ||
                            state.policy != now.policy {
                        return Err(Skip::Changed);
                    }
                    let target = host.subject()?;
                    now.policy.admit(&target)?;
                    if target != subject { return Err(Skip::Changed); }
                    // Browser/provider checks may block while lock or pause is triggered.
                    let end = host.state()?;
                    end.admit()?;
                    if end.grant != state.grant || end.epoch != state.epoch ||
                            end.policy != state.policy {
                        return Err(Skip::Changed);
                    }
                    Ok(())
                };
        check()?;
        let mut raster =
            source.capture(&CapturePermit {
                            subject: &subject,
                            check: &check,
                        })?;
        check()?;
        let identity =
            self.salt.hash_one((&subject, state.epoch, state.grant,
                    raster.width(), raster.height()));
        let last = self.last.as_ref().filter(|b| b.subject == identity);
        let gray = raster.fingerprint();
        if last.is_some_and(|b|
                    raster::difference(&b.gray, &gray) < policy.min_change) {
            return Err(Skip::NoVisualChange);
        }
        let text = ocr.filtered(&mut raster, policy.redact_secrets)?;
        check()?;
        if text.len() > 2 * 1024 * 1024 ||
                (policy.redact_secrets && text.trim().is_empty()) {
            return Err(Skip::Ocr);
        }
        if policy.redact_secrets &&
                (protection::sensitive(&text) ||
                            protection::sensitive(&subject.title) ||
                        protection::sensitive(&subject.app)) {
            // Absence of reliable word geometry must never produce an unmasked stored screenshot.
            return Err(Skip::Sensitive);
        }
        let words: HashSet<_> =
            text.to_lowercase().split(|c: char|
                                !c.is_alphanumeric() &&
                                    c !=
                                        '_').filter(|w|
                            w.chars().count() >=
                                3).map(|w| self.salt.hash_one(w)).collect();
        if let Some(last) = last {
            let union = words.union(&last.words).count();
            if union > 0 &&
                    (words.symmetric_difference(&last.words).count() as f64 /
                                union as f64) < policy.min_text_change {
                return Err(Skip::NoTextChange);
            }
        }
        let full =
            raster.resize_to_width(policy.max_width.min(raster.width()))?;
        let thumb = raster.resize_to_width(360)?;
        let image = encoder.encode(&full, policy.quality)?;
        check()?;
        let small_image = encoder.encode(&thumb, 55)?;
        check()?;
        raster::validate_webp(&image, full.width(), full.height())?;
        raster::validate_webp(&small_image, thumb.width(), thumb.height())?;
        let id =
            writer.save(host, &check, &subject, &text, &full, &image,
                    &small_image)?;
        self.last =
            Some(Baseline {
                    subject: identity,
                    words,
                    gray: raster.fingerprint(),
                });
        Ok(id)
    }
}
