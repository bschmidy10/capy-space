use super::*;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Barrier;

const CHECKLIST: &[u8] = br#"{"provider":"openai","plugin":"decision-review","request":"checklist"}"#;
const DECISION: &[u8] = br#"{"provider":"openai","request":"decision"}"#;

fn evidence() -> HostEvidence {
    HostEvidence {
        installation: PathBuf::from("synthetic-installation"),
        unlocked: true,
        hello_grant: Some([7; 16]),
        healthy: true,
        enabled: true,
        revision: "default".into(),
    }
}

struct Fixture {
    ledger: Transactions,
    observed: Arc<Mutex<Option<HostEvidence>>>,
    seconds: Arc<AtomicU64>,
}

impl Fixture {
    fn new() -> Self {
        let observed = Arc::new(Mutex::new(Some(evidence())));
        let source = observed.clone();
        let mut ledger = Transactions::new(evidence().installation, move || source.lock().unwrap().clone());
        let seconds = Arc::new(AtomicU64::new(0));
        let clock = seconds.clone();
        let start = Instant::now();
        ledger.now = Box::new(move || start + Duration::from_secs(clock.load(Ordering::SeqCst)));
        Self { ledger, observed, seconds }
    }

    fn preview(&self) -> Preview {
        self.ledger.preview(Route::Plugins, CHECKLIST).unwrap()
    }

    fn approve(&self, p: &Preview) -> Result<Approved, Error> {
        self.ledger.begin_confirm(Route::Plugins, &confirmation(p), p)
    }
}

fn confirmation(p: &Preview) -> Vec<u8> {
    serde_json::to_vec(&json!({"token":p.token})).unwrap()
}

#[test]
fn python_preview_and_offline_delivery_match_all_reference_bytes() {
    let f = Fixture::new();
    let rows: Vec<Value> = serde_json::from_str(include_str!("../tests/public_wire.json")).unwrap();
    assert_eq!(rows.len(), 14);
    for row in rows {
        let route = match row["route"].as_str().unwrap() {
            "plugins" => Route::Plugins, "shield" => Route::Shield, _ => panic!("unknown fixture route"),
        };
        let req = serde_json::to_vec(&row["request"]).unwrap();
        let p = f.ledger.preview(route, &req).unwrap();
        let rendered = serde_json::to_value(&p).unwrap();
        for field in ["provider", "model", "endpoint", "body"] {
            assert_eq!(rendered[field], row[field]);
        }
        assert!(p.confirmable);
        assert_eq!(p.expires_in, 90);
        let claim = f.ledger.begin_confirm(route, &confirmation(&p), &p).unwrap();
        let mut mailbox = OfflineMailbox::default();
        f.ledger.deliver_offline(claim, &mut mailbox).unwrap();
        let sent = mailbox.take().unwrap();
        assert_eq!(sent.body.as_ref(), row["body"].as_str().unwrap().as_bytes());
        assert_eq!(sent.endpoint, row["endpoint"].as_str().unwrap());
        assert_eq!(sent.model, row["model"].as_str().unwrap());
        assert!(f.ledger.begin_confirm(route, &confirmation(&p), &p).is_err());
    }
}

#[test]
fn matching_wire_cannot_cross_routes_or_installations() {
    let f = Fixture::new();
    let p = f.preview();
    let lib = f.ledger.preview(Route::Shield, DECISION).unwrap();
    assert_eq!((&p.body, &p.endpoint), (&lib.body, &lib.endpoint));
    assert_ne!(p.token, lib.token);
    assert!(!f.ledger.discard(Route::Shield, &confirmation(&p)).unwrap());
    assert_eq!(f.ledger.begin_confirm(Route::Shield, &confirmation(&p), &p).err(), Some(Error::InvalidPreview));
    let foreign = Fixture::new();
    assert!(foreign.approve(&p).is_err());
    let mut mailbox = OfflineMailbox::default();
    assert_eq!(foreign.ledger.deliver_offline(f.approve(&p).unwrap(), &mut mailbox), Err(Error::InvalidPreview));
    assert!(mailbox.take().is_none());
    assert!(f.ledger.discard(Route::Shield, &confirmation(&lib)).unwrap());
    assert!(!f.ledger.discard(Route::Shield, &confirmation(&lib)).unwrap());
}

#[test]
fn changes_to_review_burn_the_grant_and_never_replace_stored_bytes() {
    let f = Fixture::new();
    for field in ["body", "endpoint", "model", "provider", "token", "confirmable", "expires_in"] {
        let p = f.preview();
        let mut changed = p.clone();
        match field {
            "body" => changed.body.push(' '), // even equivalent JSON has different bytes
            "endpoint" => changed.endpoint += "?redirect=synthetic",
            "model" => changed.model = "gpt-5.3-codex".into(),
            "provider" => changed.provider = "other".into(),
            "token" => changed.token.clear(),
            "confirmable" => changed.confirmable = false,
            "expires_in" => changed.expires_in += 90,
            _ => unreachable!(),
        }
        assert_eq!(f.ledger.begin_confirm(Route::Plugins, &confirmation(&p), &changed).err(),
                   Some(Error::ReviewMismatch));
        assert_eq!(f.approve(&p).err(), Some(Error::InvalidPreview));
    }
    let mut p = f.preview();
    let claim = f.approve(&p).unwrap();
    let original = p.body.clone();
    p.body = "different bytes".into();
    let mut mailbox = OfflineMailbox::default();
    f.ledger.deliver_offline(claim, &mut mailbox).unwrap();
    assert_eq!(mailbox.take().unwrap().body.as_ref(), original.as_bytes());
}

#[test]
fn only_fixed_requests_and_token_only_confirmations_are_accepted() {
    let f = Fixture::new();
    for input in [
        r#"["openai","gpt-4.1-mini","decision-review","checklist"]"#,
        r#"{"provider":"openai","plugin":"decision-review","request":"checklist","endpoint":"https://api.openai.com"}"#,
        r#"{"provider":"openai","plugin":"decision-review","request":"checklist","text":"synthetic private"}"#,
        r#"{"provider":"openai","plugin":"decision-review","request":"checklist","model":null}"#,
        r#"{"provider":"openai","plugin":"decision-review","request":"checklist","provider":"openai"}"#,
        r#"{"provider":"local","plugin":"decision-review","request":"checklist"}"#,
        r#"{"provider":"https://api.openai.com","plugin":"decision-review","request":"checklist"}"#,
        r#"{"provider":"openai","plugin":"decision-review","request":"custom"}"#,
        r#"{"provider":"openai","plugin":"decision-review","request":"checklist","model":"grok-4.3"}"#,
    ] {
        assert!(f.ledger.preview(Route::Plugins, input.as_bytes()).is_err(), "{input}");
    }
    assert!(f.ledger.preview(Route::Shield, CHECKLIST).is_err());
    assert!(f.ledger.preview(Route::Plugins, &vec![b' '; 4097]).is_err());
    let p = f.preview();
    for invalid in [json!([p.token]), json!({"token":p.token, "body":p.body}),
                    json!({"token":p.token, "endpoint":p.endpoint})] {
        assert_eq!(f.ledger.begin_confirm(Route::Plugins, &serde_json::to_vec(&invalid).unwrap(), &p).err(),
                   Some(Error::InvalidRequest));
    }
    assert!(f.approve(&p).is_ok());
}

#[test]
fn authority_and_policy_changes_revoke_pending_and_claimed_bytes() {
    let f = Fixture::new();
    for change in ["locked", "no grant", "unhealthy", "installation", "revision", "grant", "disabled", "invalid", "absent"] {
        *f.observed.lock().unwrap() = Some(evidence());
        let p = f.preview();
        let other = f.preview();
        let claim = f.approve(&p).unwrap();
        let mut new = evidence();
        match change {
            "locked" => new.unlocked = false,
            "no grant" => new.hello_grant = None,
            "unhealthy" => new.healthy = false,
            "installation" => new.installation = "another-install".into(),
            "revision" => new.revision = "a".repeat(32),
            "grant" => new.hello_grant = Some([8; 16]),
            "disabled" => { new.enabled = false; new.revision = "b".repeat(32); }
            "invalid" => new.revision = "invalid".into(),
            "absent" => {}
            _ => unreachable!(),
        }
        *f.observed.lock().unwrap() = (change != "absent").then_some(new);
        let mut mailbox = OfflineMailbox::default();
        assert!(f.ledger.deliver_offline(claim, &mut mailbox).is_err(), "{change}");
        assert!(mailbox.take().is_none());
        *f.observed.lock().unwrap() = Some(evidence());
        assert!(f.approve(&other).is_err(), "{change}");
    }
}

#[test]
fn lock_event_cancels_claim_even_if_identical_evidence_returns() {
    let f = Fixture::new();
    let p = f.preview();
    let claim = f.approve(&p).unwrap();
    let pending = f.preview();
    f.ledger.revoke().unwrap();
    let mut mailbox = OfflineMailbox::default();
    assert!(f.ledger.deliver_offline(claim, &mut mailbox).is_err());
    assert!(mailbox.take().is_none());
    assert!(f.approve(&pending).is_err());
}

#[test]
fn fresh_preview_rejects_missing_lock_or_policy_evidence() {
    let f = Fixture::new();
    for change in ["locked", "no grant", "unhealthy", "foreign", "invalid revision", "invalid default"] {
        let mut observed = evidence();
        match change {
            "locked" => observed.unlocked = false,
            "no grant" => observed.hello_grant = None,
            "unhealthy" => observed.healthy = false,
            "foreign" => observed.installation = "foreign".into(),
            "invalid revision" => observed.revision = "invalid".into(),
            "invalid default" => observed.enabled = false,
            _ => unreachable!(),
        }
        *f.observed.lock().unwrap() = Some(observed);
        assert_eq!(f.ledger.preview(Route::Plugins, CHECKLIST).err(), Some(Error::Unauthorized), "{change}");
    }
    // A real Hello grant can approve a fixed worksheet with healthy Shield off.
    let mut off = evidence();
    off.enabled = false;
    off.revision = "a".repeat(32);
    *f.observed.lock().unwrap() = Some(off.clone());
    let p = f.preview();
    off.enabled = true;
    *f.observed.lock().unwrap() = Some(off);
    assert_eq!(f.approve(&p).err(), Some(Error::InvalidPreview));
}

#[test]
fn preview_requires_same_authority_before_and_after_preparation() {
    let calls = AtomicUsize::new(0);
    let ledger = Transactions::new(evidence().installation, move || {
        let mut e = evidence();
        if calls.fetch_add(1, Ordering::SeqCst) != 0 {
            e.hello_grant = Some([9; 16]);
        }
        Some(e)
    });
    assert_eq!(ledger.preview(Route::Plugins, CHECKLIST).err(), Some(Error::InvalidPreview));
    let f = Fixture::new();
    *f.observed.lock().unwrap() = None;
    assert_eq!(f.ledger.preview(Route::Shield, DECISION).err(), Some(Error::Unauthorized));
}

#[test]
fn expiry_includes_exact_deadline_both_at_claim_and_delivery() {
    let f = Fixture::new();
    let p = f.preview();
    let second = f.preview();
    f.seconds.store(89, Ordering::SeqCst);
    let claim = f.approve(&p).unwrap();
    f.seconds.store(90, Ordering::SeqCst);
    assert_eq!(f.approve(&second).err(), Some(Error::InvalidPreview));
    let mut mailbox = OfflineMailbox::default();
    assert_eq!(f.ledger.deliver_offline(claim, &mut mailbox), Err(Error::InvalidPreview));
    assert!(mailbox.take().is_none());
}

#[test]
fn capacity_reclaims_expired_entries_and_failed_delivery_is_spent() {
    let f = Fixture::new();
    for _ in 0..64 { f.preview(); }
    assert_eq!(f.ledger.preview(Route::Plugins, CHECKLIST).err(), Some(Error::Capacity));
    f.seconds.store(90, Ordering::SeqCst);
    let first = f.preview();
    let second = f.preview();
    let mut mailbox = OfflineMailbox::default();
    f.ledger.deliver_offline(f.approve(&first).unwrap(), &mut mailbox).unwrap();
    assert_eq!(f.ledger.deliver_offline(f.approve(&second).unwrap(), &mut mailbox), Err(Error::MailboxFull));
    assert!(f.approve(&second).is_err());
    assert_eq!(mailbox.take().unwrap().body.as_ref(), first.body.as_bytes());
}

#[test]
fn simultaneous_confirmations_have_one_winner() {
    let f = Fixture::new();
    let p = f.preview();
    let barrier = Barrier::new(8);
    let wins = std::thread::scope(|scope| {
        let attempts: Vec<_> = (0..8).map(|_| scope.spawn(|| {
            barrier.wait();
            f.approve(&p).is_ok()
        })).collect();
        attempts.into_iter().map(|h| h.join().unwrap()).filter(|won| *won).count()
    });
    assert_eq!(wins, 1);
}
