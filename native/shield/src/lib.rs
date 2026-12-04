//! Offline port of the fixed public Shield/plugin transaction. Create one ledger
//! per installation. The trusted host supplies a fresh, coherent policy and Hello
//! snapshot at each authorization boundary and calls `revoke` on lock. Snapshot
//! callbacks must not re-enter the ledger. Client JSON never supplies authority.
//!
//! The local client bearer key in shieldclient.py is for private inference only.
//! Typed-text review is local. Neither review path exposes a network transport.

mod catalog;
mod ffi;
mod token;
mod word_ranges;
pub mod text;

use catalog::Destination;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

const TTL: Duration = Duration::from_secs(90);
const CAPACITY: usize = 64;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    InvalidRequest,
    UnsupportedSelection,
    Unauthorized,
    InvalidPreview,
    ReviewMismatch,
    Capacity,
    MailboxFull,
    Unavailable,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Route {
    Shield,
    Plugins,
}

/// Host-only evidence. hello_session.grant_id() returns a verified 16-byte
/// broker nonce. A missing grant or the protection-disabled sentinel cannot
/// be represented as a verified nonce by a length-checked adapter.
#[derive(Clone, Eq, PartialEq)]
pub struct HostEvidence {
    pub installation: PathBuf,
    pub unlocked: bool,
    pub hello_grant: Option<[u8; 16]>,
    pub healthy: bool,
    pub enabled: bool,
    pub revision: String,
}

impl HostEvidence {
    fn valid(&self) -> bool {
        let revision = &self.revision;
        let valid_revision = (self.enabled && revision == "default")
            || (revision.len() == 32
                && revision.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)));
        self.unlocked && self.healthy && self.hello_grant.is_some() && valid_revision
    }
}

/// Same serialized fields as the Python fixed-public preview. This UI copy is
/// independent of the bytes stored in the ledger. Keep tokens out of logs.
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Preview {
    pub provider: String,
    pub endpoint: String,
    pub model: String,
    pub body: String,
    pub token: String,
    pub expires_in: u64,
    pub confirmable: bool,
}

struct Pending {
    route: Route,
    evidence: Arc<HostEvidence>,
    expires: Instant,
    target: Destination,
    body: Box<[u8]>,
}

/// Non-cloneable. Consumed on any delivery attempt; dropping it cancels delivery.
pub struct Approved(Pending);

#[derive(Default)]
struct State {
    current: Option<Arc<HostEvidence>>,
    pending: HashMap<String, Pending>,
}

impl State {
    fn revoke(&mut self) {
        self.pending.clear();
        self.current = None;
    }
}

pub struct Transactions {
    installation: PathBuf,
    evidence: Box<dyn Fn() -> Option<HostEvidence> + Send + Sync>,
    now: Box<dyn Fn() -> Instant + Send + Sync>,
    state: Mutex<State>,
}

fn parse<T: DeserializeOwned>(json: &[u8]) -> Result<T, Error> {
    // Only catalog identifiers or one token belong in these envelopes.
    if json.len() > 4096 || json.iter().copied().find(|b| !b.is_ascii_whitespace()) != Some(b'{') {
        return Err(Error::InvalidRequest);
    }
    serde_json::from_slice(json).map_err(|_| Error::InvalidRequest)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TokenRequest {
    token: String,
}

fn request_token(json: &[u8]) -> Result<String, Error> {
    let request: TokenRequest = parse(json)?;
    if request.token.len() != 43 || !request.token.bytes()
        .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_') {
        return Err(Error::InvalidPreview);
    }
    Ok(request.token)
}

impl Transactions {
    pub fn new(
        installation: PathBuf,
        evidence: impl Fn() -> Option<HostEvidence> + Send + Sync + 'static,
    ) -> Self {
        Self { installation, evidence: Box::new(evidence), now: Box::new(Instant::now),
               state: Mutex::new(State::default()) }
    }

    fn lock(&self) -> Result<MutexGuard<'_, State>, Error> {
        self.state.lock().map_err(|_| Error::Unavailable)
    }

    fn current(&self, state: &mut State) -> Result<Arc<HostEvidence>, Error> {
        let now = (self.now)();
        state.pending.retain(|_, item| item.expires > now);
        let observed = (self.evidence)().filter(|e| {
            !self.installation.as_os_str().is_empty() && e.installation == self.installation && e.valid()
        });
        let Some(evidence) = observed else {
            state.revoke();
            return Err(Error::Unauthorized);
        };
        if let Some(current) = &state.current {
            if current.as_ref() == &evidence {
                return Ok(Arc::clone(current));
            }
        }
        state.revoke();
        let current = Arc::new(evidence);
        state.current = Some(Arc::clone(&current));
        Ok(current)
    }

    /// Invalidates outstanding confirmations as well as pending tokens. Equal
    /// evidence observed after unlock gets a new identity.
    pub fn revoke(&self) -> Result<(), Error> {
        self.lock()?.revoke();
        Ok(())
    }

    pub fn preview(&self, route: Route, request: &[u8]) -> Result<Preview, Error> {
        let mut state = self.lock()?;
        let issued = self.current(&mut state)?;
        let (target, body) = catalog::prepare(route, request)?;
        let token = token::issue()?;
        let evidence = self.current(&mut state)?;
        if !Arc::ptr_eq(&issued, &evidence) {
            return Err(Error::InvalidPreview);
        }
        if state.pending.len() >= CAPACITY {
            return Err(Error::Capacity);
        }
        if state.pending.contains_key(&token) {
            return Err(Error::Unavailable);
        }
        let item = Pending {
            route, evidence, target, expires: (self.now)() + TTL,
            body: body.as_bytes().into(),
        };
        state.pending.insert(token.clone(), item);
        Ok(Preview {
            provider: "OpenAI".into(), model: target.model().into(),
            endpoint: target.endpoint().into(), body, token, expires_in: TTL.as_secs(), confirmable: true,
        })
    }

    fn take(&self, route: Route, token: &str) -> Result<Option<Pending>, Error> {
        let mut state = self.lock()?;
        self.current(&mut state)?;
        if state.pending.get(token).map(|item| item.route) != Some(route) {
            return Ok(None);
        }
        Ok(state.pending.remove(token))
    }

    pub fn discard(&self, route: Route, request: &[u8]) -> Result<bool, Error> {
        Ok(self.take(route, &request_token(request)?)?.is_some())
    }

    /// Trusted UI calls this only on explicit approval. The JSON envelope accepts
    /// only the token. The separate display evidence must match the entire review;
    /// a mismatched review burns the token. Neither can replace the stored bytes.
    pub fn begin_confirm(
        &self, route: Route, request: &[u8], displayed: &Preview,
    ) -> Result<Approved, Error> {
        let token = request_token(request)?;
        let item = self.take(route, &token)?.ok_or(Error::InvalidPreview)?;
        if displayed.token != token || !displayed.confirmable || displayed.expires_in != TTL.as_secs()
            || displayed.provider != "OpenAI" || displayed.model != item.target.model()
            || displayed.endpoint != item.target.endpoint() || displayed.body.as_bytes() != item.body.as_ref() {
            return Err(Error::ReviewMismatch);
        }
        Ok(Approved(item))
    }

    /// The only delivery boundary is a one-slot in-memory mailbox. Recheck after
    /// taking the token, immediately before transferring ownership of the exact bytes.
    pub fn deliver_offline(&self, approved: Approved, mailbox: &mut OfflineMailbox) -> Result<(), Error> {
        let item = approved.0;
        let mut state = self.lock()?;
        let current = self.current(&mut state)?;
        if !Arc::ptr_eq(&current, &item.evidence) || item.expires <= (self.now)() {
            return Err(Error::InvalidPreview);
        }
        if mailbox.request.is_some() {
            return Err(Error::MailboxFull);
        }
        mailbox.request = Some(CapturedRequest {
            endpoint: item.target.endpoint(), model: item.target.model(), body: item.body,
        });
        Ok(())
    }
}

pub struct CapturedRequest {
    pub endpoint: &'static str,
    pub model: &'static str,
    pub body: Box<[u8]>,
}

#[derive(Default)]
pub struct OfflineMailbox {
    request: Option<CapturedRequest>,
}

impl OfflineMailbox {
    pub fn take(&mut self) -> Option<CapturedRequest> {
        self.request.take()
    }
}

#[cfg(test)]
mod tests;
